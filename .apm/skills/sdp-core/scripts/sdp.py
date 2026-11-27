#!/usr/bin/env python3
"""Validate and update SDP delivery records (standard library only).

This checks records and enforces transitions. It is not a sandbox and cannot
prove who edited a file; see docs/PROTOCOL.md.
"""

import argparse
import contextlib
import datetime
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCHEMA_VERSION = 4
STATUSES = (
    "planned",
    "delivering",
    "blocked",
    "awaiting-acceptance",
    "changes-requested",
    "accepted",
    "rejected",
)
TERMINAL = ("accepted", "rejected")
STAGES = ("developer", "reviewer", "security", "qa")
OPTIONAL_STAGES = ("security", "qa")
VERDICTS = ("pass", "fail", "blocked", "not_applicable")
PROFILES = ("Lean", "Balanced", "Compliance")
EPIC_POLICIES = ("risk-based", "per-story", "epic-level", "waived")
DISPOSITIONS = ("confirmed", "not_present", "accepted_risk")
AGENT_PREFIXES = ("sdp.",)

EXIT_OK, EXIT_INVALID, EXIT_USAGE, EXIT_CONFLICT, EXIT_FINDINGS = 0, 1, 2, 3, 4

TRIGGER_RE = re.compile(r"^(security|qa):[A-Za-z0-9._-]+$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")
KEY_RE = re.compile(r"^([a-z][a-z0-9_]*):[ \t]*(.*)$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")

RECORD_FIELDS = (
    "schema_version",
    "run_id",
    "delivery_id",
    "workflow",
    "profile",
    "branch",
    "delivery_status",
    "state_revision",
    "policy",
    "plan",
    "candidate",
    "stage_results",
    "trigger_dispositions",
    "rejected_candidates",
    "human_corrections",
    "pending_audit",
    "acceptance",
    "blocked_reason",
    "capability_source",
    "migrated_from",
    "compliance",
)


class ProtocolError(Exception):
    def __init__(self, code, error, message):
        super().__init__(message)
        self.code = code
        self.error = error
        self.message = message


def invalid(error, message):
    return ProtocolError(EXIT_INVALID, error, message)


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


# --- plan frontmatter -----------------------------------------------------

def split_plan(text):
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise invalid("plan_frontmatter", "PLAN.md must start with frontmatter")
    end = text.find("\n---\n", 3)
    if end == -1:
        raise invalid("plan_frontmatter", "PLAN.md frontmatter is not closed")
    return text[4:end], text[end + 5:]


def parse_frontmatter(front):
    """Read flat scalar and inline-list pairs; reject everything else."""
    values = {}
    for line in front.split("\n"):
        if not line.strip():
            continue
        match = KEY_RE.match(line)
        if not match:
            raise invalid("plan_frontmatter", f"Unsupported frontmatter line: {line!r}")
        key, raw = match.group(1), match.group(2).strip()
        if key in values:
            raise invalid("plan_frontmatter", f"Duplicate frontmatter key: {key}")
        if raw.startswith("["):
            if not raw.endswith("]"):
                raise invalid("plan_frontmatter", f"Unclosed list for {key}")
            items = [item.strip() for item in raw[1:-1].split(",") if item.strip()]
            if not all(TOKEN_RE.match(item) for item in items):
                raise invalid("plan_frontmatter", f"Unsupported list item for {key}")
            values[key] = items
        elif raw[:1] in "{|>&*!":
            raise invalid("plan_frontmatter", f"Unsupported value for {key}")
        else:
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
                raw = raw[1:-1]
            values[key] = raw
    return values


APPROVAL_KEYS = ("status", "approved_by", "approved_at")


def plan_fingerprint(meta, body):
    """Digest of the body and every frontmatter field except the approval fields themselves."""
    extra = "\n".join(f"{key}={json.dumps(value)}" for key, value in sorted(meta.items()) if key not in APPROVAL_KEYS)
    return sha256_hex((body + "\0frontmatter\0" + extra).encode("utf-8"))


def parse_plan(text):
    front, body = split_plan(text)
    meta = parse_frontmatter(front)
    return {
        "status": meta.get("status", "draft"),
        "approved_by": meta.get("approved_by", "pending"),
        "approved_at": meta.get("approved_at", "pending"),
        "stories": meta.get("stories", []),
        "sequenced_after": meta.get("sequenced_after", []),
        "gates": meta.get("gates", "full"),
        "basis": meta.get("basis", ""),
        "fingerprint": plan_fingerprint(meta, body),
    }


def set_frontmatter(text, updates):
    normalized = text.replace("\r\n", "\n")
    front, body = split_plan(normalized)
    lines = front.split("\n") if front else []
    for key, value in updates.items():
        entry = f"{key}: {value}"
        for index, line in enumerate(lines):
            match = KEY_RE.match(line)
            if match and match.group(1) == key:
                lines[index] = entry
                break
        else:
            lines.append(entry)
    return "---\n" + "\n".join(lines) + "\n---\n" + body


PLACEHOLDERS = ("", "pending", "tbd", "todo", "none", "n/a", "na", "null", "unknown", "?", "-", "<identity>", "<iso timestamp>")


def is_placeholder(value):
    return not isinstance(value, str) or value.strip().lower() in PLACEHOLDERS or not value.strip()


def plan_is_approved(plan):
    return (
        isinstance(plan["status"], str)
        and plan["status"].strip() == "approved"
        and not not_a_human(plan["approved_by"])
        and not is_placeholder(plan["approved_at"])
    )


# --- candidate identity ---------------------------------------------------

def git(repo, *args):
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, check=False
        )
    except OSError as error:
        raise ProtocolError(EXIT_USAGE, "git_unavailable", f"Git is required: {error}")
    if done.returncode != 0:
        raise ProtocolError(
            EXIT_USAGE, "git_failed", done.stderr.decode("utf-8", "replace").strip()
        )
    return done.stdout


def head_revision(repo):
    return git(repo, "rev-parse", "--verify", "HEAD").decode().strip()


def _digest_path(path):
    if path.is_symlink():
        return sha256_hex(b"link:" + os.readlink(path).encode("utf-8", "surrogateescape"))
    if path.is_file():
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    return "DELETED"


def compute_candidate(repo, base_revision, exclude_prefix):
    git(repo, "rev-parse", "--verify", f"{base_revision}^{{commit}}")
    repo = Path(repo)
    tokens = git(repo, "diff", "--name-status", "-z", "--no-renames", base_revision, "--").split(b"\0")
    paths = set()
    for index in range(0, len(tokens) - 1, 2):
        paths.add(tokens[index + 1].decode("utf-8", "surrogateescape"))
    untracked = git(repo, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0")
    paths.update(item.decode("utf-8", "surrogateescape") for item in untracked if item)
    prefix = exclude_prefix.rstrip("/") + "/"
    paths = sorted(path for path in paths if not path.startswith(prefix))
    entries = [f"{path}\0{_digest_path(repo / path)}" for path in paths]
    return {
        "base_revision": base_revision,
        "changed_paths": paths,
        "fingerprint": sha256_hex("\n".join(entries).encode("utf-8", "surrogateescape")),
    }


# --- record structure -----------------------------------------------------

def _is_str(value):
    return isinstance(value, str) and value != ""


def _is_str_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def validate_structure(record):
    errors = []
    if not isinstance(record, dict):
        return ["Record must be a JSON object"]
    for field in RECORD_FIELDS:
        if field not in record:
            errors.append(f"Missing field: {field}")
    for field in record:
        if field not in RECORD_FIELDS:
            errors.append(f"Unknown field: {field}")
    if errors:
        return errors
    version = record["schema_version"]
    if version != SCHEMA_VERSION:
        return [
            "Unsupported newer schema_version; upgrade SDP"
            if isinstance(version, int) and version > SCHEMA_VERSION
            else "Legacy or invalid schema_version; migrate the record"
        ]
    for field in ("run_id", "delivery_id", "workflow"):
        if not _is_str(record[field]):
            errors.append(f"{field} must be a non-empty string")
    if record["profile"] not in PROFILES:
        errors.append("profile must be Lean, Balanced, or Compliance")
    if record["branch"] is not None and not isinstance(record["branch"], str):
        errors.append("branch must be a string or null")
    if record["delivery_status"] not in STATUSES:
        errors.append("delivery_status is not a supported status")
    for field in ("state_revision", "rejected_candidates", "human_corrections"):
        if not _is_int(record[field]):
            errors.append(f"{field} must be a non-negative integer")
    policy = record["policy"]
    if not isinstance(policy, dict) or set(policy) != {"profile_floor", "epic_security_policy", "mandatory_stages"}:
        errors.append("policy must contain profile_floor, epic_security_policy, mandatory_stages")
    else:
        if policy["profile_floor"] not in PROFILES:
            errors.append("policy.profile_floor is invalid")
        if policy["epic_security_policy"] not in EPIC_POLICIES:
            errors.append("policy.epic_security_policy is invalid")
        if not (_is_str_list(policy["mandatory_stages"]) and set(policy["mandatory_stages"]) <= set(STAGES)):
            errors.append("policy.mandatory_stages must list known stages")
    plan = record["plan"]
    if plan is not None:
        if not isinstance(plan, dict) or set(plan) != {"fingerprint", "approval"}:
            errors.append("plan must be null or contain fingerprint and approval")
        elif not FINGERPRINT_RE.match(str(plan["fingerprint"])) or not (
            isinstance(plan["approval"], dict)
            and set(plan["approval"]) == {"approved_by", "approved_at"}
            and all(_is_str(v) for v in plan["approval"].values())
        ):
            errors.append("plan fingerprint or approval snapshot is invalid")
    candidate = record["candidate"]
    if candidate is not None:
        if not isinstance(candidate, dict) or set(candidate) != {"base_revision", "changed_paths", "fingerprint"}:
            errors.append("candidate must be null or contain base_revision, changed_paths, fingerprint")
        elif not (
            _is_str(candidate["base_revision"])
            and _is_str_list(candidate["changed_paths"])
            and FINGERPRINT_RE.match(str(candidate["fingerprint"]))
        ):
            errors.append("candidate values are invalid")
    if not isinstance(record["stage_results"], list):
        errors.append("stage_results must be a list")
    else:
        for index, result in enumerate(record["stage_results"]):
            errors.extend(f"stage_results[{index}]: {item}" for item in _result_errors(result))
    if not isinstance(record["trigger_dispositions"], list):
        errors.append("trigger_dispositions must be a list")
    else:
        for index, item in enumerate(record["trigger_dispositions"]):
            errors.extend(f"trigger_dispositions[{index}]: {e}" for e in _disposition_errors(item))
    if not _is_str_list(record["pending_audit"]):
        errors.append("pending_audit must be a list of strings")
    acceptance = record["acceptance"]
    if not (
        isinstance(acceptance, dict)
        and set(acceptance) == {"decision", "decided_by", "decided_at", "feedback"}
        and acceptance["decision"] in ("pending", "accepted", "rejected")
    ):
        errors.append("acceptance is invalid")
    if record["blocked_reason"] is not None and not isinstance(record["blocked_reason"], str):
        errors.append("blocked_reason must be a string or null")
    if record["capability_source"] is not None and not (
        isinstance(record["capability_source"], str)
        and re.match(r"^(explicit|host:[A-Za-z0-9._-]+)$", record["capability_source"])
    ):
        errors.append("capability_source must be null, explicit, or host:<name>")
    migrated = record["migrated_from"]
    if migrated is not None and not (
        isinstance(migrated, dict)
        and set(migrated) == {"schema_version", "tool", "at", "original_sha256", "notes"}
        and migrated["schema_version"] in (2, 3)
        and _is_str(migrated["tool"]) and _is_str(migrated["at"])
        and FINGERPRINT_RE.match(str(migrated["original_sha256"]))
        and _is_str_list(migrated["notes"])
    ):
        errors.append("migrated_from must be null or describe the migrated legacy record")
    return errors


def _result_errors(result):
    if not isinstance(result, dict):
        return ["must be an object"]
    allowed = {
        "stage", "verdict", "candidate_fingerprint", "findings", "checks",
        "evidence", "detected_triggers", "next_action", "reason",
    }
    errors = [f"unknown field {key}" for key in result if key not in allowed]
    for key in ("stage", "verdict", "candidate_fingerprint"):
        if key not in result:
            errors.append(f"missing {key}")
    if errors:
        return errors
    if result["stage"] not in STAGES:
        errors.append("unknown stage")
    if result["verdict"] not in VERDICTS:
        errors.append("unknown verdict")
    if not FINGERPRINT_RE.match(str(result["candidate_fingerprint"])):
        errors.append("candidate_fingerprint is invalid")
    for key in ("findings", "checks", "evidence", "detected_triggers"):
        if key in result and not _is_str_list(result[key]):
            errors.append(f"{key} must be a list of strings")
    for trigger in result.get("detected_triggers", []) if _is_str_list(result.get("detected_triggers", [])) else []:
        if not TRIGGER_RE.match(trigger):
            errors.append(f"invalid trigger {trigger!r}")
    for key in ("next_action", "reason"):
        if key in result and result[key] is not None and not isinstance(result[key], str):
            errors.append(f"{key} must be a string or null")
    return errors


def _disposition_errors(item):
    if not isinstance(item, dict) or set(item) != {"trigger", "candidate_fingerprint", "disposition", "by", "reason"}:
        return ["must contain trigger, candidate_fingerprint, disposition, by, reason"]
    errors = []
    if not TRIGGER_RE.match(str(item["trigger"])):
        errors.append("invalid trigger")
    if not FINGERPRINT_RE.match(str(item["candidate_fingerprint"])):
        errors.append("invalid candidate_fingerprint")
    if item["disposition"] not in DISPOSITIONS:
        errors.append("invalid disposition")
    if not _is_str(item["by"]):
        errors.append("by is required")
    if item["reason"] is not None and not isinstance(item["reason"], str):
        errors.append("reason must be a string or null")
    return errors


# --- assurance rules ------------------------------------------------------

AGENT_WORDS = ("agent", "bot", "assistant", "copilot", "claude", "orchestrator", "automation")


def is_agent_identity(name):
    """Heuristic only: identities are asserted strings, not authenticated."""
    lowered = re.sub(r"[^a-z0-9.]+", " ", name.strip().lower())
    return (
        lowered.startswith(AGENT_PREFIXES)
        or lowered in STAGES
        or any(word in lowered.split() for word in AGENT_WORDS)
    )


def not_a_human(name):
    """True for placeholders and obvious agent identities; the one check for human-only decisions."""
    return is_placeholder(name) or is_agent_identity(name)


def all_triggers(record):
    found = []
    for result in record["stage_results"]:
        for trigger in result.get("detected_triggers", []):
            if trigger not in found:
                found.append(trigger)
    return found


def risk_accepted(record, trigger, fingerprint):
    return any(
        item["trigger"] == trigger
        and item["candidate_fingerprint"] == fingerprint
        and item["disposition"] == "accepted_risk"
        and item["reason"]
        and not not_a_human(item["by"])
        for item in record["trigger_dispositions"]
    )


def required_stages(record, fingerprint):
    policy = record["policy"]
    required = {"developer", "reviewer"} | set(policy["mandatory_stages"])
    if "Compliance" in (record["profile"], policy["profile_floor"]):
        required |= set(OPTIONAL_STAGES)
    if policy["epic_security_policy"] == "per-story":
        required.add("security")
    for trigger in all_triggers(record):
        if not risk_accepted(record, trigger, fingerprint):
            required.add(trigger.split(":", 1)[0])
    return required


def latest_result(record, stage, fingerprint):
    matches = [
        result for result in record["stage_results"]
        if result["stage"] == stage and result["candidate_fingerprint"] == fingerprint
    ]
    return matches[-1] if matches else None


def unsatisfied_stages(record, fingerprint):
    reasons = []
    for stage in sorted(required_stages(record, fingerprint)):
        result = latest_result(record, stage, fingerprint)
        if result is None:
            reasons.append(f"{stage}: no result for the current candidate")
        elif result["verdict"] != "pass":
            reasons.append(f"{stage}: latest verdict is {result['verdict']}")
    return reasons


# --- semantic validation --------------------------------------------------

def validate_record(record, plan=None, current_fingerprint=None):
    errors = validate_structure(record)
    if errors:
        return errors
    status = record["delivery_status"]
    if PROFILES.index(record["profile"]) < PROFILES.index(record["policy"]["profile_floor"]):
        errors.append("profile is below the project profile floor")
    for index, result in enumerate(record["stage_results"]):
        if result["stage"] in ("developer", "reviewer") and result["verdict"] == "not_applicable":
            errors.append(f"stage_results[{index}]: {result['stage']} cannot be not_applicable")
        if result["verdict"] in ("fail", "blocked") and not result.get("findings"):
            errors.append(f"stage_results[{index}]: {result['verdict']} needs findings")
        if result["verdict"] == "not_applicable" and not result.get("reason"):
            errors.append(f"stage_results[{index}]: not_applicable needs a reason")
    for index, item in enumerate(record["trigger_dispositions"]):
        stage = item["trigger"].split(":", 1)[0]
        if item["disposition"] == "accepted_risk":
            if not_a_human(item["by"]) or not item["reason"]:
                errors.append(f"trigger_dispositions[{index}]: accepted_risk needs a human and a reason")
        elif item["by"] != stage:
            errors.append(f"trigger_dispositions[{index}]: only the {stage} stage can record {item['disposition']}")
    if status in ("delivering", "blocked", "changes-requested", "awaiting-acceptance"):
        if record["plan"] is None:
            errors.append("An approved plan binding is required")
        elif plan is not None:
            errors.extend(plan_binding_errors(record, plan))
    if status == "blocked" and not record["blocked_reason"]:
        errors.append("blocked status needs blocked_reason")
    if status in ("awaiting-acceptance", "accepted"):
        candidate = record["candidate"]
        if record["migrated_from"] is not None and status == "accepted":
            pass  # historical evidence from an earlier schema cannot be re-verified; see migrated_from
        elif candidate is None:
            errors.append(f"{status} requires a candidate")
        else:
            errors.extend(unsatisfied_stages(record, candidate["fingerprint"]))
            if (
                status == "awaiting-acceptance"
                and current_fingerprint is not None
                and current_fingerprint != candidate["fingerprint"]
            ):
                errors.append("The working tree changed after assurance; results are stale")
    acceptance = record["acceptance"]
    if status == "accepted" and not (
        acceptance["decision"] == "accepted" and _is_str(acceptance["decided_by"]) and not not_a_human(acceptance["decided_by"])
    ):
        errors.append("accepted requires a recorded human decision")
    if status == "rejected" and acceptance["decision"] != "rejected":
        errors.append("rejected requires a recorded decision")
    if status not in TERMINAL and acceptance["decision"] != "pending":
        errors.append("acceptance decision recorded before a terminal status")
    return errors


def plan_binding_errors(record, plan):
    binding = record["plan"]
    errors = []
    if plan["fingerprint"] != binding["fingerprint"]:
        errors.append("PLAN.md changed after approval; approval is stale")
    if not plan_is_approved(plan):
        errors.append("PLAN.md is not approved")
    elif (
        plan["approved_by"] != binding["approval"]["approved_by"]
        or plan["approved_at"] != binding["approval"]["approved_at"]
    ):
        errors.append("PLAN.md approval metadata differs from the recorded approval")
    return errors


# --- transitions ----------------------------------------------------------

ALLOWED = {
    "planned": ("delivering",),
    "delivering": ("blocked", "awaiting-acceptance", "changes-requested", "planned", "rejected"),
    "blocked": ("delivering",),
    "changes-requested": ("delivering", "planned", "rejected"),
    "awaiting-acceptance": ("accepted", "changes-requested", "rejected"),
    "accepted": (),
    "rejected": (),
}


def new_record(delivery_id, workflow, profile, policy):
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": f"{delivery_id}-run-1",
        "delivery_id": delivery_id,
        "workflow": workflow,
        "profile": profile,
        "branch": None,
        "delivery_status": "planned",
        "state_revision": 0,
        "policy": policy,
        "plan": None,
        "candidate": None,
        "stage_results": [],
        "trigger_dispositions": [],
        "rejected_candidates": 0,
        "human_corrections": 0,
        "pending_audit": [],
        "acceptance": {"decision": "pending", "decided_by": None, "decided_at": None, "feedback": None},
        "blocked_reason": None,
        "capability_source": None,
        "migrated_from": None,
        "compliance": None,
    }


def bind_plan(record, plan):
    if record["delivery_status"] != "planned":
        raise invalid("invalid_transition", "A plan can only be approved while the package is planned")
    updated = json.loads(json.dumps(record))
    updated["plan"] = {
        "fingerprint": plan["fingerprint"],
        "approval": {"approved_by": plan["approved_by"], "approved_at": plan["approved_at"]},
    }
    return updated


def transition(record, to, context):
    """Return a new record or raise. `context` supplies facts read from disk."""
    current = record["delivery_status"]
    if current in TERMINAL:
        raise invalid("terminal_state", f"{current} is final")
    if to not in ALLOWED[current]:
        raise invalid("invalid_transition", f"{current} -> {to} is not allowed")
    updated = json.loads(json.dumps(record))
    plan = context["plan"]
    human = context.get("decided_by")
    reason = context.get("reason")

    def need_human():
        if not human or not_a_human(human):
            raise invalid("human_required", "This decision needs a named human, not an agent identity")

    if to == "delivering":
        if updated["plan"] is None:
            raise invalid("plan_unapproved", "Approve the plan before delivery")
        errors = plan_binding_errors(updated, plan)
        if errors:
            raise invalid("plan_stale", "; ".join(errors))
        if current == "planned":
            capabilities = set(context.get("capabilities", ()))
            missing = set(context.get("required_capabilities", ("implement", "technical-review"))) - capabilities
            if missing:
                raise invalid("capability_missing", f"Required capabilities unavailable: {', '.join(sorted(missing))}")
            for prerequisite in plan["sequenced_after"]:
                if context["prerequisites"].get(prerequisite) != "accepted":
                    raise invalid("prerequisite_open", f"{prerequisite} must be accepted first")
            for story in plan["stories"]:
                other = context["open_story_owners"].get(story)
                if other:
                    raise invalid("story_conflict", f"{story} already belongs to open package {other}")
            updated["candidate"] = {
                "base_revision": context["head"], "changed_paths": [], "fingerprint": context["fingerprint"],
            }
            updated["capability_source"] = context.get("capability_source", "explicit")
        if current == "changes-requested":
            if updated["rejected_candidates"] >= 2 and not context.get("human_guided"):
                raise invalid("escalation_required", "Two candidates were rejected; a human must guide the next repair")
            if context.get("human_guided"):
                need_human()
                updated["human_corrections"] += 1
        updated["blocked_reason"] = None
    elif to == "blocked":
        if not reason:
            raise invalid("reason_required", "blocked needs a reason")
        updated["blocked_reason"] = reason
    elif to == "awaiting-acceptance":
        errors = plan_binding_errors(updated, plan)
        if errors:
            raise invalid("plan_stale", "; ".join(errors))
        candidate = {**updated["candidate"], **context["candidate"]}
        updated["candidate"] = candidate
        remaining = unsatisfied_stages(updated, candidate["fingerprint"])
        if remaining:
            raise invalid("assurance_incomplete", "; ".join(remaining))
    elif to == "changes-requested":
        if current == "awaiting-acceptance":
            need_human()
            if not reason:
                raise invalid("reason_required", "Describe the requested change")
            updated["human_corrections"] += 1
        else:
            raise invalid("invalid_transition", "A failing stage result moves delivery to changes-requested")
    elif to == "planned":
        if not reason:
            raise invalid("reason_required", "State why the plan must change")
        updated["plan"] = None
        updated["candidate"] = None
    elif to == "accepted":
        need_human()
        candidate = updated["candidate"]
        if context["fingerprint"] != candidate["fingerprint"]:
            raise invalid("evidence_stale", "The working tree changed after assurance; rerun the affected stages")
        errors = validate_record({**updated, "delivery_status": "awaiting-acceptance"}, plan, context["fingerprint"])
        if errors:
            raise invalid("assurance_incomplete", "; ".join(errors))
        updated["acceptance"] = {"decision": "accepted", "decided_by": human, "decided_at": now(), "feedback": reason}
    elif to == "rejected":
        need_human()
        updated["acceptance"] = {"decision": "rejected", "decided_by": human, "decided_at": now(), "feedback": reason}
    updated["delivery_status"] = to
    return updated


def unreported_stages(record, fingerprint):
    """Required assurance stages that have no result at all for the candidate."""
    return [
        stage for stage in STAGE_ORDER[1:]
        if stage in required_stages(record, fingerprint) and latest_result(record, stage, fingerprint) is None
    ]


def has_failure(record, fingerprint):
    return any(
        result["verdict"] == "fail" and result["candidate_fingerprint"] == fingerprint
        for result in record["stage_results"]
    )


def record_result(record, result, fingerprint, parallel=False):
    """Add a stage result for the current candidate; may block or reject it.

    A failing result normally returns the package for repair at once. When it belongs to a set of
    stages dispatched together (`parallel`), repair waits until every required stage has a result.
    """
    result = {**result, "candidate_fingerprint": fingerprint}
    if any(existing == result for existing in record["stage_results"]):
        return record
    if record["delivery_status"] != "delivering":
        raise invalid("invalid_transition", "Results are recorded only while delivering")
    errors = _result_errors(result)
    if errors:
        raise invalid("invalid_result", "; ".join(errors))
    stage, verdict = result["stage"], result["verdict"]
    if stage in ("developer", "reviewer") and verdict == "not_applicable":
        raise invalid("mandatory_stage", f"{stage} is mandatory and cannot be not_applicable")
    if verdict in ("fail", "blocked") and not result.get("findings"):
        raise invalid("invalid_result", f"{verdict} needs findings")
    if verdict == "not_applicable" and not result.get("reason"):
        raise invalid("invalid_result", "not_applicable needs a reason")
    if stage != "developer" and (
        latest_result(record, "developer", fingerprint) is None
        or latest_result(record, "developer", fingerprint)["verdict"] != "pass"
    ):
        raise invalid("developer_first", "Record a passing developer result for this candidate first")
    if verdict == "not_applicable" and stage in required_stages(record, fingerprint):
        raise invalid("stage_required", f"{stage} is required and cannot be not_applicable")
    prior = latest_result(record, stage, fingerprint)
    if prior is not None and prior["verdict"] == "fail" and verdict != "fail":
        raise invalid("candidate_unchanged", f"The candidate is unchanged since it failed {stage}; change it before rerunning")
    updated = json.loads(json.dumps(record))
    if verdict == "fail" and not any(
        existing["verdict"] == "fail" and existing["candidate_fingerprint"] == fingerprint
        for existing in updated["stage_results"]
    ):
        updated["rejected_candidates"] += 1
    updated["stage_results"].append(result)
    if verdict == "blocked":
        updated["delivery_status"] = "blocked"
        updated["blocked_reason"] = "; ".join(result["findings"])
    elif verdict == "fail" and not parallel:
        updated["delivery_status"] = "changes-requested"
    elif (
        stage != "developer"
        and has_failure(updated, fingerprint)
        and not unreported_stages(updated, fingerprint)
    ):
        updated["delivery_status"] = "changes-requested"
    return updated


def add_disposition(record, item):
    errors = _disposition_errors(item)
    if errors:
        raise invalid("invalid_disposition", "; ".join(errors))
    stage = item["trigger"].split(":", 1)[0]
    if item["disposition"] != "accepted_risk" and latest_result(record, stage, item["candidate_fingerprint"]) is None:
        raise invalid("invalid_disposition", f"The {stage} stage has not run for this candidate")
    updated = json.loads(json.dumps(record))
    updated["trigger_dispositions"].append(item)
    problems = [e for e in validate_record(updated) if e.startswith("trigger_dispositions")]
    if problems:
        raise invalid("invalid_disposition", "; ".join(problems))
    return updated


# --- storage --------------------------------------------------------------

def resolve_package(repo, package):
    repo = Path(repo).resolve()
    spec_root = (repo / "spec").resolve()
    target = Path(package)
    target = (target if target.is_absolute() else repo / target).resolve()
    if spec_root != target and spec_root not in target.parents:
        raise ProtocolError(EXIT_USAGE, "path_escape", "Package must be inside the repository spec/ folder")
    if not target.is_dir():
        raise ProtocolError(EXIT_USAGE, "package_missing", f"No such package folder: {package}")
    for name in ("PLAN.md", "DELIVERY-RUN.json"):
        path = target / name
        if path.is_symlink() or (path.exists() and spec_root not in path.resolve().parents):
            raise ProtocolError(EXIT_USAGE, "path_escape", f"{name} must be a regular file inside spec/")
    return repo, target


def lock_directory():
    """A per-user, owner-only folder: a shared temp folder lets another user hold or swap our lock files."""
    base = Path(os.path.realpath(tempfile.gettempdir()))
    if not hasattr(os, "getuid"):
        folder = base / "sdp-locks"
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    folder = base / f"sdp-locks-{os.getuid()}"
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ProtocolError(EXIT_USAGE, "lock_dir_unsafe", f"{folder} must be a directory owned by you and closed to others")
    return folder


def lock_path(record_path):
    # One file must map to one lock however its path is spelled (relative, "..", symlink, 8.3 name).
    canonical = os.path.normcase(os.path.realpath(record_path))
    return lock_directory() / (sha256_hex(canonical.encode("utf-8")) + ".lock")


exclusive_lock_held = False


@contextlib.contextmanager
def exclusive_lock(record_path):
    global exclusive_lock_held
    try:
        descriptor = os.open(lock_path(record_path), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as error:
        raise ProtocolError(EXIT_USAGE, "lock_unusable", f"Cannot open the writer lock: {error.strerror or type(error).__name__}")
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ProtocolError(EXIT_CONFLICT, "lock_held", "Another writer holds this record")
        exclusive_lock_held = True
        yield
    finally:
        exclusive_lock_held = False
        os.close(descriptor)


MAX_RECORD_BYTES = 5 * 1024 * 1024
MAX_PLAN_BYTES = 2 * 1024 * 1024


def read_limited(path, limit):
    path = Path(path)
    if path.is_symlink():
        raise ProtocolError(EXIT_USAGE, "path_escape", f"{path.name} must not be a symbolic link")
    if path.stat().st_size > limit:
        raise invalid("file_too_large", f"{path.name} exceeds {limit} bytes")
    return path.read_text(encoding="utf-8")


def read_record(path):
    try:
        return json.loads(read_limited(path, MAX_RECORD_BYTES))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as error:
        raise invalid("record_unreadable", f"Cannot read run record: {error}")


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


def write_atomic(path, record):
    path = Path(path)
    if path.is_symlink():
        raise ProtocolError(EXIT_USAGE, "path_escape", f"{path.name} must not be a symbolic link")
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".run-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_retry(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def stored_record(record_path, expected_revision):
    """Read the stored record under the lock and enforce the revision check."""
    stored = read_record(record_path)
    if stored is not None:
        problems = validate_structure(stored)
        if problems:
            raise invalid("record_invalid", "; ".join(problems))
        if expected_revision != stored["state_revision"]:
            raise ProtocolError(
                EXIT_CONFLICT, "stale_revision",
                f"Record is at revision {stored['state_revision']}, not {expected_revision}",
            )
    elif expected_revision not in (None, 0):
        raise ProtocolError(EXIT_CONFLICT, "stale_revision", "Record does not exist yet")
    return stored


def update_record(record_path, mutate, expected_revision, plan_path=None):
    """Under one lock: read record and plan, mutate, validate, replace atomically."""
    record_path = Path(record_path)
    with exclusive_lock(record_path):
        stored = stored_record(record_path, expected_revision)
        plan = parse_plan(read_limited(plan_path, MAX_PLAN_BYTES)) if plan_path else None
        updated = mutate(stored, plan)
        if updated is stored:
            return stored
        updated["state_revision"] = (stored["state_revision"] + 1) if stored else 1
        errors = validate_record(updated, plan)
        if errors:
            raise invalid("record_invalid", "; ".join(errors))
        write_atomic(record_path, updated)
        return updated


def approve_plan(record_path, plan_path, expected_revision, make_record, by, expected_fingerprint=None, gate_check=None):
    """Record approval in PLAN.md and the run record as one locked operation."""
    with exclusive_lock(record_path):
        stored = stored_record(record_path, expected_revision)
        if stored is not None and stored["delivery_status"] != "planned":
            raise invalid("invalid_transition", "A plan can only be approved while the package is planned")
        current = read_limited(plan_path, MAX_PLAN_BYTES)
        if expected_fingerprint and parse_plan(current)["fingerprint"] != expected_fingerprint:
            raise invalid("plan_changed", "PLAN.md changed since the human reviewed it; show the current plan and ask again")
        if gate_check is not None:
            gate_check(parse_plan(current))
        edited = set_frontmatter(
            current,
            {"status": "approved", "approved_by": by, "approved_at": now()},
        )
        updated = bind_plan(stored or make_record(), parse_plan(edited))
        updated["state_revision"] = (stored["state_revision"] + 1) if stored else 1
        errors = validate_record(updated)
        if errors:
            raise invalid("record_invalid", "; ".join(errors))
        write_atomic_text(plan_path, edited)
        write_atomic(record_path, updated)
        return updated


def open_story_owners(repo, current_dir):
    owners = {}
    for plan_path in sorted(Path(repo, "spec").glob("*/deliveries/*/PLAN.md")):
        folder = plan_path.parent
        if folder.resolve() == current_dir.resolve():
            continue
        record = read_record(folder / "DELIVERY-RUN.json")
        if record is not None and record.get("delivery_status") in TERMINAL:
            continue
        for story in parse_plan(read_limited(plan_path, MAX_PLAN_BYTES)).get("stories", []):
            owners.setdefault(story, folder.name)
    return owners


def prerequisite_statuses(repo, plan):
    statuses = {}
    for prerequisite in plan["sequenced_after"]:
        found = list(Path(repo, "spec").glob(f"*/deliveries/{prerequisite}/DELIVERY-RUN.json"))
        record = read_record(found[0]) if found else None
        statuses[prerequisite] = record.get("delivery_status", "unknown") if isinstance(record, dict) else "planned"
    return statuses


# --- workflows and next action ---------------------------------------------

DEFAULT_WORKFLOW_DIR = Path(__file__).resolve().parent.parent.parent / "sdp-workflows" / "workflows"


def workflow_dir():
    override = os.environ.get("SDP_WORKFLOW_DIR")
    return Path(override) if override else DEFAULT_WORKFLOW_DIR
STAGE_ORDER = ("developer", "reviewer", "security", "qa")
REQUIRED_KINDS = ("always", "on-trigger-or-policy")
ISOLATION_BY_STAGE = {"developer": "none", "reviewer": "independent", "security": "independent", "qa": "independent"}


def validate_workflow(document):
    errors = []
    if not isinstance(document, dict):
        return ["Workflow must be a JSON object"]
    if document.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not (isinstance(document.get("workflow"), str) and TOKEN_RE.match(document["workflow"])):
        errors.append("workflow must be a simple name")
    stages = document.get("stages")
    if not isinstance(stages, list) or [s.get("stage") if isinstance(s, dict) else None for s in stages] != list(STAGE_ORDER):
        errors.append("stages must be developer, reviewer, security, qa in that order")
    else:
        for item in stages:
            name = item["stage"]
            for key in ("capability", "skill"):
                if not (isinstance(item.get(key), str) and item[key]):
                    errors.append(f"{name}: {key} is required")
            if item.get("isolation") != ISOLATION_BY_STAGE[name]:
                errors.append(f"{name}: isolation must be {ISOLATION_BY_STAGE[name]}")
            if item.get("required") not in REQUIRED_KINDS:
                errors.append(f"{name}: required must be one of {', '.join(REQUIRED_KINDS)}")
            if name in ("developer", "reviewer") and item.get("required") != "always":
                errors.append(f"{name}: must be required always")
    limits = document.get("limits")
    if not (isinstance(limits, dict) and limits.get("rejected_candidates_before_escalation") == 2):
        errors.append("limits.rejected_candidates_before_escalation must be 2")
    capabilities = document.get("capabilities_required")
    if not (_is_str_list(capabilities) and {"implement", "technical-review", "independent-context"} <= set(capabilities)):
        errors.append("capabilities_required must include implement, technical-review, and independent-context")
    if not isinstance(document.get("pre_delivery", []), list):
        errors.append("pre_delivery must be a list")
    errors.extend(_gate_errors(document.get("gates")))
    return errors


GATE_ARTIFACTS = ("PRD", "BACKLOG", "EPIC", "DESIGN")
GATE_NUMBER = {"PRD": 1, "BACKLOG": 2, "EPIC": 2, "DESIGN": 3}


def _gate_errors(gates):
    if gates is None:
        return []
    if not isinstance(gates, list) or not gates:
        return ["gates must be a non-empty list when present"]
    errors, seen = [], []
    for index, gate in enumerate(gates):
        artifact = gate.get("artifact") if isinstance(gate, dict) else None
        if artifact not in GATE_NUMBER or gate.get("gate") != GATE_NUMBER[artifact]:
            errors.append(f"gates[{index}] must use artifact PRD (gate 1), BACKLOG or EPIC (gate 2), or DESIGN (gate 3)")
            continue
        if artifact in seen:
            errors.append(f"gates[{index}] repeats {artifact}")
        seen.append(artifact)
    if not errors and seen != [a for a in GATE_ARTIFACTS if a in seen]:
        errors.append("gates must follow PRD, BACKLOG, EPIC, DESIGN order")
    if not errors and not {"PRD", "BACKLOG", "DESIGN"} <= set(seen):
        errors.append("a workflow with gates must include PRD, BACKLOG, and DESIGN")
    return errors


def load_workflow(name):
    if not (isinstance(name, str) and TOKEN_RE.match(name)):
        raise invalid("workflow_unknown", "Invalid workflow name")
    path = workflow_dir() / f"{name}.json"
    try:
        document = json.loads(read_limited(path, MAX_PLAN_BYTES))
    except FileNotFoundError:
        raise invalid("workflow_unknown", f"No workflow definition named {name!r}")
    except (OSError, ValueError, RecursionError) as error:
        raise invalid("workflow_invalid", f"Cannot read workflow {name!r}: {error}")
    problems = validate_workflow(document)
    if problems:
        raise invalid("workflow_invalid", "; ".join(problems))
    return document


def _stage_action(workflow, stage, record, parallel=False, **extra):
    entry = next(item for item in workflow["stages"] if item["stage"] == stage)
    return {
        "action": "run-stage", "actor": "worker", "stage": stage,
        "capability": entry["capability"], "skill": entry["skill"], "isolation": entry["isolation"],
        "record_with": f"result --stage {stage} --verdict <verdict> --expected-revision {record['state_revision']}"
                       + (" --parallel" if parallel else ""),
        **extra,
    }


def _stages_action(workflow, stages, record, **extra):
    workers = []
    for stage in stages:
        single = _stage_action(workflow, stage, record, parallel=True)
        workers.append({key: single[key] for key in ("stage", "capability", "skill", "isolation", "record_with")})
    return {
        "action": "run-stages", "actor": "worker", "stages": list(stages), "workers": workers,
        "note": "Dispatch every listed stage concurrently on this same candidate, record each result "
                "with its record_with command (the revision advances after each record; re-read it), then call next",
        **extra,
    }


def _capability_gaps(workflow, stages, capabilities):
    gaps = {}
    for stage in stages:
        entry = next(item for item in workflow["stages"] if item["stage"] == stage)
        needed = {entry["capability"]}
        if entry["isolation"] == "independent":
            needed.add("independent-context")
        absent = sorted(needed - set(capabilities))
        if absent:
            gaps[stage] = absent
    return gaps


def _blocked_capability(base, stage, gaps):
    every = sorted({cap for caps in gaps.values() for cap in caps})
    return {**base, "action": "blocked-capability", "actor": "human", "stage": stage,
            "missing": every, "missing_by_stage": gaps,
            "reason": f"The host cannot provide {', '.join(every)}; self-review is not a substitute"}


def next_action(workflow, record, plan, fingerprint, capabilities=None):
    """Derive the single next step from stored facts; read-only and deterministic."""
    if record is None:
        if plan_is_approved(plan):
            return {"action": "approve-plan", "actor": "coordinator", "approved_by": plan["approved_by"],
                    "plan_fingerprint": plan["fingerprint"],
                    "reason": "PLAN.md is marked approved but no run record exists; record it with the approved_by name and --expect-plan-fingerprint"}
        return {"action": "await-plan-approval", "actor": "human", "plan_fingerprint": plan["fingerprint"],
                "reason": "Show the human this exact plan; a named human must approve it before any product change"}
    status = record["delivery_status"]
    revision = record["state_revision"]
    base = {"state_revision": revision, "status": status}
    if status in TERMINAL:
        return {**base, "action": "done", "actor": "none", "reason": f"The package is {status}"}
    if status == "awaiting-acceptance":
        stale = record["candidate"] and fingerprint != record["candidate"]["fingerprint"]
        return {**base, "action": "await-human-decision", "actor": "human",
                "options": ["accepted", "changes-requested", "rejected"],
                "warning": "The working tree changed after assurance; accepting is refused until changes are requested and assurance reruns" if stale else None}
    if record["plan"] is None:
        return {**base, "action": "await-plan-approval", "actor": "human", "plan_fingerprint": plan["fingerprint"],
                "reason": "The approval was voided; replan, then a named human must approve again"}
    binding = plan_binding_errors(record, plan)
    if binding:
        return {**base, "action": "replan", "actor": "human", "reason": "; ".join(binding),
                "then": "transition --to planned with a reason, edit the plan, and approve it again"}
    if status == "planned":
        granted = workflow["capabilities_required"] if capabilities is None else capabilities
        missing = sorted(set(workflow["capabilities_required"]) - set(granted))
        if missing:
            return {**base, "action": "blocked-capability", "actor": "human", "missing": missing,
                    "reason": f"The host cannot provide {', '.join(missing)}; delivery cannot start and self-review is not a substitute"}
        return {**base, "action": "start-delivery", "actor": "coordinator", "transition_to": "delivering",
                "capabilities_required": workflow["capabilities_required"]}
    if status == "blocked":
        return {**base, "action": "resolve-block", "actor": "human", "reason": record["blocked_reason"],
                "then": "transition --to delivering once the cause is cleared"}
    parallel = capabilities is not None and "parallel-workers" in capabilities
    if status == "changes-requested":
        if record["rejected_candidates"] >= workflow["limits"]["rejected_candidates_before_escalation"]:
            return {**base, "action": "escalate-to-human", "actor": "human",
                    "reason": "Two candidates were rejected; a human must guide the next repair or decide",
                    "options": ["transition --to delivering --human-guided --decided-by <human>",
                                "transition --to planned --reason <why>", "transition --to rejected --decided-by <human>"]}
        merged = [
            f for r in record["stage_results"]
            if r["verdict"] == "fail" and r["candidate_fingerprint"] == fingerprint for f in r.get("findings", [])
        ]
        extra = {"findings": merged} if parallel and merged else {}
        return {**base, "action": "resume-delivery", "actor": "coordinator", "transition_to": "delivering", **extra}
    results = [r for r in record["stage_results"] if r["candidate_fingerprint"] == fingerprint]
    failing = [r for r in results if r["verdict"] == "fail"]
    stages_needed = required_stages(record, fingerprint)
    present = {s: latest_result(record, s, fingerprint) for s in STAGE_ORDER}
    if parallel and present["developer"] is not None and present["developer"]["verdict"] == "pass":
        dispatch = [
            s for s in STAGE_ORDER[1:]
            if s in stages_needed and (present[s] is None or present[s]["verdict"] not in ("pass", "fail"))
        ]
        if dispatch:
            gaps = _capability_gaps(workflow, dispatch, capabilities)
            if gaps:
                return _blocked_capability(base, next(s for s in dispatch if s in gaps), gaps)
            extra = {}
            if failing:
                extra = {"findings_so_far": [f for r in failing for f in r.get("findings", [])],
                         "reason": "A stage already failed; the repair is withheld until every listed stage has reported"}
            return {**base, **_stages_action(workflow, dispatch, record, **extra)}
    if failing:
        return {**base, **_stage_action(workflow, "developer", record, repair=True,
                                        findings=[f for r in failing for f in r.get("findings", [])]),
                "reason": "The candidate failed review and is unchanged; the developer must change it, then record a developer result"}
    for stage in STAGE_ORDER:
        if stage != "developer" and stage not in stages_needed:
            continue
        result = present[stage]
        if result is None or result["verdict"] != "pass":
            if capabilities is not None:
                later_pending = [
                    later for later in STAGE_ORDER[STAGE_ORDER.index(stage):]
                    if later in stages_needed and (present[later] is None or present[later]["verdict"] != "pass")
                ]
                gaps = _capability_gaps(workflow, later_pending, capabilities)
                if stage in gaps:
                    return _blocked_capability(base, stage, gaps)
            stale_note = None
            if any(r["stage"] == stage for r in record["stage_results"]) and result is None:
                stale_note = "Earlier results for this stage belong to a previous candidate and are stale"
            return {**base, **_stage_action(workflow, stage, record, notes=stale_note)}
    return {**base, "action": "request-acceptance", "actor": "coordinator", "transition_to": "awaiting-acceptance",
            "required_stages": sorted(stages_needed)}


# --- host capability profiles ----------------------------------------------

DEFAULT_HOSTS_DIR = Path(__file__).resolve().parent.parent.parent / "sdp-workflows" / "hosts"
CAPABILITY_NAMES = (
    "implement", "technical-review", "security-review", "acceptance-validation", "independent-context",
    "parallel-workers",
)


def validate_host_profile(document):
    errors = []
    if not isinstance(document, dict):
        return ["Host profile must be a JSON object"]
    if document.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not (isinstance(document.get("host"), str) and TOKEN_RE.match(document["host"])):
        errors.append("host must be a simple name")
    capabilities = document.get("capabilities")
    if not (isinstance(capabilities, dict) and set(capabilities) == set(CAPABILITY_NAMES)):
        errors.append("capabilities must list exactly: " + ", ".join(CAPABILITY_NAMES))
    else:
        for name, entry in capabilities.items():
            if not (isinstance(entry, dict) and entry.get("provided") in (True, False, "unverified")):
                errors.append(f"{name}: provided must be true, false, or \"unverified\"")
            elif entry["provided"] is True and not (isinstance(entry.get("evidence"), list) and entry["evidence"]):
                errors.append(f"{name}: a verified capability must cite evidence")
    return errors


def load_host_capabilities(name):
    """Capabilities a host profile has verified; unverified means not provided."""
    if not (isinstance(name, str) and TOKEN_RE.match(name)):
        raise invalid("host_unknown", "Invalid host name")
    folder = Path(os.environ.get("SDP_HOSTS_DIR") or DEFAULT_HOSTS_DIR)
    try:
        document = json.loads(read_limited(folder / f"{name}.json", MAX_PLAN_BYTES))
    except FileNotFoundError:
        raise invalid("host_unknown", f"No host profile named {name!r}; pass --capabilities explicitly")
    except (OSError, ValueError, RecursionError) as error:
        raise invalid("host_invalid", f"Cannot read host profile {name!r}: {error}")
    problems = validate_host_profile(document)
    if problems:
        raise invalid("host_invalid", "; ".join(problems))
    return [cap for cap, entry in document["capabilities"].items() if entry["provided"] is True]


# --- feature gates and derived status -------------------------------------

ARTIFACT_RE = re.compile(r"^(PRD|BACKLOG|DESIGN|EPIC-[A-Za-z0-9._-]+)\.md$")
STORY_ROW_RE = re.compile(r"^\|\s*([A-Za-z]+-\d+)\s*\|")
ACTIVE_STATUSES = ("delivering", "blocked", "changes-requested", "awaiting-acceptance")


def slug_dir(repo, slug):
    if not (isinstance(slug, str) and TOKEN_RE.match(slug)):
        raise invalid("slug_invalid", "Feature slug must be a simple name")
    folder = Path(repo).resolve() / "spec" / slug
    if folder.is_symlink() or not folder.is_dir():
        raise ProtocolError(EXIT_USAGE, "slug_missing", f"No feature folder spec/{slug}")
    return folder


def artifact_state(path):
    if path.is_symlink():
        return {"state": "invalid", "path": path.name, "problem": f"{path.name} must not be a symbolic link"}
    if not path.is_file():
        return {"state": "missing", "path": path.name}
    try:
        text = read_limited(path, MAX_PLAN_BYTES)
        front, body = split_plan(text)
        meta = parse_frontmatter(front)
    except ProtocolError as error:
        return {"state": "invalid", "path": path.name, "problem": error.message}
    probe = {"status": meta.get("status", "draft"), "approved_by": meta.get("approved_by", "pending"),
             "approved_at": meta.get("approved_at", "pending")}
    state = "approved" if plan_is_approved(probe) else "draft"
    return {"state": state, "path": path.name, "fingerprint": plan_fingerprint(meta, body)}


def gate_report(folder, workflow):
    """Each gate's state, derived from the artifacts' own approval metadata."""
    gates = []
    for gate in workflow.get("gates", []):
        if gate.get("artifact") == "EPIC":
            files = sorted(folder.glob("EPIC-*.md"))
            states = [artifact_state(path) for path in files] or [{"state": "missing", "path": "EPIC-*.md"}]
        else:
            states = [artifact_state(folder / f"{gate['artifact']}.md")]
        if all(item["state"] == "approved" for item in states):
            overall = "approved"
        else:
            order = ("invalid", "missing", "draft")
            overall = next(s for s in order if any(item["state"] == s for item in states))
        gates.append({**{k: gate[k] for k in ("gate", "artifact", "entry_point") if k in gate},
                      "state": overall, "files": states})
    return gates


def first_open_gate(gates):
    return next((gate for gate in gates if gate["state"] != "approved"), None)


def parse_backlog_stories(folder):
    path = folder / "BACKLOG.md"
    if not path.is_file() or path.is_symlink():
        return {}
    in_stories, stories = False, {}
    for line in read_limited(path, MAX_PLAN_BYTES).replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            in_stories = line.strip().lower() == "## stories"
            continue
        match = STORY_ROW_RE.match(line) if in_stories else None
        if match:
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            raw = cells[4] if len(cells) > 4 else ""
            deps = [item.strip() for item in raw.replace(";", ",").split(",") if item.strip() and item.strip().lower() != "none"]
            stories[match.group(1)] = deps
    return stories


def package_statuses(folder):
    """Return {package id: (status, stories, pending_audit)} for a feature."""
    found = {}
    for plan_path in sorted(folder.glob("deliveries/*/PLAN.md")):
        package = plan_path.parent
        record = read_record(package / "DELIVERY-RUN.json")
        plan = parse_plan(read_limited(plan_path, MAX_PLAN_BYTES))
        if record is not None:
            problems = validate_structure(record)
            if problems:
                raise invalid("record_invalid", f"{package.name}: " + "; ".join(problems[:3]))
        status = record["delivery_status"] if record else "planned"
        audits = list(record.get("pending_audit", [])) if record else []
        found[package.name] = (status, plan["stories"], audits)
    return found


def feature_next(repo, slug, workflow):
    folder = slug_dir(repo, slug)
    gates = gate_report(folder, workflow)
    open_gate = first_open_gate(gates)
    summary = {"slug": slug, "gates": [{"gate": g["gate"], "artifact": g["artifact"], "state": g["state"]} for g in gates]}
    if open_gate:
        detail = next(f for f in open_gate["files"] if f["state"] != "approved")
        base = {**summary, "gate": open_gate["gate"], "artifact": open_gate["artifact"],
                "entry_point": open_gate.get("entry_point")}
        if open_gate["state"] == "missing":
            return {**base, "action": "complete-gate", "actor": "worker",
                    "reason": f"Author {open_gate['artifact']} as a draft; a human approves it"}
        if open_gate["state"] == "invalid":
            return {**base, "action": "fix-artifact", "actor": "worker", "reason": detail.get("problem")}
        return {**base, "action": "await-gate-approval", "actor": "human",
                "path": f"spec/{slug}/{detail['path']}", "artifact_fingerprint": detail.get("fingerprint"),
                "reason": "Show the human this exact artifact; a named human must approve it"}
    stories = parse_backlog_stories(folder)
    unknown = sorted({dep for deps in stories.values() for dep in deps if dep not in stories})
    if unknown:
        return {**summary, "action": "fix-artifact", "actor": "worker",
                "reason": "BACKLOG.md lists dependencies that are not stories in the backlog: " + ", ".join(unknown)}
    packages = package_statuses(folder)
    done, held = set(), {}
    for pid, (status, members, _) in packages.items():
        if status == "accepted":
            done.update(members)
        elif status != "rejected":
            for story in members:
                held[story] = pid
    open_packages = {pid: status for pid, (status, _, _) in packages.items() if status not in TERMINAL}
    audits = sorted({a for (_, _, audit_list) in packages.values() for a in audit_list})
    available = [s for s, deps in stories.items() if s not in done and s not in held and all(d in done for d in deps)]
    blocked = [s for s, deps in stories.items() if s not in done and s not in held and s not in available]
    summary.update({"stories_done": sorted(done & set(stories)), "stories_in_open_packages": held,
                    "open_packages": open_packages})
    if open_packages:
        return {**summary, "action": "continue-packages", "actor": "coordinator",
                "reason": "Run `next --package` for each open package"}
    if available:
        return {**summary, "action": "plan-package", "actor": "worker", "skill": "sdp-plan-delivery",
                "available_stories": available, "waiting_on_dependencies": blocked}
    if blocked:
        return {**summary, "action": "blocked-stories", "actor": "human",
                "reason": "Remaining stories depend on stories that are not accepted: " + ", ".join(blocked)}
    if not stories:
        return {**summary, "action": "fix-artifact", "actor": "worker",
                "reason": "BACKLOG.md has no story rows under '## Stories'"}
    if audits:
        return {**summary, "action": "close-audits", "actor": "human", "pending_audit": audits,
                "reason": "Every story is accepted but audit obligations remain open"}
    return {**summary, "action": "feature-complete", "actor": "none",
            "reason": "Every backlog story is accepted and no audit obligation remains"}


def check_plan_gates(folder, workflow, plan):
    """Refuse to approve a plan whose upstream gates are not satisfied."""
    if not workflow.get("gates"):
        return
    if plan["gates"] not in ("full", "lightweight"):
        raise invalid("gates_invalid", "gates must be full or lightweight")
    if plan["gates"] == "lightweight":
        basis = plan["basis"].strip()
        if is_placeholder(basis) or len(basis) < 10:
            raise invalid("lightweight_basis", "A lightweight plan must state the existing contract and design it relies on (basis, at least 10 characters, not a placeholder); the approving human judges whether it is real")
        return
    open_gate = first_open_gate(gate_report(folder, workflow))
    if open_gate:
        raise invalid("gate_open", f"Gate {open_gate['gate']} ({open_gate['artifact']}) is {open_gate['state']}; "
                                   "approve the upstream artifacts or approve a lightweight plan with a stated basis")
    known = parse_backlog_stories(folder)
    missing = sorted(set(plan["stories"]) - set(known))
    if missing:
        raise invalid("unknown_story", "The plan lists stories that are not in BACKLOG.md: " + ", ".join(missing))


def approve_artifact(repo, relative, by, expected_fingerprint):
    repo = Path(repo).resolve()
    path = (repo / relative)
    parts = Path(relative).parts
    if len(parts) != 3 or parts[0] != "spec" or not ARTIFACT_RE.match(parts[2]):
        raise invalid("artifact_invalid", "Path must be spec/<slug>/PRD.md, BACKLOG.md, DESIGN.md, or EPIC-<id>.md")
    folder = slug_dir(repo, parts[1])
    if path.is_symlink() or not path.is_file() or (repo / "spec") not in path.resolve().parents:
        raise ProtocolError(EXIT_USAGE, "path_escape", "Artifact must be a regular file inside spec/")
    if not by or not_a_human(by):
        raise invalid("human_required", "Approval needs a named human")
    with exclusive_lock(path):
        active = {pid: status for pid, (status, _, _) in package_statuses(folder).items() if status in ACTIVE_STATUSES}
        if active:
            raise invalid("delivery_in_progress", "Shared specs are read-only during delivery; open packages: " + ", ".join(sorted(active)))
        text = read_limited(path, MAX_PLAN_BYTES)
        front, body = split_plan(text)
        meta = parse_frontmatter(front)
        if expected_fingerprint and plan_fingerprint(meta, body) != expected_fingerprint:
            raise invalid("artifact_changed", "The artifact changed since the human reviewed it; show it again")
        edited = set_frontmatter(text, {"status": "approved", "approved_by": by, "approved_at": now()})
        write_atomic_text(path, edited)
    return {"approved": relative}


# --- plan check -----------------------------------------------------------

SEVERITIES = ("Critical", "High", "Medium", "Low")
BLOCKING_SEVERITIES = ("Critical", "High")
REQUIRED_PLAN_SECTIONS = (
    ("outcome", "Outcome and Demonstration"),
    ("delivery shape", "Delivery Shape"),
    ("change boundary", "Change Boundary"),
    ("work", "Work"),
    ("verification", "Verification"),
    ("autonomy", "Autonomy and Escalation"),
)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
TABLE_ROW_RE = re.compile(r"^\s*\|(.*)\|\s*$")
TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{3,}")
BULLET_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
LABEL_RE = re.compile(r"^\*{0,2}([^*:`]+?)\*{0,2}\s*:\s*(.*)$")
AC_REF_RE = re.compile(r"\bAC[\s#-]*(\d+)\b", re.IGNORECASE)
BACKTICK_RE = re.compile(r"`([^`]+)`")
ANGLE_PLACEHOLDER_RE = re.compile(r"^<[^>]*>$")
GLOB_CHARS = "*?["


def _finding(rule, severity, message, location):
    return {"rule": rule, "severity": severity, "message": message, "location": location}


def _norm_title(text):
    text = re.sub(r"[*_`]", "", text).strip().lower()
    text = re.sub(r"^\d+[.)]\s*", "", text)
    return re.sub(r"\s+", " ", text)


def _cell_placeholder(value):
    value = value.strip().strip("*_` ").strip()
    return is_placeholder(value) or bool(ANGLE_PLACEHOLDER_RE.match(value))


def _plan_sections(lines, first_line):
    """Headings of level 2 or deeper; each section spans until the next heading of the same or higher level."""
    headings, fenced = [], False
    for index, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        match = None if fenced else HEADING_RE.match(line)
        if match and len(match.group(1)) >= 2:
            headings.append((index, len(match.group(1)), match.group(2)))
    sections = []
    for position, (index, level, title) in enumerate(headings):
        end = len(lines)
        for later, later_level, _ in headings[position + 1:]:
            if later_level <= level:
                end = later
                break
        body = [(number + first_line, lines[number]) for number in range(index + 1, end)]
        sections.append({"key": _norm_title(title), "line": index + first_line, "lines": body})
    return sections


def _find_section(sections, key):
    for section in sections:
        if section["key"] == key or section["key"].startswith(key + " "):
            return section
    return None


def _labelled_block(lines, label_test):
    """The first bullet whose bold or plain label passes label_test, with its inline value and nested lines."""
    for position, (number, line) in enumerate(lines):
        bullet = BULLET_RE.match(line)
        if not bullet:
            continue
        label = LABEL_RE.match(bullet.group(2).strip())
        if not label or not label_test(_norm_title(label.group(1))):
            continue
        indent = len(bullet.group(1).expandtabs())
        nested = []
        for later_number, later in lines[position + 1:]:
            if not later.strip():
                continue
            later_bullet = BULLET_RE.match(later)
            if later_bullet and len(later_bullet.group(1).expandtabs()) <= indent:
                break
            if not later_bullet and len(later) - len(later.lstrip()) <= indent:
                break
            nested.append((later_number, later))
        return {"line": number, "value": label.group(2).strip(), "nested": nested}
    return None


def _top_items(lines):
    """Bullet or numbered items at the shallowest indentation of the given lines."""
    items = []
    for number, line in lines:
        bullet = BULLET_RE.match(line)
        if bullet:
            items.append((len(bullet.group(1).expandtabs()), number, bullet.group(2).strip()))
    if not items:
        return []
    shallowest = min(item[0] for item in items)
    return [(number, text) for indent, number, text in items if indent == shallowest]


def _path_tokens(text):
    spans = BACKTICK_RE.findall(text)
    tokens = spans if spans else re.split(r"[,;]", text)
    paths = []
    for token in tokens:
        token = token.strip().rstrip(".;,").strip()
        if not token or " " in token or _cell_placeholder(token):
            continue
        paths.append(token)
    return paths


def _norm_path(value):
    value = value.strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def _glob_base(value):
    cut = min([value.find(char) for char in GLOB_CHARS if char in value] or [len(value)])
    return value[:cut].rstrip("/")


def paths_overlap(allowed, pattern):
    """Pure string test: could a file in the allowed entry also match the pattern? Never touches the filesystem."""
    allowed, pattern = _norm_path(allowed), _norm_path(pattern)
    if not allowed or not pattern:
        return False
    allowed_base, pattern_base = _glob_base(allowed), _glob_base(pattern)
    if fnmatch.fnmatchcase(allowed, pattern) or fnmatch.fnmatchcase(allowed.rstrip("/"), pattern):
        return True
    if allowed_base and fnmatch.fnmatchcase(allowed_base, pattern):
        return True
    if not allowed_base:
        return True
    if pattern_base == pattern.rstrip("/") and (allowed == pattern_base or allowed.startswith(pattern_base + "/")):
        return True
    return pattern_base == allowed_base or pattern_base.startswith(allowed_base + "/")


def path_covered(path, allowed_entries):
    path = _norm_path(path)
    for allowed in allowed_entries:
        allowed = _norm_path(allowed)
        if not allowed:
            continue
        if fnmatch.fnmatchcase(path, allowed) or fnmatch.fnmatchcase(path, allowed.rstrip("/")):
            return True
        base = _glob_base(allowed)
        if not base or path == base or path.startswith(base + "/"):
            return True
    return False


def _policy_text(block):
    """The bullet's inline value and nested lines; a value still starting with '<' is an unfilled placeholder."""
    if not block or block["value"].startswith("<"):
        return ""
    return " ".join([block["value"]] + [line for _, line in block["nested"]])


def parse_tech_policy(tech_text):
    """Optional TECH.md bullets: `Protected paths:`, `Security trigger paths:`, `Doc sync: <glob> -> <path>`."""
    policy = {"protected": [], "security": [], "doc_sync": []}
    if not tech_text:
        return policy
    lines = list(enumerate(tech_text.replace("\r\n", "\n").split("\n"), 1))
    for name, label in (("protected", "protected paths"), ("security", "security trigger paths")):
        text = _policy_text(_labelled_block(lines, lambda title, label=label: title == label))
        policy[name] = _path_tokens(text) if text else []
    text = _policy_text(_labelled_block(lines, lambda title: title == "doc sync"))
    if text:
        spans = BACKTICK_RE.findall(text)
        for rule in spans if spans else re.split(r"[;,]", text):
            if "->" not in rule:
                continue
            source, required = (part.strip() for part in rule.split("->", 1))
            if source and required and not _cell_placeholder(source) and not _cell_placeholder(required):
                policy["doc_sync"].append((source, required))
    return policy


def _shape_values(meta, section):
    values = []
    for key in ("size", "risk", "uncertainty"):
        if isinstance(meta.get(key), str):
            values.append((key, meta[key], "PLAN.md frontmatter"))
    for number, line in section["lines"] if section else []:
        row = TABLE_ROW_RE.match(line)
        if row and not TABLE_RULE_RE.match(line):
            cells = row.group(1).split("|")
            if len(cells) >= 2:
                values.append((_norm_title(cells[0]), cells[1], f"PLAN.md:{number}"))
            continue
        bullet = BULLET_RE.match(line)
        label = LABEL_RE.match(bullet.group(2).strip()) if bullet else None
        if label:
            values.append((_norm_title(label.group(1)), label.group(2), f"PLAN.md:{number}"))
    return values


def _first_word(value):
    match = re.match(r"[A-Za-z]+", value.strip().strip("*_` "))
    return match.group(0) if match else ""


def _acceptance_items(sections):
    outcome = _find_section(sections, "outcome")
    if outcome:
        block = _labelled_block(outcome["lines"], lambda title: "acceptance criteria" in title or "acceptance behaviors" in title)
        if block:
            items = _top_items(block["nested"])
            if items:
                return items
            if not _cell_placeholder(block["value"]):
                return [(block["line"], block["value"])]
            return []
    section = _find_section(sections, "acceptance criteria")
    return _top_items(section["lines"]) if section else []


def _verification_rows(section):
    rows = []
    lines = section["lines"]
    for position, (number, line) in enumerate(lines):
        row = TABLE_ROW_RE.match(line)
        if not row or TABLE_RULE_RE.match(line):
            continue
        following = lines[position + 1][1] if position + 1 < len(lines) else ""
        if TABLE_RULE_RE.match(following):
            continue
        rows.append((number, [cell.strip() for cell in row.group(1).split("|")]))
    return rows


def _allowed_paths(sections):
    boundary = _find_section(sections, "change boundary")
    if boundary:
        block = _labelled_block(boundary["lines"], lambda title: title.startswith("allowed paths"))
        if block:
            text = " ".join([block["value"]] + [line for _, line in block["nested"]])
            return _path_tokens(text), f"PLAN.md:{block['line']}"
    section = _find_section(sections, "allowed paths")
    if section:
        return _path_tokens(" ".join(line for _, line in section["lines"])), f"PLAN.md:{section['line']}"
    return [], "PLAN.md"


def check_plan(plan_text, tech_text=None):
    """Deterministic, read-only plan review. Returns findings; never raises on malformed Markdown."""
    if len(plan_text.encode("utf-8")) > MAX_PLAN_BYTES:
        raise invalid("file_too_large", f"PLAN.md exceeds {MAX_PLAN_BYTES} bytes")
    findings = []
    text = plan_text.replace("\r\n", "\n")
    meta, body = {}, text
    try:
        front, body = split_plan(text)
        meta = parse_frontmatter(front)
    except ProtocolError as error:
        findings.append(_finding("plan_frontmatter", "High", error.message, "PLAN.md:1"))
    first_line = text[:len(text) - len(body)].count("\n") + 1
    sections = _plan_sections(body.split("\n"), first_line)

    for key, title in REQUIRED_PLAN_SECTIONS:
        if not _find_section(sections, key):
            findings.append(_finding("section_missing", "High", f"Required section '{title}' is missing", "PLAN.md"))

    risk = None
    for name, value, location in _shape_values(meta, _find_section(sections, "delivery shape")):
        word = _first_word(value)
        if name == "size" and word.upper() == "XL":
            findings.append(_finding("size_xl", "Critical", "Size XL must be split before approval", location))
        elif name == "uncertainty" and word.lower() == "open":
            findings.append(_finding("uncertainty_open", "Critical", "Open uncertainty returns to backlog or design", location))
        elif name == "risk" and word and risk is None:
            risk = word.lower()

    verification = _find_section(sections, "verification")
    if verification:
        real_rows = []
        for number, cells in _verification_rows(verification):
            if all(_cell_placeholder(cell) for cell in cells):
                continue
            real_rows.append((number, cells))
            evidence = cells[1] if len(cells) > 1 else ""
            if _cell_placeholder(evidence):
                findings.append(_finding(
                    "verification_evidence", "High",
                    f"Verification row '{cells[0].strip()}' has no command or observable check", f"PLAN.md:{number}"))
        criteria = _acceptance_items(sections)
        referenced = {int(ref) for _, cells in real_rows for ref in AC_REF_RE.findall(cells[0])}
        if not real_rows:
            findings.append(_finding(
                "verification_missing", "High", "The Verification table has no rows with real checks",
                f"PLAN.md:{verification['line']}"))
        elif referenced:
            for index, (number, criterion) in enumerate(criteria, 1):
                if index not in referenced:
                    findings.append(_finding(
                        "ac_unverified", "High", f"Acceptance criterion {index} has no verification row", f"PLAN.md:{number}"))
        elif len(criteria) > len(real_rows):
            findings.append(_finding(
                "ac_unverified", "High",
                f"{len(criteria)} acceptance criteria but only {len(real_rows)} verification row(s)",
                f"PLAN.md:{verification['line']}"))

    allowed, allowed_location = _allowed_paths(sections)
    policy = parse_tech_policy(tech_text)
    for path in allowed:
        for pattern in policy["protected"]:
            if paths_overlap(path, pattern):
                findings.append(_finding(
                    "protected_path", "High", f"Allowed path '{path}' matches protected path '{pattern}'", allowed_location))
        if risk == "low":
            for pattern in policy["security"]:
                if paths_overlap(path, pattern):
                    findings.append(_finding(
                        "security_risk", "High",
                        f"Risk is Low but allowed path '{path}' matches security trigger path '{pattern}'", allowed_location))
    for source, required in policy["doc_sync"]:
        if any(paths_overlap(path, source) for path in allowed) and not path_covered(required, allowed):
            findings.append(_finding(
                "doc_sync", "Medium", f"Paths matching '{source}' require '{required}' in the allowed paths", allowed_location))

    return sorted(findings, key=lambda item: SEVERITIES.index(item["severity"]))


def check_plan_command(repo, plan_path, tech_option):
    if tech_option:
        tech_path = Path(tech_option)
        tech_path = tech_path if tech_path.is_absolute() else repo / tech_path
        if not tech_path.is_file():
            raise ProtocolError(EXIT_USAGE, "tech_missing", f"No such TECH file: {tech_option}")
    else:
        tech_path = repo / ".github" / "TECH.md"
    tech_text = read_limited(tech_path, MAX_PLAN_BYTES) if tech_path.is_file() else None
    findings = check_plan(read_limited(plan_path, MAX_PLAN_BYTES), tech_text)
    return {"ok": not any(item["severity"] in BLOCKING_SEVERITIES for item in findings), "findings": findings}


def format_findings(findings):
    counts = {name: sum(1 for item in findings if item["severity"] == name) for name in SEVERITIES}
    blocking = counts["Critical"] + counts["High"]
    head = ("FAIL" if blocking else "OK") + " check-plan: " + ", ".join(f"{counts[name]} {name}" for name in SEVERITIES)
    rows = [f"  {item['severity']} [{item['rule']}] {item['location']}: {item['message']}" for item in findings]
    return "\n".join([head] + rows)


# --- command line ---------------------------------------------------------

def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--repo", default=".")
    root.add_argument("--package", default=None, help="package folder under spec/ (package commands)")
    root.add_argument("--json", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)
    feature = commands.add_parser("feature-next", help="print the next feature-level action (read-only)")
    feature.add_argument("--slug", required=True)
    feature.add_argument("--workflow", default="feature")
    artifact = commands.add_parser("approve-artifact", help="record a human's approval of a PRD, backlog, epic, or design")
    artifact.add_argument("--path", required=True, help="spec/<slug>/<ARTIFACT>.md")
    artifact.add_argument("--by", required=True)
    artifact.add_argument("--expect-fingerprint", help="refuse unless the artifact still has this fingerprint (from feature-next)")
    commands.add_parser("validate")
    commands.add_parser("inspect")
    following = commands.add_parser("next", help="print the next required action (read-only)")
    following.add_argument("--workflow", default="bug", help="used only before a run record exists")
    following.add_argument("--capabilities", default=None, help="comma-separated host capabilities; omit to skip the check")
    following.add_argument("--host", default=None, help="derive capabilities from a host profile's verified entries")
    approve = commands.add_parser("approve")
    approve.add_argument("--by", required=True)
    approve.add_argument("--workflow", default="bug")
    approve.add_argument("--expect-plan-fingerprint", help="refuse unless PLAN.md still has this fingerprint (from `next`)")
    approve.add_argument("--profile", choices=PROFILES, default="Balanced")
    approve.add_argument("--profile-floor", choices=PROFILES, default="Lean")
    approve.add_argument("--epic-security-policy", choices=EPIC_POLICIES, default="risk-based")
    approve.add_argument("--mandatory-stage", action="append", default=[], choices=STAGES)
    approve.add_argument("--expected-revision", type=int)
    move = commands.add_parser("transition")
    move.add_argument("--to", required=True, choices=STATUSES)
    move.add_argument("--expected-revision", type=int, required=True)
    move.add_argument("--capabilities", default="")
    move.add_argument("--host", default=None, help="derive capabilities from a host profile's verified entries")
    move.add_argument("--decided-by")
    move.add_argument("--reason")
    move.add_argument("--human-guided", action="store_true")
    result = commands.add_parser("result")
    result.add_argument("--stage", required=True, choices=STAGES)
    result.add_argument("--verdict", required=True, choices=VERDICTS)
    result.add_argument("--expected-revision", type=int, required=True)
    for name in ("finding", "check", "evidence", "trigger"):
        result.add_argument(f"--{name}", action="append", default=[])
    result.add_argument("--reason")
    result.add_argument("--parallel", action="store_true",
                        help="this result belongs to a run-stages set; defer repair until every required stage has reported")
    disposition = commands.add_parser("disposition")
    disposition.add_argument("--trigger", required=True)
    disposition.add_argument("--disposition", required=True, choices=DISPOSITIONS)
    disposition.add_argument("--by", required=True)
    disposition.add_argument("--reason")
    disposition.add_argument("--expected-revision", type=int, required=True)
    checker = commands.add_parser("check-plan", help="report plan defects before approval (read-only)")
    checker.add_argument("--tech", default=None, help="TECH.md with policy bullets (default: .github/TECH.md when present)")
    return root


def facts(repo, package_dir, record):
    prefix = package_dir.relative_to(repo).as_posix()
    base = record["candidate"]["base_revision"] if record and record["candidate"] else head_revision(repo)
    return compute_candidate(repo, base, prefix)


def run(arguments):
    if arguments.command == "feature-next":
        return feature_next(arguments.repo, arguments.slug, load_workflow(arguments.workflow))
    if arguments.command == "approve-artifact":
        return approve_artifact(arguments.repo, arguments.path, arguments.by, arguments.expect_fingerprint)
    if not arguments.package:
        raise ProtocolError(EXIT_USAGE, "usage", "--package is required for this command")
    repo, package_dir = resolve_package(arguments.repo, arguments.package)
    plan_path, record_path = package_dir / "PLAN.md", package_dir / "DELIVERY-RUN.json"
    if not plan_path.is_file():
        raise ProtocolError(EXIT_USAGE, "plan_missing", "PLAN.md is missing")
    if arguments.command == "check-plan":
        return check_plan_command(repo, plan_path, arguments.tech)
    plan = parse_plan(read_limited(plan_path, MAX_PLAN_BYTES))
    record = read_record(record_path)
    command = arguments.command

    if command in ("validate", "inspect"):
        if record is None:
            return {"status": "planned", "valid": True, "errors": []}
        fingerprint = None
        if record["delivery_status"] == "awaiting-acceptance":
            fingerprint = facts(repo, package_dir, record)["fingerprint"]
        errors = validate_record(record, plan, fingerprint)
        summary = {
            "status": record["delivery_status"], "valid": not errors, "errors": errors,
            "state_revision": record["state_revision"],
            "rejected_candidates": record["rejected_candidates"],
            "capability_source": record["capability_source"],
        }
        if command == "inspect" and record["candidate"]:
            fp = record["candidate"]["fingerprint"]
            summary["required_stages"] = sorted(required_stages(record, fp))
            summary["unsatisfied"] = unsatisfied_stages(record, fp)
        if errors:
            raise ProtocolError(EXIT_INVALID, "invalid_record", "; ".join(errors))
        return summary

    if command == "next":
        workflow = load_workflow(record["workflow"] if record else arguments.workflow)
        capabilities = None
        source = "unchecked"
        if arguments.capabilities is not None and arguments.host is not None:
            raise ProtocolError(EXIT_USAGE, "usage", "Use either --capabilities or --host, not both")
        if arguments.capabilities is not None:
            capabilities = [item for item in arguments.capabilities.split(",") if item]
            source = "explicit"
        elif arguments.host is not None:
            capabilities = load_host_capabilities(arguments.host)
            source = f"host:{arguments.host}"
        problems = validate_structure(record) if record else []
        if problems:
            raise invalid("record_invalid", "; ".join(problems))
        fingerprint = facts(repo, package_dir, record)["fingerprint"] if record and record["candidate"] else None
        return {**next_action(workflow, record, plan, fingerprint, capabilities), "capability_source": source}

    if command == "approve":
        selected = load_workflow(arguments.workflow)
        if not arguments.by or not_a_human(arguments.by):
            raise invalid("human_required", "Approval needs a named human")
        policy = {
            "profile_floor": arguments.profile_floor,
            "epic_security_policy": arguments.epic_security_policy,
            "mandatory_stages": sorted(set(arguments.mandatory_stage)),
        }

        def make_record():
            return new_record(package_dir.name, arguments.workflow, arguments.profile, policy)

        approve_plan(
            record_path, plan_path, arguments.expected_revision if record else None,
            make_record, arguments.by, arguments.expect_plan_fingerprint,
            lambda parsed: check_plan_gates(package_dir.parent.parent, selected, parsed),
        )
        return {"status": "planned", "approved": True}

    if record is None:
        raise invalid("plan_unapproved", "No run record; approve the plan first")

    def locked_facts(stored):
        return facts(repo, package_dir, stored)

    if command == "transition":
        if arguments.host is not None and arguments.capabilities:
            raise ProtocolError(EXIT_USAGE, "usage", "Use either --capabilities or --host, not both")
        if arguments.host is not None:
            asserted, source = load_host_capabilities(arguments.host), f"host:{arguments.host}"
        else:
            asserted, source = [item for item in arguments.capabilities.split(",") if item], "explicit"

        def move(stored, current_plan):
            candidate = locked_facts(stored)
            context = {
                "plan": current_plan,
                "required_capabilities": load_workflow(stored["workflow"])["capabilities_required"],
                "fingerprint": candidate["fingerprint"],
                "candidate": candidate,
                "head": head_revision(repo),
                "capabilities": asserted,
                "capability_source": source,
                "decided_by": arguments.decided_by,
                "reason": arguments.reason,
                "human_guided": arguments.human_guided,
                "prerequisites": prerequisite_statuses(repo, current_plan),
                "open_story_owners": open_story_owners(repo, package_dir),
            }
            return transition(stored, arguments.to, context)

        updated = update_record(record_path, move, arguments.expected_revision, plan_path)
        return {"status": updated["delivery_status"], "state_revision": updated["state_revision"]}

    if command == "result":
        item = {
            "stage": arguments.stage, "verdict": arguments.verdict,
            "findings": arguments.finding, "checks": arguments.check,
            "evidence": arguments.evidence, "detected_triggers": arguments.trigger,
        }
        if arguments.reason:
            item["reason"] = arguments.reason
        updated = update_record(
            record_path,
            lambda stored, _plan: record_result(stored, item, locked_facts(stored)["fingerprint"], arguments.parallel),
            arguments.expected_revision, plan_path,
        )
        return {"status": updated["delivery_status"], "rejected_candidates": updated["rejected_candidates"],
                "state_revision": updated["state_revision"]}

    if command == "disposition":
        def dispose(stored, _plan):
            item = {
                "trigger": arguments.trigger,
                "candidate_fingerprint": locked_facts(stored)["fingerprint"],
                "disposition": arguments.disposition, "by": arguments.by, "reason": arguments.reason,
            }
            return add_disposition(stored, item)

        updated = update_record(record_path, dispose, arguments.expected_revision, plan_path)
        return {"status": updated["delivery_status"], "state_revision": updated["state_revision"]}
    raise ProtocolError(EXIT_USAGE, "usage", f"Unknown command {command}")


def write_atomic_text(path, text):
    if Path(path).is_symlink():
        raise ProtocolError(EXIT_USAGE, "path_escape", f"{Path(path).name} must not be a symbolic link")
    handle, temporary = tempfile.mkstemp(dir=Path(path).parent, prefix=".plan-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_retry(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def main(argv=None):
    arguments = parser().parse_args(argv)
    try:
        outcome = run(arguments)
        payload = {"ok": True, **outcome}
        code = EXIT_OK if payload["ok"] else EXIT_FINDINGS
    except ProtocolError as error:
        payload = {"ok": False, "error": error.error, "message": error.message}
        code = error.code
    if arguments.json:
        print(json.dumps(payload))
    elif arguments.command == "check-plan" and "findings" in payload:
        print(format_findings(payload["findings"]))
    elif payload["ok"]:
        print("OK " + json.dumps({k: v for k, v in payload.items() if k != "ok"}))
    else:
        print(f"FAIL [{payload['error']}] {payload['message']}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
