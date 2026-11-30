#!/usr/bin/env python3
"""Migrate an SDP 0.5.3 or 0.5.4 project to the schema 4 layout (standard library only).

Previews by default. Applying makes a backup and a journal first, validates the result, and
restores everything if anything fails. It never fabricates an approval or acceptance: records
that cannot be verified are restarted as planned or stop the migration for a human decision.
Terminal schema 3 records are history and are never rewritten; an open schema 3 package in
planned or awaiting-acceptance is converted when its fields map cleanly, otherwise it is refused
with the field named; one whose candidate was committed is closed only by an explicit human
decision (--decide <id>=accepted|rejected --by <human>).
"""

import argparse
import contextlib
import datetime
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

TOOL = "sdp-migrate 1"
SDP_PATH = Path(__file__).resolve().parent.parent.parent / "sdp-core" / "scripts" / "sdp.py"
MANIFEST_PATH = Path(__file__).resolve().parent.parent / "manifests" / "legacy-files.json"
BACKUP_ROOT = ".sdp-backup"
OPEN_STATUSES = ("planned", "delivering", "blocked", "awaiting-acceptance", "changes-requested")
TERMINAL_STATUSES = ("accepted", "rejected")
CONVERTIBLE_STATUSES = ("planned", "awaiting-acceptance")
KNOWN_STATUSES = OPEN_STATUSES + TERMINAL_STATUSES
V3_FIELDS = frozenset({
    "schema_version", "run_id", "delivery_id", "delivery_status", "branch", "profile", "current_stage",
    "completed_stages", "changed_paths", "stage_results", "autonomous_rejection_count", "pending_audit",
    "acceptance", "compliance",
})
V3_NOTE_ONLY_FIELDS = ("ceiling_exception",)
V3_RESULT_FIELDS = frozenset({"stage", "verdict", "evidence", "findings", "checks", "reason", "detected_triggers", "next_action"})
DEFAULT_POLICY = {"profile_floor": "Lean", "epic_security_policy": "risk-based", "mandatory_stages": []}
LEGACY_ACTIVE_KEYS = ("feature_status", "delivery_status", "pending_audit")
UNSUPPORTED_ACTIVE_KEYS = ("current_story", "final_status", "status")
POINTER_KEYS = ("slug", "title", "current_gate", "current_delivery")
MAX_BYTES = 5 * 1024 * 1024
EXIT_OK, EXIT_BLOCKED, EXIT_USAGE, EXIT_CONFLICT = 0, 1, 2, 3


class MigrationError(Exception):
    def __init__(self, code, error, message):
        super().__init__(message)
        self.code, self.error, self.message = code, error, message


def load_core():
    if not SDP_PATH.is_file():
        raise MigrationError(EXIT_USAGE, "core_missing", "The sdp-core skill must be installed next to sdp-migrate")
    spec = importlib.util.spec_from_file_location("sdp_core", SDP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = None
MAPPED_USED = set()
DECIDED_USED = set()


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def lf_sha(data):
    return sha(data.replace(b"\r\n", b"\n"))


def one_line(value, limit=1000):
    """Free text from an old record as a single line that cannot open a heading or quote in HISTORY.md."""
    text = " ".join(str(value).split())
    return re.sub(r"^[#>\s]+", "", text)[:limit]


def is_link(path):
    if path.is_symlink():
        return True
    junction = getattr(os.path, "isjunction", None)
    return bool(junction and junction(path))


def checked(repo, relative):
    """Return repo/relative after refusing links, junctions, and escapes along the whole path."""
    path = repo.joinpath(*relative.split("/"))
    if any(part in ("", ".", "..") for part in relative.split("/")):
        raise MigrationError(EXIT_CONFLICT, "path_escape", f"Unsafe path: {relative}")
    for parent in [path, *path.parents]:
        if parent == repo:
            break
        if is_link(parent):
            raise MigrationError(EXIT_CONFLICT, "path_escape", f"{relative} passes through a link or junction")
    existing = path
    while existing != repo and not (existing.exists() or existing.is_symlink()):
        existing = existing.parent
    resolved = Path(os.path.realpath(existing))
    if resolved != repo and repo not in resolved.parents:
        raise MigrationError(EXIT_CONFLICT, "path_escape", f"{relative} resolves outside the repository")
    return path


def read_bytes(path):
    if path.stat().st_size > MAX_BYTES:
        raise MigrationError(EXIT_BLOCKED, "file_too_large", f"{path.name} is larger than {MAX_BYTES} bytes")
    return path.read_bytes()


def read_text(path):
    """Strict UTF-8: text that would be rewritten must not be silently altered."""
    try:
        return read_bytes(path).decode("utf-8")
    except UnicodeDecodeError:
        raise MigrationError(EXIT_BLOCKED, "not_utf8", f"{path.name} is not valid UTF-8; convert it before migrating")


# --- analysis --------------------------------------------------------------

def parse_active(repo):
    path = checked(repo, "spec/ACTIVE.md")
    if not path.is_file():
        return None
    text = read_text(path).replace("\r\n", "\n")
    try:
        front, body = core.split_plan(text)
        meta = core.parse_frontmatter(front)
    except core.ProtocolError as error:
        return {"error": error.message, "meta": {}, "body": "", "text": text}
    return {"meta": meta, "body": body.strip(), "text": text}


def package_id_for(slug, record):
    """Id for a feature-level (flat) package; nested packages are identified by their folder name."""
    candidate = record.get("delivery_id") if isinstance(record, dict) else None
    if isinstance(candidate, str) and core.TOKEN_RE.match(candidate) and not core.is_placeholder(candidate):
        return candidate
    return f"{slug}-DP-1"


def analyze(repo, options):
    status_map = options["status_map"]
    spec_dir = checked(repo, "spec")
    active = parse_active(repo)
    blockers, ambiguities, warnings, packages = [], [], [], []
    if active and "error" in active:
        blockers.append({"error": "active_unreadable", "message": f"spec/ACTIVE.md: {active['error']}"})
        active = None
    if active and any(key in active["meta"] for key in UNSUPPORTED_ACTIVE_KEYS):
        blockers.append({"error": "unsupported_legacy_version",
                         "message": "spec/ACTIVE.md uses fields from SDP 0.5.2 or earlier (" +
                                    ", ".join(k for k in UNSUPPORTED_ACTIVE_KEYS if k in active["meta"]) +
                                    "). Upgrade stepwise to 0.5.3 first; this tool supports 0.5.3 and 0.5.4."})
    if not spec_dir.is_dir():
        return {"layout": "none", "packages": [], "blockers": blockers, "ambiguities": ambiguities,
                "warnings": warnings, "active": active}
    for slug_dir in sorted(p for p in spec_dir.iterdir() if p.is_dir() and core.TOKEN_RE.match(p.name)):
        slug = slug_dir.name
        if is_link(slug_dir):
            blockers.append({"error": "path_escape", "message": f"spec/{slug} is a link"})
            continue
        flat = [name for name in ("PLAN.md", "DELIVERY-RUN.json", "HISTORY.md") if (slug_dir / name).is_file()]
        if any(name in flat for name in ("PLAN.md", "DELIVERY-RUN.json")):
            packages.append(analyze_package(repo, slug, slug_dir, True, active, options, blockers, ambiguities))
        deliveries = slug_dir / "deliveries"
        if deliveries.is_dir():
            for folder in sorted(p for p in deliveries.iterdir() if p.is_dir()):
                if not core.TOKEN_RE.match(folder.name):
                    continue
                if (folder / "PLAN.md").is_file() or (folder / "DELIVERY-RUN.json").is_file():
                    packages.append(analyze_package(repo, slug, folder, False, active, options, blockers, ambiguities))
    packages = [p for p in packages if p]
    layout = "none"
    schemas = {p["source_schema"] for p in packages}
    if any(s > 4 for s in schemas if isinstance(s, int)):
        blockers.append({"error": "unknown_newer_schema",
                         "message": "A run record uses a newer schema than this tool understands; upgrade SDP instead"})
    if packages:
        pending = {p["source_schema"] for p in packages if p.get("mode") != "history"}
        layout = "current" if pending <= {4} else "legacy"
    legacy_active = bool(active and any(k in active["meta"] for k in LEGACY_ACTIVE_KEYS))
    if layout == "none" and legacy_active:
        layout = "legacy"
    return {"layout": layout, "packages": packages, "blockers": blockers, "ambiguities": ambiguities,
            "warnings": warnings, "active": active, "legacy_active": legacy_active}


def analyze_package(repo, slug, folder, flat, active, options, blockers, ambiguities):
    status_map = options["status_map"]
    relative = folder.relative_to(repo).as_posix()
    plan_path, record_path = folder / "PLAN.md", folder / "DELIVERY-RUN.json"
    for path in (plan_path, record_path, folder / "HISTORY.md"):
        if path.exists() and is_link(path):
            blockers.append({"error": "path_escape", "message": f"{relative}/{path.name} is a link"})
            return None
    record, original = None, None
    if record_path.is_file():
        original = read_bytes(record_path)
        try:
            record = json.loads(original.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            blockers.append({"error": "record_unreadable", "message": f"{relative}/DELIVERY-RUN.json is not valid JSON"})
            return None
        if not isinstance(record, dict):
            blockers.append({"error": "record_unreadable", "message": f"{relative}/DELIVERY-RUN.json is not an object"})
            return None
    version = record.get("schema_version") if record else None
    package_id = package_id_for(slug, record) if flat else folder.name
    if not flat and record is None:
        return {"id": folder.name, "slug": slug, "source_schema": 4, "folder": relative, "flat": flat, "status": "planned"}
    if version is not None and not isinstance(version, int):
        blockers.append({"error": "unsupported_legacy_version", "message": f"{relative}: schema_version is not a number"})
        return None
    if version == 4:
        return {"id": folder.name, "slug": slug, "source_schema": 4, "folder": relative, "flat": flat, "status": record.get("delivery_status")}
    if version is not None and version > 4:
        return {"id": folder.name, "slug": slug, "source_schema": version, "folder": relative, "flat": flat, "status": None}
    if version is not None and version not in (2, 3):
        blockers.append({"error": "unsupported_legacy_version",
                         "message": f"{relative}: run record schema {version} is older than 0.5.3 and is not supported"})
        return None
    if flat and version == 3:
        ambiguities.append({"id": package_id, "message": f"{relative} has a schema 3 record at the feature root; move it manually"})
        return None
    if not flat and version == 2:
        ambiguities.append({"id": package_id, "message": f"{relative} has a schema 2 record inside deliveries/; unexpected layout"})
        return None
    status = None
    if record and version == 3:
        status = record.get("delivery_status")
    elif record and version == 2:
        legacy_active = active["meta"] if active else {}
        status = legacy_active.get("delivery_status") if legacy_active.get("slug") == slug else None
    elif not record:
        status = "planned"
    override = status_map.get(package_id) or status_map.get(slug if flat else package_id)
    for key in (package_id, slug if flat else package_id):
        if key in status_map:
            MAPPED_USED.add(key)
    if override:
        if version == 3 and record.get("delivery_status") in TERMINAL_STATUSES:
            blockers.append({"error": "status_map_terminal",
                             "message": f"--status-map {package_id}={override} is refused: {relative}/DELIVERY-RUN.json is "
                                        f"{record['delivery_status']}, which is closed history and is never reopened or rewritten"})
            return None
        status = override
    if status == "not-planned":
        status = "planned"
    decision = options["decide"].get(package_id)
    if decision:
        DECIDED_USED.add(package_id)
        if not (version == 3 and record.get("delivery_status") == "awaiting-acceptance"):
            ambiguities.append({"id": package_id, "message": f"{relative}: --decide {package_id}={decision} is only valid for an open "
                                                            "schema 3 package in awaiting-acceptance"})
            return None
        if package_id in status_map:
            raise MigrationError(EXIT_USAGE, "usage", f"{package_id} cannot be both restarted with --status-map and decided with --decide")
    if status not in KNOWN_STATUSES:
        ambiguities.append({"id": package_id, "message": f"{relative}: status {status!r} cannot be determined; "
                                                        f"map it with --status-map {package_id}=<one of {', '.join(KNOWN_STATUSES)}>"})
        return None
    mode = "restart"
    if version == 3 and status == record.get("delivery_status"):
        if status in TERMINAL_STATUSES:
            mode = "history"
        elif status in CONVERTIBLE_STATUSES:
            mode = "decide" if decision else "convert"
        else:
            ambiguities.append({"id": package_id, "message": f"{relative}/DELIVERY-RUN.json: delivery_status {status!r} cannot be converted "
                                                            f"(only {' and '.join(CONVERTIBLE_STATUSES)} map to schema 4). Finish it with the "
                                                            f"release that wrote it, or restart it with --status-map {package_id}=planned "
                                                            "(its plan approval is voided)"})
            return None
    return {"id": package_id, "slug": slug, "source_schema": version if version else 0, "folder": relative, "flat": flat,
            "status": status, "record": record, "original": original, "has_plan": plan_path.is_file(),
            "has_history": (folder / "HISTORY.md").is_file(), "mode": mode}


# --- planning --------------------------------------------------------------

def apply_policy(profile, policy):
    """The project policy for a converted record; a profile below the floor is raised, never lowered."""
    floor = policy["profile_floor"]
    notes = []
    if core.PROFILES.index(profile) < core.PROFILES.index(floor):
        notes.append(f"profile raised from {profile} to {floor} to meet the profile floor")
        profile = floor
    stages = ", ".join(policy["mandatory_stages"]) or "none"
    notes.append(f"project policy applied as given to this tool (profile floor {floor}, epic security policy "
                 f"{policy['epic_security_policy']}, mandatory stages {stages}); schema 3 records none, so a project with "
                 "a stricter policy must pass --profile-floor, --epic-security-policy, and --mandatory-stage")
    return profile, {"profile_floor": floor, "epic_security_policy": policy["epic_security_policy"],
                     "mandatory_stages": list(policy["mandatory_stages"])}, notes


def legacy_to_record(package, active_meta, policy):
    record = package.get("record") or {}
    notes = []
    legacy_profile = record.get("profile")
    profile = legacy_profile if legacy_profile in core.PROFILES else "Balanced"
    if legacy_profile not in core.PROFILES:
        notes.append("profile was not a valid SDP profile; set to Balanced")
    profile, policy, policy_notes = apply_policy(profile, policy)
    notes += policy_notes
    new = core.new_record(package["id"], "feature", profile, policy)
    run_id = record.get("run_id")
    if isinstance(run_id, str) and run_id and not core.is_placeholder(run_id) and "<" not in run_id:
        new["run_id"] = run_id
    new["state_revision"] = 1
    if isinstance(record.get("branch"), str):
        new["branch"] = record["branch"]
    legacy_audits = record.get("pending_audit")
    if legacy_audits is not None and not (isinstance(legacy_audits, list) and all(isinstance(a, str) for a in legacy_audits)):
        return None, ["pending_audit is not a list of strings"]
    audits = list(legacy_audits or [])
    if active_meta and active_meta.get("slug") == package["slug"] and isinstance(active_meta.get("pending_audit"), list):
        audits += [a for a in active_meta["pending_audit"] if isinstance(a, str) and a not in audits]
    new["pending_audit"] = audits
    status = package["status"]
    if status in OPEN_STATUSES:
        new["delivery_status"] = "planned"
        if status != "planned":
            notes.append(f"was {status}; restarted as planned because candidate and plan binding cannot be verified")
    else:
        acceptance = record.get("acceptance") if isinstance(record.get("acceptance"), dict) else {}
        decided_by, decided_at = acceptance.get("decided_by"), acceptance.get("decided_at")
        if acceptance.get("decision") != status or core.not_a_human(decided_by if isinstance(decided_by, str) else ""):
            return None, [f"{status} without a recorded human decision"]
        new["delivery_status"] = status
        new["acceptance"] = {
            "decision": status,
            "decided_by": decided_by if isinstance(decided_by, str) else None,
            "decided_at": decided_at if isinstance(decided_at, str) else None,
            "feedback": acceptance.get("feedback") if isinstance(acceptance.get("feedback"), str) else None,
        }
    legacy_version = package["source_schema"] if package["source_schema"] in (2, 3) else 3
    new["migrated_from"] = {"schema_version": legacy_version, "tool": TOOL, "at": now(),
                            "original_sha256": sha(package["original"]) if package.get("original") else sha(b""),
                            "notes": notes}
    return new, notes


class Unconvertible(Exception):
    def __init__(self, field, reason):
        super().__init__(f"{field} {reason}")
        self.field = field


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def read_plan_for_conversion(repo, package):
    if not package["has_plan"]:
        return None
    try:
        return core.parse_plan(read_text(checked(repo, f"{package['folder']}/PLAN.md")))
    except core.ProtocolError as error:
        raise Unconvertible("PLAN.md", f"cannot be read: {error.message}")


def convert_stage_results(record, fingerprint):
    """Keep the latest result per stage; only passing assurance can be carried into an awaiting record.

    Triggers detected by any earlier result of a stage are carried on its latest result, so a trigger
    that an earlier run reported still requires its stage after the conversion.
    """
    results = record.get("stage_results", [])
    if not isinstance(results, list):
        raise Unconvertible("stage_results", "is not a list")
    latest, dropped, triggers = {}, 0, {}
    for index, item in enumerate(results):
        where = f"stage_results[{index}]"
        if not isinstance(item, dict):
            raise Unconvertible(where, "is not an object")
        extra = sorted(key for key in item if key not in V3_RESULT_FIELDS)
        if extra:
            raise Unconvertible(f"{where}.{extra[0]}", "is not a schema 4 stage result field")
        if item.get("stage") not in core.STAGES:
            raise Unconvertible(f"{where}.stage", "is not developer, reviewer, security, or qa")
        if item.get("verdict") not in core.VERDICTS:
            raise Unconvertible(f"{where}.verdict", "is missing or not a known verdict")
        detected = item.get("detected_triggers", [])
        if not (isinstance(detected, list) and all(isinstance(trigger, str) for trigger in detected)):
            raise Unconvertible(f"{where}.detected_triggers", "is not a list of strings")
        stage_triggers = triggers.setdefault(item["stage"], [])
        stage_triggers += [trigger for trigger in detected if trigger not in stage_triggers]
        dropped += item["stage"] in latest
        latest[item["stage"]] = item
    converted = []
    for stage in core.STAGES:
        item = latest.get(stage)
        if item is None:
            continue
        if item["verdict"] not in ("pass", "not_applicable"):
            raise Unconvertible(f"stage_results ({stage}).verdict", f"is {item['verdict']!r}; only passing assurance can be carried over")
        carried = {**item, "candidate_fingerprint": fingerprint}
        if triggers[stage]:
            carried["detected_triggers"] = list(triggers[stage])
        converted.append(carried)
    for stage in ("developer", "reviewer"):
        if stage not in latest or latest[stage]["verdict"] != "pass":
            raise Unconvertible(f"stage_results ({stage})", "has no passing result")
    return converted, dropped


def check_open_v3(record, allow_compliance=False):
    """Fields shared by converting and deciding an open schema 3 record."""
    unknown = sorted(key for key in record if key not in V3_FIELDS and key not in V3_NOTE_ONLY_FIELDS)
    if unknown:
        raise Unconvertible(unknown[0], "is not a schema 3 field and has no schema 4 equivalent")
    profile = record.get("profile")
    if profile not in core.PROFILES:
        raise Unconvertible("profile", "is not Lean, Balanced, or Compliance")
    if not allow_compliance and (profile == "Compliance" or record.get("compliance") is not None):
        raise Unconvertible("compliance" if record.get("compliance") is not None else "profile",
                            "evidence is bound to the original candidate and cannot be carried over")
    audits = record.get("pending_audit", [])
    if not (isinstance(audits, list) and all(isinstance(item, str) for item in audits)):
        raise Unconvertible("pending_audit", "is not a list of strings")
    acceptance = record.get("acceptance")
    if acceptance is not None and not (isinstance(acceptance, dict) and acceptance.get("decision") in (None, "pending")):
        raise Unconvertible("acceptance", "records a decision on a package that is still open")
    rejected = record.get("autonomous_rejection_count", 0)
    if not is_count(rejected):
        raise Unconvertible("autonomous_rejection_count", "is not a non-negative integer")
    if record.get("branch") is not None and not isinstance(record.get("branch"), str):
        raise Unconvertible("branch", "is not a string or null")
    run_id = record.get("run_id")
    if not (isinstance(run_id, str) and run_id and not core.is_placeholder(run_id) and "<" not in run_id):
        raise Unconvertible("run_id", "is not a usable identifier")
    return profile, list(audits), rejected, run_id


def check_plan_approval_gates(repo, package, plan):
    """The checks `sdp.py approve` runs, so a conversion never binds an approval that approve would refuse."""
    text = read_text(checked(repo, f"{package['folder']}/PLAN.md"))
    try:
        tech_text = core.read_tech_text(repo) if plan["lane"] == "fast" else None
        core.check_plan_gates(checked(repo, f"spec/{package['slug']}"), core.load_workflow("feature"), plan, text, tech_text)
    except core.ProtocolError as error:
        raise Unconvertible("PLAN.md", f"is approved but does not pass the approval gate checks ({error.message}); "
                                       "fix the plan or approve it again with sdp.py approve")


def normalized_recorded_paths(recorded, folder):
    """Recorded changed_paths without entries inside the package folder, which a candidate never covers."""
    prefix = folder.rstrip("/") + "/"
    paths = []
    for item in recorded:
        path = item.replace("\\", "/")
        path = path[2:] if path.startswith("./") else path
        if path and path != folder and not path.startswith(prefix):
            paths.append(path)
    return paths


def path_is_recorded(path, recorded):
    return any(path.startswith(item) if item.endswith("/") else path == item for item in recorded)


def match_candidate_paths(package, recorded_paths, present):
    recorded = normalized_recorded_paths(recorded_paths, package["folder"])
    if not recorded:
        raise Unconvertible("changed_paths", "records no path outside this package's folder, so there is no candidate to identify")
    for item in recorded:
        found = any(path.startswith(item) for path in present) if item.endswith("/") else item in present
        if not found:
            raise Unconvertible("changed_paths", f"lists {item}, which has no uncommitted change in the working tree (it was committed, "
                                                 f"reverted, or never changed), so the candidate cannot be identified. If the work was "
                                                 f"committed, record the human decision with --decide {package['id']}=accepted|rejected "
                                                 "--by <human>; otherwise finish it with the release that wrote it")
    extra = sorted(path for path in present if not path_is_recorded(path, recorded) and not path.startswith("spec/"))
    if extra:
        raise Unconvertible("changed_paths", f"misses {len(extra)} changed path(s) outside this package and spec/ "
                                             f"(first: {', '.join(extra[:3])}); the candidate would bind work that was never recorded. "
                                             "Commit, stash, or revert them, then run the tool again")
    return recorded


def convert_open_v3(repo, package, policy):
    """Map an open schema 3 record (planned or awaiting-acceptance) to schema 4, or raise Unconvertible naming the field."""
    record, status = package["record"], package["status"]
    profile, audits, rejected, run_id = check_open_v3(record)
    plan = read_plan_for_conversion(repo, package)
    approved = bool(plan and core.plan_is_approved(plan))
    if approved:
        check_plan_approval_gates(repo, package, plan)
    recorded_paths = record.get("changed_paths", [])
    if not (isinstance(recorded_paths, list) and all(isinstance(item, str) for item in recorded_paths)):
        raise Unconvertible("changed_paths", "is not a list of strings")
    profile, applied_policy, policy_notes = apply_policy(profile, policy)
    new = core.new_record(package["id"], "feature", profile, applied_policy)
    new.update({"run_id": run_id, "branch": record.get("branch"), "state_revision": 1, "pending_audit": list(audits),
                "rejected_candidates": rejected})
    notes = [f"converted from an open schema 3 record ({status}); the original is kept as DELIVERY-RUN.json.bak", *policy_notes]
    fingerprint = None
    if approved:
        new["plan"] = {"fingerprint": plan["fingerprint"],
                       "approval": {"approved_by": plan["approved_by"], "approved_at": plan["approved_at"]}}
        notes.append(f"the plan approval by {one_line(plan['approved_by'])} at {one_line(plan['approved_at'])} was bound to the current "
                     "PLAN.md; edits made after that approval cannot be detected")
    if status == "planned":
        for field in ("stage_results", "completed_stages", "changed_paths"):
            if record.get(field):
                raise Unconvertible(field, "is not empty on a planned package")
    else:
        if not approved:
            raise Unconvertible("PLAN.md", "is not approved by a named human, so the plan binding cannot be recorded")
        if record.get("current_stage") != "acceptance":
            raise Unconvertible("current_stage", f"is {record.get('current_stage')!r}, not 'acceptance'")
        if not recorded_paths:
            raise Unconvertible("changed_paths", "is empty, so there is no candidate to identify")
        try:
            candidate = core.compute_candidate(repo, core.head_revision(repo), package["folder"])
        except core.ProtocolError as error:
            raise Unconvertible("changed_paths", f"cannot be matched to the working tree: {error.message}")
        present = set(candidate["changed_paths"])
        recorded = match_candidate_paths(package, recorded_paths, present)
        fingerprint = candidate["fingerprint"]
        new["candidate"] = candidate
        new["stage_results"], dropped = convert_stage_results(record, fingerprint)
        new["delivery_status"] = "awaiting-acceptance"
        extra_paths = len([path for path in present if not path_is_recorded(path, recorded)])
        notes.append(f"the candidate and the stage results were bound to the working tree at conversion (base {candidate['base_revision'][:12]}, "
                     f"{len(present)} changed paths at the check, {extra_paths} beyond the recorded changed_paths, all under spec/); the "
                     "final fingerprint also covers the migration's own writes outside this package's folder; earlier assurance cannot be "
                     "re-verified against it, so request changes if the tree is not what was reviewed")
        if dropped:
            notes.append(f"{dropped} earlier stage result(s) were not carried over; they remain in the .bak")
        notes.append("capability_source was not recorded by schema 3 and is left empty")
        missing = core.unsatisfied_stages(new, fingerprint)
        if missing:
            new["delivery_status"] = "changes-requested"
            notes.append("the project policy or a trigger detected by an earlier result requires assurance the carried results do not "
                         "show (" + "; ".join(missing) + "); the package returns as changes-requested so that stage runs before acceptance")
    if record.get("ceiling_exception") is not None:
        notes.append(f"ceiling_exception (no schema 4 field): {one_line(record['ceiling_exception'])}")
    new["migrated_from"] = {"schema_version": 3, "tool": TOOL, "at": now(), "original_sha256": sha(package["original"]), "notes": notes}
    problems = core.validate_record(new, plan, fingerprint)
    if problems:
        raise Unconvertible("record", "does not validate as schema 4: " + "; ".join(problems[:3]))
    return new, notes


def decide_open_v3(repo, package, decision, by, feedback, policy):
    """A terminal schema 4 record for an open awaiting-acceptance package: the human's explicit decision, evidence unverifiable."""
    record = package["record"]
    profile, audits, rejected, run_id = check_open_v3(record, allow_compliance=decision == "rejected")
    plan = read_plan_for_conversion(repo, package)
    profile, applied_policy, policy_notes = apply_policy(profile, policy)
    new = core.new_record(package["id"], "feature", profile, applied_policy)
    new.update({"run_id": run_id, "branch": record.get("branch"), "state_revision": 1, "pending_audit": list(audits),
                "rejected_candidates": rejected, "delivery_status": decision})
    if plan and core.plan_is_approved(plan):
        new["plan"] = {"fingerprint": plan["fingerprint"],
                       "approval": {"approved_by": plan["approved_by"], "approved_at": plan["approved_at"]}}
    new["acceptance"] = {"decision": decision, "decided_by": by, "decided_at": now(), "feedback": feedback}
    results = record.get("stage_results") if isinstance(record.get("stage_results"), list) else []
    reported = ", ".join(f"{one_line(item.get('stage'), 40)}: {one_line(item.get('verdict'), 40)}" for item in results if isinstance(item, dict))
    notes = [f"closed as {decision} by {one_line(by)} through --decide on an open schema 3 awaiting-acceptance record; the decision is the "
             "human's own and was not inferred",
             "the evidence is unverifiable: schema 3 evidence is bound to a candidate this tool cannot identify in the working tree "
             "(for example it was committed), so no stage result was carried over and none was re-checked",
             f"stage results kept only in the .bak: {reported or 'none'}", *policy_notes]
    if feedback:
        notes.append(f"feedback given with the decision: {one_line(feedback)}")
    if record.get("ceiling_exception") is not None:
        notes.append(f"ceiling_exception (no schema 4 field): {one_line(record['ceiling_exception'])}")
    new["migrated_from"] = {"schema_version": 3, "tool": TOOL, "at": now(), "original_sha256": sha(package["original"]), "notes": notes}
    problems = core.validate_record(new, plan)
    if problems:
        raise Unconvertible("record", "does not validate as schema 4: " + "; ".join(problems[:3]))
    return new, notes


def history_note(package, notes, voided, active_body="", preserved="DELIVERY-RUN.legacy.json", heading="Migrated to schema 4"):
    lines = ["", f"## {heading}", "",
             f"- Source: run record schema {package['source_schema'] or 'none'} (status {package['status']}).",
             f"- The original record is preserved next to this file as `{preserved}`."]
    lines += [f"- {one_line(note)}." for note in notes]
    if voided:
        lines.append(f"- {voided}")
    if active_body:
        lines += ["", "Notes that were in the body of the earlier `spec/ACTIVE.md`:", "",
                  *[f"> {line}" if line else ">" for line in active_body.split("\n")]]
    lines.append("")
    return "\n".join(lines)


def plan_operations(repo, analysis, options):
    ops, summaries, ambiguities = [], [], list(analysis["ambiguities"])
    active = analysis["active"]
    active_meta = active["meta"] if active else None
    migrated_ids = {}
    for package in analysis["packages"]:
        if package["source_schema"] in (4,) or (isinstance(package["source_schema"], int) and package["source_schema"] > 4):
            continue
        if package.get("mode") == "history":
            decision = package["record"].get("acceptance")
            decision = decision if isinstance(decision, dict) else {}
            decided_by = decision.get("decided_by")
            if decision.get("decision") != package["status"] or core.not_a_human(decided_by if isinstance(decided_by, str) else ""):
                ambiguities.append({"id": package["id"], "message": f"{package['folder']}: {package['status']} without a recorded human decision; "
                                                                     "fix the legacy record or restart the package, then rerun"})
            else:
                summaries.append({"id": package["id"], "from": package["folder"], "to": package["folder"],
                                  "source_schema": package["source_schema"], "status": package["status"],
                                  "becomes": package["status"], "kept_as_history": True})
            continue
        if package.get("mode") in ("convert", "decide"):
            deciding = package["mode"] == "decide"
            try:
                if deciding:
                    new, notes = decide_open_v3(repo, package, options["decide"][package["id"]], options["by"], options["feedback"], options["policy"])
                else:
                    new, notes = convert_open_v3(repo, package, options["policy"])
            except Unconvertible as error:
                action = "record the decision" if deciding else "convert to schema 4"
                ambiguities.append({"id": package["id"], "message": f"{package['folder']}/DELIVERY-RUN.json: cannot {action}; "
                                                                     f"{error}. Fix the record, finish the package with the release that wrote it, "
                                                                     f"or restart it with --status-map {package['id']}=planned (its plan approval is voided)"})
                continue
            bound = not deciding and new["candidate"] is not None
            if bound and any(op.get("bound") for op in ops):
                ambiguities.append({"id": package["id"], "message": f"{package['folder']}: only one awaiting-acceptance package can be converted per "
                                                                     "run because its candidate covers the whole working tree, including the other "
                                                                     "package's record; convert, accept, or reject one first, then run the tool again"})
                continue
            target, backup = package["folder"], f"{package['folder']}/DELIVERY-RUN.json.bak"
            if (repo / backup).exists():
                ambiguities.append({"id": package["id"], "message": f"{backup} already exists; refusing to overwrite preserved evidence"})
                continue
            migrated_ids[package["slug"]] = package["id"]
            history_path = f"{target}/HISTORY.md"
            history_text = read_text(checked(repo, history_path)) if package["has_history"] else "# History\n"
            history_text = history_text.rstrip("\n") + "\n" + history_note(
                package, notes, None,
                active["body"] if active and active_meta and active_meta.get("slug") == package["slug"] else "",
                preserved="DELIVERY-RUN.json.bak", heading="Human decision recorded (schema 3 to 4)" if deciding else "Converted to schema 4")
            ops.append({"op": "write", "path": backup, "bytes_b64": package["original"].hex(), "mode": "create"})
            ops.append({"op": "write", "path": history_path, "text": history_text, "mode": "replace" if package["has_history"] else "create"})
            record_op = {"op": "write", "path": f"{target}/DELIVERY-RUN.json", "text": json.dumps(new, indent=2) + "\n", "mode": "replace"}
            if bound:
                record_op.update({"bound": True, "record": new})
            ops.append(record_op)
            summary = {"id": package["id"], "from": target, "to": target, "source_schema": package["source_schema"],
                       "status": package["status"], "becomes": new["delivery_status"], "approval_voided": False, "notes": notes}
            summary["decided" if deciding else "converted"] = True
            summaries.append(summary)
            continue
        new, notes = legacy_to_record(package, active_meta, options["policy"])
        if new is None:
            ambiguities.append({"id": package["id"], "message": f"{package['folder']}: {notes[0]}; fix the legacy record or restart the package, then rerun"})
            continue
        problems = core.validate_record(new)
        if problems:
            raise MigrationError(EXIT_BLOCKED, "internal_invalid", f"{package['id']}: migrated record failed validation: " + "; ".join(problems[:3]))
        target = f"spec/{package['slug']}/deliveries/{package['id']}"
        source = package["folder"]
        migrated_ids[package["slug"]] = package["id"]
        plan_text = None
        voided = None
        if package["has_plan"]:
            plan_text = read_text(checked(repo, f"{source}/PLAN.md"))
            try:
                parsed = core.parse_plan(plan_text)
            except core.ProtocolError as error:
                ambiguities.append({"id": package["id"], "message": f"{source}/PLAN.md: {error.message}"})
                continue
            if not isinstance(parsed.get("status"), str):
                ambiguities.append({"id": package["id"], "message": f"{source}/PLAN.md: status is not a string"})
                continue
            if package["status"] in OPEN_STATUSES and parsed["status"].strip() == "approved":
                voided = (f"The plan approval by {parsed['approved_by']} at {parsed['approved_at']} was voided because the "
                          "approved plan cannot be verified; a named human must approve it again.")
                plan_text = core.set_frontmatter(plan_text, {"status": "draft", "approved_by": "pending", "approved_at": "pending"})
        legacy_json = f"{target}/DELIVERY-RUN.legacy.json"
        history_path = f"{source}/HISTORY.md"
        history_text = read_text(checked(repo, history_path)) if package["has_history"] else "# History\n"
        history_text = history_text.rstrip("\n") + "\n" + history_note(
            package, notes, voided,
            active["body"] if active and active_meta and active_meta.get("slug") == package["slug"] else "")
        if package["flat"]:
            if (repo / "spec" / package["slug"] / "deliveries" / package["id"]).exists():
                ambiguities.append({"id": package["id"], "message": f"{target} already exists; cannot move the feature-level package into it"})
                continue
            if package["has_plan"]:
                ops.append({"op": "write", "path": f"{target}/PLAN.md", "text": plan_text, "mode": "create"})
                ops.append({"op": "remove", "path": f"{source}/PLAN.md"})
            if package.get("original") is not None:
                ops.append({"op": "write", "path": legacy_json, "bytes_b64": package["original"].hex(), "mode": "create"})
                ops.append({"op": "remove", "path": f"{source}/DELIVERY-RUN.json"})
            ops.append({"op": "write", "path": f"{target}/DELIVERY-RUN.json", "text": json.dumps(new, indent=2) + "\n", "mode": "create"})
            ops.append({"op": "write", "path": f"{target}/HISTORY.md", "text": history_text, "mode": "create"})
            if package["has_history"]:
                ops.append({"op": "remove", "path": history_path})
        else:
            if (repo / legacy_json).exists():
                ambiguities.append({"id": package["id"], "message": f"{legacy_json} already exists; refusing to overwrite preserved evidence"})
                continue
            if package.get("original") is not None:
                ops.append({"op": "write", "path": legacy_json, "bytes_b64": package["original"].hex(), "mode": "create"})
            ops.append({"op": "write", "path": f"{target}/DELIVERY-RUN.json", "text": json.dumps(new, indent=2) + "\n", "mode": "replace"})
            if voided:
                ops.append({"op": "write", "path": f"{target}/PLAN.md", "text": plan_text, "mode": "replace"})
            ops.append({"op": "write", "path": f"{target}/HISTORY.md", "text": history_text,
                        "mode": "replace" if package["has_history"] else "create"})
        summaries.append({"id": package["id"], "from": source, "to": target, "source_schema": package["source_schema"],
                          "status": package["status"], "becomes": new["delivery_status"], "approval_voided": bool(voided)})
    if analysis.get("legacy_active") and active_meta is not None:
        pointer = {key: active_meta[key] for key in POINTER_KEYS if key in active_meta}
        slug = pointer.get("slug")
        audits = active_meta.get("pending_audit")
        has_content = bool(active["body"]) or bool(audits)
        if has_content and (slug not in migrated_ids or (audits is not None and not isinstance(audits, list))):
            ambiguities.append({"id": str(slug), "message": "spec/ACTIVE.md carries pending_audit or notes that no migrated package can hold; "
                                                          "move them into the right package or feature document, then rerun"})
            return ops, summaries, ambiguities
        if slug in migrated_ids and pointer.get("current_delivery") in (None, "n/a", ""):
            pointer["current_delivery"] = migrated_ids[slug]
        for key in POINTER_KEYS:
            pointer.setdefault(key, "n/a")
        text = "---\n" + "\n".join(f"{key}: {pointer[key]}" for key in POINTER_KEYS) + "\n---\n"
        ops.append({"op": "write", "path": "spec/ACTIVE.md", "text": text, "mode": "replace"})
    return ops, summaries, ambiguities


def classify_legacy_files(repo, manifest):
    """Which copied files are provably SDP-owned, customized, or managed by APM."""
    lock = repo / "apm.lock.yaml"
    lock_text = read_bytes(lock).decode("utf-8", errors="replace") if lock.is_file() else ""
    marker = repo / ".github" / "sdp-version"
    marker_present = marker.is_file()
    known = {}
    for release in manifest["releases"].values():
        for path, digest in release["files"].items():
            known.setdefault(path, set()).add(digest)
    result = {"owned": [], "customized": [], "apm_managed": []}
    if not marker_present:
        return result, marker_present
    for path in sorted(known):
        target = repo.joinpath(*path.split("/"))
        if not target.is_file() or is_link(target):
            continue
        if path in lock_text:
            result["apm_managed"].append(path)
        elif lf_sha(read_bytes(target)) in known[path]:
            result["owned"].append(path)
        else:
            result["customized"].append(path)
    text = marker.read_text(encoding="utf-8", errors="replace")
    if re.fullmatch(r"[\w.@-]{1,80}\s*", text) and ".github/sdp-version" not in lock_text:
        result["owned"].append(".github/sdp-version")
    return result, marker_present


def removal_operations(repo, classification):
    ops = [{"op": "remove", "path": path} for path in classification["owned"]]
    candidates = set()
    for path in classification["owned"]:
        parts = path.split("/")[:-1]
        for depth in range(len(parts), 1, -1):
            candidates.add("/".join(parts[:depth]))
    for candidate in sorted(candidates, key=lambda p: (-p.count("/"), p)):
        if candidate.startswith(".github/"):
            ops.append({"op": "rmdir_if_empty", "path": candidate})
    return ops


def make_plan(repo, options):
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    analysis = analyze(repo, options)
    ops, summaries, ambiguities = plan_operations(repo, analysis, options)
    classification, marker = classify_legacy_files(repo, manifest)
    warnings = list(analysis["warnings"])
    removal = []
    if options["remove_legacy_files"]:
        if not options["confirm_replacement"]:
            analysis["blockers"].append({"error": "confirmation_required",
                                         "message": "--remove-legacy-files needs --confirm-replacement-installed: confirm the SDP package is installed and loads before removing copied files"})
        elif not marker:
            analysis["blockers"].append({"error": "no_installer_marker",
                                         "message": "No .github/sdp-version marker was found, so copied files cannot be told apart from APM-managed ones; nothing will be removed"})
        else:
            removal = removal_operations(repo, classification)
    if classification["customized"]:
        warnings.append("Customized copies are kept: " + ", ".join(classification["customized"]))
    if classification["apm_managed"]:
        warnings.append("APM-managed files are kept: " + ", ".join(classification["apm_managed"][:5]) + (" ..." if len(classification["apm_managed"]) > 5 else ""))
    all_ops = ops + removal
    for op in all_ops:
        checked(repo, op["path"])
    report = {"layout": analysis["layout"], "packages": summaries, "ambiguities": ambiguities,
              "blockers": analysis["blockers"], "warnings": warnings,
              "legacy_files": {k: v for k, v in classification.items()},
              "operations": [{"op": o["op"], "path": o["path"]} for o in all_ops]}
    return report, all_ops


# --- applying, journaling, restoring --------------------------------------

def backup_dir_for(repo):
    checked(repo, BACKUP_ROOT)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return repo / BACKUP_ROOT / stamp


def replace_with_retry(source, destination):
    # Windows can briefly deny a rename while an indexer or scanner holds the new file.
    for attempt in range(8):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_json_atomic(path, data):
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(data, indent=1))
        handle.flush()
        os.fsync(handle.fileno())
    replace_with_retry(temporary, path)


def op_bytes(op):
    if "bytes_b64" in op:
        return bytes.fromhex(op["bytes_b64"])
    return op["text"].encode("utf-8")


def journal_path_problem(path, kind, allowed):
    """Why a journal path is not one this tool may write, or None. The journal is plain data in the repository, so it is never trusted."""
    if not isinstance(path, str) or not path or path != path.strip() or "\\" in path or path.startswith("/"):
        return "is not a plain relative path"
    parts = path.split("/")
    for part in parts:
        bare = part.rstrip(". ").lower()
        if part in ("", ".", "..") or ":" in part or part != part.rstrip(". ") or bare == ".git" or bare.startswith("git~"):
            return "is absolute, escapes the repository, or touches .git"
    if parts[0] == "spec":
        return None
    if kind == "dir":
        return None if any(item.startswith(path + "/") for item in allowed) else "is not a directory the migration may touch"
    return None if path in allowed else "is not a file the migration may write"


def allowed_write_paths():
    """Files outside spec/ the migration may write: the copied files of earlier releases and the installer marker."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    allowed = {".github/sdp-version"}
    for release in manifest["releases"].values():
        allowed.update(release["files"])
    return allowed


def load_journal(repo, journal_path):
    """Read a journal and refuse it before anything is written if it names a path the migration could not have written."""
    try:
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise MigrationError(EXIT_CONFLICT, "journal_unreadable", f"{journal_path.name} cannot be read ({error}); nothing was changed")
    operations = journal.get("operations") if isinstance(journal, dict) else None
    created = journal.get("created_dirs", []) if isinstance(journal, dict) else None
    if not (isinstance(operations, list) and isinstance(created, list) and all(isinstance(entry, dict) for entry in operations)):
        raise MigrationError(EXIT_CONFLICT, "journal_untrusted", "The journal is not a migration journal; nothing was changed")
    allowed = allowed_write_paths()
    for entry in operations:
        kind = "dir" if entry.get("op") == "rmdir_if_empty" else "file"
        problem = None if entry.get("op") in ("write", "remove", "rmdir_if_empty") else "has an unknown operation"
        problem = problem or journal_path_problem(entry.get("path"), kind, allowed)
        if problem:
            raise MigrationError(EXIT_CONFLICT, "journal_untrusted",
                                 f"The journal names {entry.get('path')!r}, which {problem}; the journal is not trusted and nothing was changed. "
                                 "Delete the backup folder by hand if you did not create it with this tool")
    for directory in created:
        problem = journal_path_problem(directory, "dir", allowed)
        if problem:
            raise MigrationError(EXIT_CONFLICT, "journal_untrusted",
                                 f"The journal names {directory!r}, which {problem}; the journal is not trusted and nothing was changed")
        checked(repo, directory)
    for entry in operations:
        checked(repo, entry["path"])
    return journal


def bound_record_finished(repo, entry):
    """A bound entry is complete once its path holds the schema 4 record the migration wrote."""
    try:
        record = json.loads(checked(repo, entry["path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError, MigrationError, KeyError, TypeError, AttributeError):
        return False
    return isinstance(record, dict) and record.get("schema_version") == 4 and isinstance(record.get("migrated_from"), dict)


def incomplete_journals(repo):
    root = repo / BACKUP_ROOT
    found = []
    if root.is_dir() and not is_link(root):
        for journal in sorted(root.glob("*/journal.json")):
            try:
                data = json.loads(journal.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                found.append(journal.parent)
                continue
            if not isinstance(data, dict) or not isinstance(data.get("operations", []), list):
                found.append(journal.parent)
                continue
            if data.get("restored"):
                continue
            bound = [entry for entry in data["operations"] if isinstance(entry, dict) and entry.get("bound")]
            if not data.get("complete") or not all(bound_record_finished(repo, entry) for entry in bound):
                found.append(journal.parent)
    return found


def write_file_atomic(target, data):
    temporary = target.with_name(target.name + ".sdp-tmp")
    try:
        temporary.write_bytes(data)
        with open(temporary, "r+b") as handle:
            os.fsync(handle.fileno())
        replace_with_retry(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def bind_candidate(record, candidate):
    bound = json.loads(json.dumps(record))
    bound["candidate"] = candidate
    for result in bound["stage_results"]:
        result["candidate_fingerprint"] = candidate["fingerprint"]
    return bound


def apply_plan(repo, ops, records_to_check):
    pending = incomplete_journals(repo)
    if pending:
        raise MigrationError(EXIT_CONFLICT, "incomplete_migration",
                             "An earlier migration did not finish: run `restore --backup " + pending[0].relative_to(repo).as_posix() + "`")
    for op in ops:
        checked(repo, op["path"])
        if op["op"] == "write" and op["mode"] == "create" and repo.joinpath(*op["path"].split("/")).exists():
            raise MigrationError(EXIT_CONFLICT, "exists", f"{op['path']} already exists; nothing was changed")
    backup = backup_dir_for(repo)
    files = backup / "files"
    files.mkdir(parents=True)
    journal_path = backup / "journal.json"
    entries = []
    for op in ops:
        target = repo.joinpath(*op["path"].split("/"))
        entry = {"op": op["op"], "path": op["path"], "existed": target.is_file(), "done": False}
        if op["op"] == "remove" and not target.is_file():
            continue
        if target.is_file():
            data = read_bytes(target)
            destination = files.joinpath(*op["path"].split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            entry["backup_sha256"] = sha(data)
        if op.get("bound"):
            entry["bound"] = True
        elif op["op"] == "write":
            entry["written_sha256"] = sha(op_bytes(op))
        entries.append(entry)
    journal = {"version": 1, "tool": TOOL, "started": now(), "complete": False, "restored": False,
               "operations": entries, "created_dirs": []}
    write_json_atomic(journal_path, journal)
    todo = [op for op in ops if not (op["op"] == "remove" and not repo.joinpath(*op["path"].split("/")).is_file())]
    pairs = list(zip(todo, entries))
    try:
        for op, entry in pairs:
            if op.get("bound"):
                continue
            target = repo.joinpath(*op["path"].split("/"))
            entry["started"] = True
            write_json_atomic(journal_path, journal)
            if op["op"] == "write":
                missing = []
                for parent in target.parents:
                    if parent == repo or parent.exists():
                        break
                    missing.append(parent)
                for parent in reversed(missing):
                    journal["created_dirs"].append(parent.relative_to(repo).as_posix())
                    write_json_atomic(journal_path, journal)
                    parent.mkdir()
                write_file_atomic(target, op_bytes(op))
            elif op["op"] == "remove":
                target.unlink()
            elif op["op"] == "rmdir_if_empty":
                try:
                    target.rmdir()
                    entry["removed_dir"] = True
                except OSError:
                    pass
            entry["done"] = True
            write_json_atomic(journal_path, journal)
        bound = [(op, entry) for op, entry in pairs if op.get("bound")]
        if bound:
            # The candidate covers the backup and journal, so both reach their final state before the fingerprint
            # is computed and the bound record is the very last write of the run.
            for _, entry in bound:
                entry["started"] = entry["done"] = True
            journal["complete"] = True
            write_json_atomic(journal_path, journal)
            for op, _ in bound:
                folder = op["path"].rsplit("/", 1)[0]
                candidate = core.compute_candidate(repo, op["record"]["candidate"]["base_revision"], folder)
                record = bind_candidate(op["record"], candidate)
                write_file_atomic(repo.joinpath(*op["path"].split("/")), (json.dumps(record, indent=2) + "\n").encode("utf-8"))
        problems = verify_records(repo, records_to_check)
        if problems:
            raise MigrationError(EXIT_BLOCKED, "validation_failed", "; ".join(problems[:3]))
    except BaseException as error:
        restored = restore_backup(repo, backup)
        if isinstance(error, MigrationError):
            raise MigrationError(error.code, error.error, f"{error.message}; everything was restored ({restored} items)")
        raise MigrationError(EXIT_CONFLICT, "apply_failed", f"{error}; everything was restored ({restored} items)")
    if not journal["complete"]:
        journal["complete"] = True
        write_json_atomic(journal_path, journal)
    return backup


def verify_records(repo, records):
    """Validate each written record against its plan and, when it carries a candidate, the tree as it is now."""
    problems = []
    for relative in records:
        path = repo.joinpath(*relative.split("/"))
        folder = relative.rsplit("/", 1)[0]
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            plan_path = repo.joinpath(*folder.split("/"), "PLAN.md")
            plan = core.parse_plan(read_text(plan_path)) if plan_path.is_file() else None
            candidate = record.get("candidate") if isinstance(record, dict) else None
            current = None
            if isinstance(candidate, dict) and record.get("delivery_status") in ("awaiting-acceptance", "changes-requested"):
                current = core.compute_candidate(repo, candidate["base_revision"], folder)["fingerprint"]
                if current != candidate["fingerprint"]:
                    problems.append(f"{relative}: the candidate no longer matches the working tree")
        except (OSError, ValueError, KeyError, TypeError, core.ProtocolError, MigrationError) as error:
            problems.append(f"{relative}: {getattr(error, 'message', error)}")
            continue
        problems += [f"{relative}: {item}" for item in core.validate_record(record, plan, current)]
    return problems


def is_bound_output(target, original_sha256):
    """True when target is still the schema 4 record the migration wrote (unchanged revision) over the original with this hash."""
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    migrated = record.get("migrated_from") if isinstance(record, dict) else None
    return (isinstance(migrated, dict) and migrated.get("original_sha256") == original_sha256
            and record.get("state_revision") == 1)


def restore_backup(repo, backup):
    journal_path = backup / "journal.json"
    journal = load_journal(repo, journal_path)
    restored = 0
    conflicts = []
    for entry in reversed(journal["operations"]):
        if not entry.get("started"):
            continue
        target = repo.joinpath(*entry["path"].split("/"))
        stray = target.with_name(target.name + ".sdp-tmp")
        if stray.is_file():
            stray.unlink()
        current = sha(target.read_bytes()) if target.is_file() else None
        existed = entry.get("existed") is True
        if entry["op"] == "write" and not existed:
            if current is None:
                continue
            if current == entry.get("written_sha256"):
                target.unlink()
                restored += 1
            else:
                conflicts.append(entry["path"])
        elif entry["op"] in ("write", "remove") and existed:
            source = backup / "files" / Path(*entry["path"].split("/"))
            if is_link(source) or not source.is_file() or sha(source.read_bytes()) != entry.get("backup_sha256"):
                conflicts.append(entry["path"] + " (backup missing or altered)")
                continue
            if current == entry.get("backup_sha256"):
                continue
            written_by_migration = current == entry.get("written_sha256") or (
                entry.get("bound") and is_bound_output(target, entry.get("backup_sha256")))
            if current is not None and not written_by_migration:
                conflicts.append(entry["path"])
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            restored += 1
        elif entry["op"] == "rmdir_if_empty" and entry.get("removed_dir"):
            target.mkdir(parents=True, exist_ok=True)
    for directory in reversed(journal.get("created_dirs", [])):
        try:
            repo.joinpath(*directory.split("/")).rmdir()
        except OSError:
            pass
    if conflicts:
        raise MigrationError(EXIT_CONFLICT, "restore_conflict",
                             "Some files changed since the migration and were left alone: " + ", ".join(conflicts) +
                             ". Move or revert those files, then run restore again; every other file was already restored")
    journal["restored"] = True
    write_json_atomic(journal_path, journal)
    return restored


# --- command line -----------------------------------------------------------

def parse_status_map(values):
    mapping = {}
    for item in values:
        key, _, status = item.partition("=")
        if not (core.TOKEN_RE.match(key) and status in KNOWN_STATUSES):
            raise MigrationError(EXIT_USAGE, "usage", f"--status-map expects <id>=<{'|'.join(KNOWN_STATUSES)}>, got {item!r}")
        mapping[key] = status
    return mapping


def parse_decide(values, by, feedback):
    decisions = {}
    for item in values:
        key, _, decision = item.partition("=")
        if not (core.TOKEN_RE.match(key) and decision in TERMINAL_STATUSES):
            raise MigrationError(EXIT_USAGE, "usage", f"--decide expects <package id>=<{'|'.join(TERMINAL_STATUSES)}>, got {item!r}")
        if key in decisions:
            raise MigrationError(EXIT_USAGE, "usage", f"--decide names {key} twice")
        decisions[key] = decision
    if decisions and core.not_a_human(by or ""):
        raise MigrationError(EXIT_USAGE, "human_required", "--decide needs --by with the name of the human who makes the decision, not an agent identity or a placeholder")
    if not decisions and (by or feedback):
        raise MigrationError(EXIT_USAGE, "usage", "--by and --feedback only apply together with --decide")
    return decisions


def main(argv=None):
    global core
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "apply"):
        sub = commands.add_parser(name)
        sub.add_argument("--status-map", action="append", default=[], help="<package id or slug>=<status> for an ambiguous status")
        sub.add_argument("--remove-legacy-files", action="store_true", help="move verified copied SDP files into the backup")
        sub.add_argument("--confirm-replacement-installed", action="store_true")
        sub.add_argument("--profile-floor", default=DEFAULT_POLICY["profile_floor"],
                         help="project profile floor applied to converted records (Lean, Balanced, or Compliance); schema 3 records none")
        sub.add_argument("--epic-security-policy", default=DEFAULT_POLICY["epic_security_policy"],
                         help="project epic security policy applied to converted records")
        sub.add_argument("--mandatory-stage", action="append", default=[],
                         help="stage the project always requires (developer, reviewer, security, qa); repeatable")
        sub.add_argument("--decide", action="append", default=[], metavar="ID=accepted|rejected",
                         help="close an open schema 3 awaiting-acceptance package with your explicit decision (needs --by)")
        sub.add_argument("--by", help="the human who makes the --decide decision")
        sub.add_argument("--feedback", help="optional text recorded with the --decide decision")
    commands.add_parser("status")
    restore = commands.add_parser("restore")
    restore.add_argument("--backup", required=True, help="backup folder under .sdp-backup")
    arguments = parser.parse_args(argv)
    try:
        core = load_core()
        repo = Path(os.path.realpath(arguments.repo))
        if not repo.is_dir():
            raise MigrationError(EXIT_USAGE, "repo_missing", f"Not a directory: {repo}")
        if arguments.command == "status":
            pending = incomplete_journals(repo)
            print(json.dumps({"ok": True, "incomplete": [p.relative_to(repo).as_posix() for p in pending]}, indent=2))
            return EXIT_OK
        if arguments.command == "restore":
            requested = arguments.backup
            if os.path.isabs(requested):
                requested = os.path.relpath(os.path.realpath(requested), repo)
            requested = os.path.normpath(requested).replace("\\", "/")
            backup = checked(repo, requested)
            if not (backup / "journal.json").is_file() or BACKUP_ROOT not in backup.relative_to(repo).parts[:1]:
                raise MigrationError(EXIT_USAGE, "backup_missing", f"No journal in {arguments.backup}")
            restored = restore_backup(repo, backup)
            print(json.dumps({"ok": True, "restored": restored}, indent=2))
            return EXIT_OK
        policy = {"profile_floor": arguments.profile_floor, "epic_security_policy": arguments.epic_security_policy,
                  "mandatory_stages": sorted(set(arguments.mandatory_stage))}
        if policy["profile_floor"] not in core.PROFILES:
            raise MigrationError(EXIT_USAGE, "usage", f"--profile-floor must be one of {', '.join(core.PROFILES)}")
        if policy["epic_security_policy"] not in core.EPIC_POLICIES:
            raise MigrationError(EXIT_USAGE, "usage", f"--epic-security-policy must be one of {', '.join(core.EPIC_POLICIES)}")
        if any(stage not in core.STAGES for stage in policy["mandatory_stages"]):
            raise MigrationError(EXIT_USAGE, "usage", f"--mandatory-stage must be one of {', '.join(core.STAGES)}")
        options = {"status_map": parse_status_map(arguments.status_map),
                   "remove_legacy_files": arguments.remove_legacy_files,
                   "confirm_replacement": arguments.confirm_replacement_installed,
                   "policy": policy,
                   "decide": parse_decide(arguments.decide, arguments.by, arguments.feedback),
                   "by": arguments.by, "feedback": arguments.feedback}
        if arguments.command == "apply":
            pending = incomplete_journals(repo)
            if pending:
                raise MigrationError(EXIT_CONFLICT, "incomplete_migration",
                                     "An earlier migration did not finish: run `restore --backup " + pending[0].relative_to(repo).as_posix() + "`")
        MAPPED_USED.clear()
        DECIDED_USED.clear()
        report, ops = make_plan(repo, options)
        for key in options["status_map"]:
            if key not in MAPPED_USED:
                report["blockers"].append({"error": "unknown_status_map_target", "message": f"--status-map {key} does not match any package"})
        for key in options["decide"]:
            if key not in DECIDED_USED:
                report["blockers"].append({"error": "unknown_decide_target", "message": f"--decide {key} does not match an open schema 3 package"})
        report["mode"] = arguments.command
        blocked = bool(report["blockers"] or report["ambiguities"])
        if report["layout"] == "current" and not ops:
            report["message"] = "Already on the current layout; nothing to do"
        if blocked:
            report["ok"] = False
            print(json.dumps(report, indent=2))
            return EXIT_BLOCKED
        if arguments.command == "apply" and ops:
            records = [op["path"] for op in ops if op["op"] == "write" and op["path"].endswith("/DELIVERY-RUN.json")]
            backup = apply_plan(repo, ops, records)
            report["backup"] = backup.relative_to(repo).as_posix()
        report["ok"] = True
        print(json.dumps(report, indent=2))
        return EXIT_OK
    except MigrationError as error:
        print(json.dumps({"ok": False, "error": error.error, "message": error.message}))
        return error.code


if __name__ == "__main__":
    sys.exit(main())
