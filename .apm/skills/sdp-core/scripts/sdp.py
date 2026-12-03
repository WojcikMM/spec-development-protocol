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
import posixpath
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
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
OPTIONAL_RECORD_FIELDS = ("delegation", "set_id")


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


def current_time():
    """The one clock every approval-policy decision reads, so a test can inject it."""
    return datetime.datetime.now(datetime.timezone.utc)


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


def parse_frontmatter(front, list_item=TOKEN_RE, unquote_items=False):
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
            if unquote_items:
                items = [item[1:-1] if len(item) >= 2 and item[0] == item[-1] and item[0] in "\"'" else item for item in items]
            if not all(list_item.match(item) for item in items):
                raise invalid("plan_frontmatter", f"Unsupported list item for {key}")
            values[key] = items
        elif raw[:1] in "{|>&*!":
            raise invalid("plan_frontmatter", f"Unsupported value for {key}")
        else:
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
                raw = raw[1:-1]
            values[key] = raw
    return values


APPROVAL_KEYS = ("status", "approved_by", "approved_at", "granted_by", "policy_fingerprint")


def plan_fingerprint(meta, body, excluded=APPROVAL_KEYS):
    """Digest of the body and every frontmatter field except the approval fields themselves."""
    extra = "\n".join(f"{key}={json.dumps(value)}" for key, value in sorted(meta.items()) if key not in excluded)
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
        "lane": meta.get("lane", "full"),
        "design": meta.get("design", "required"),
        "design_reason": meta.get("design_reason", ""),
        "changes": meta.get("changes", []),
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


PLACEHOLDER_WORDS = frozenset(("pending", "tbd", "todo", "none", "na", "null", "unknown"))
WORD_RE = re.compile(r"[^\W_]+")


def weak_statement(value):
    """A stated basis or reason a human can judge.

    Invisible format characters are dropped first. The text must not be a placeholder, must have at least
    10 characters, and must hold at least two distinct alphanumeric words that are not placeholder words.
    """
    if not isinstance(value, str):
        return True
    text = "".join(char for char in value if unicodedata.category(char) != "Cf").strip()
    if is_placeholder(text) or ANGLE_PLACEHOLDER_RE.match(text) or len(text) < 10:
        return True
    words = {word for word in WORD_RE.findall(text.casefold().replace("n/a", "na")) if word not in PLACEHOLDER_WORDS}
    return len(words) < 2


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


LEGACY_SCHEMAS = (2, 3)
ACCEPTANCE_KEYS = frozenset({"decision", "decided_by", "decided_at", "feedback"})
APPROVAL_SNAPSHOT_KEYS = frozenset({"approved_by", "approved_at"})
DELEGATED_KEYS = frozenset({"granted_by", "policy_fingerprint"})
COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")
REVIEW_KINDS = ("plan", "accept")
REVIEW_DECISIONS = ("acknowledged", "rejected")


def _decision_shape_errors(identity, part):
    """A `policy:` identity needs the delegated fields, and the delegated fields need a `policy:` identity."""
    carries = bool(DELEGATED_KEYS & set(part))
    if not (carries or is_policy_identity(identity)):
        return []
    if (
        carries
        and delegated_id(identity) is not None
        and DELEGATED_KEYS <= set(part)
        and _is_str(part["granted_by"])
        and not not_a_human(part["granted_by"])
        and FINGERPRINT_RE.match(str(part["policy_fingerprint"]))
    ):
        return []
    return ["delegated decision fields are invalid"]


def _approval_snapshot_ok(approval):
    return (
        isinstance(approval, dict)
        and set(approval) in (APPROVAL_SNAPSHOT_KEYS, APPROVAL_SNAPSHOT_KEYS | DELEGATED_KEYS)
        and all(_is_str(value) for value in approval.values())
        and not _decision_shape_errors(approval["approved_by"], approval)
    )


def _delegation_block_errors(block):
    if not isinstance(block, dict) or set(block) != {"commit", "reviews"}:
        return ["delegation must contain commit and reviews"]
    errors = []
    if block["commit"] is not None and not (isinstance(block["commit"], str) and COMMIT_RE.match(block["commit"])):
        errors.append("delegation.commit must be null or a commit id")
    if not isinstance(block["reviews"], list):
        return errors + ["delegation.reviews must be a list"]
    seen = []
    for index, item in enumerate(block["reviews"]):
        label = f"delegation.reviews[{index}]"
        if not (isinstance(item, dict) and set(item) == {"kind", "decision", "by", "at", "reason"}):
            errors.append(f"{label} must contain kind, decision, by, at, reason")
            continue
        if item["kind"] not in REVIEW_KINDS or item["kind"] in seen:
            errors.append(f"{label} needs one review per kind (plan or accept)")
        seen.append(item["kind"])
        if item["decision"] not in REVIEW_DECISIONS or (item["decision"] == "rejected" and item["kind"] != "accept"):
            errors.append(f"{label} has an invalid decision")
        if not (_is_str(item["by"]) and not not_a_human(item["by"])):
            errors.append(f"{label} needs a named human")
        if not _is_str(item["at"]):
            errors.append(f"{label} needs a timestamp")
        if item["reason"] is not None and not isinstance(item["reason"], str):
            errors.append(f"{label} reason must be a string or null")
        if item["decision"] == "rejected" and weak_statement(item["reason"]):
            errors.append(f"{label} a rejection needs a stated reason")
    return errors


def is_legacy_record(record):
    version = record.get("schema_version") if isinstance(record, dict) else None
    return isinstance(version, int) and not isinstance(version, bool) and version in LEGACY_SCHEMAS


def legacy_errors(record):
    """Read-only sanity check of a schema 2 or 3 record; the validator never writes one."""
    errors = []
    status = record.get("delivery_status")
    if status not in STATUSES:
        errors.append("delivery_status is not a supported status")
    if status in TERMINAL:
        acceptance = record.get("acceptance")
        acceptance = acceptance if isinstance(acceptance, dict) else {}
        decided_by = acceptance.get("decided_by")
        if acceptance.get("decision") != status or not isinstance(decided_by, str) or not_a_human(decided_by):
            errors.append(f"{status} without a recorded human decision")
    if not _is_str_list(record.get("pending_audit", [])):
        errors.append("pending_audit must be a list of strings")
    return errors


def legacy_summary(record, errors):
    results = record.get("stage_results")
    verdicts = {
        item["stage"]: item.get("verdict", item.get("result"))
        for item in (results if isinstance(results, list) else [])
        if isinstance(item, dict) and isinstance(item.get("stage"), str)
    }
    status = record.get("delivery_status")
    summary = {
        "status": status, "valid": not errors, "errors": errors, "legacy": True, "read_only": True,
        "schema_version": record["schema_version"], "profile": record.get("profile"),
        "stage_verdicts": verdicts, "pending_audit": record.get("pending_audit", []),
    }
    if status not in TERMINAL:
        summary["next"] = "Open schema 3 package: preview a conversion with sdp-migrate, or finish it with the release that wrote it"
    return summary


def validate_structure(record):
    errors = []
    if not isinstance(record, dict):
        return ["Record must be a JSON object"]
    if is_legacy_record(record):
        return [f"Legacy schema {record['schema_version']} record is read-only history; migrate an open package with sdp-migrate"]
    for field in RECORD_FIELDS:
        if field not in record:
            errors.append(f"Missing field: {field}")
    for field in record:
        if field not in RECORD_FIELDS and field not in OPTIONAL_RECORD_FIELDS:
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
    if "set_id" in record and (not _is_str(record["set_id"]) or not TOKEN_RE.match(record["set_id"])):
        errors.append("set_id must be a simple name")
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
        elif not FINGERPRINT_RE.match(str(plan["fingerprint"])) or not _approval_snapshot_ok(plan["approval"]):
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
        and set(acceptance) in (ACCEPTANCE_KEYS, ACCEPTANCE_KEYS | DELEGATED_KEYS)
        and acceptance["decision"] in ("pending", "accepted", "rejected")
        and not _decision_shape_errors(acceptance["decided_by"], acceptance)
    ):
        errors.append("acceptance is invalid")
    if "delegation" in record:
        errors.extend(_delegation_block_errors(record["delegation"]))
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
POLICY_PREFIX = "policy:"
POLICY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")


def _fold_identity(name):
    text = unicodedata.normalize("NFKC", name)
    return "".join(char for char in text if unicodedata.category(char) != "Cf").strip().casefold()


def is_policy_identity(name):
    """Any spelling of `policy:<id>`; such an identity is written only by the delegation paths, never supplied by a caller."""
    return isinstance(name, str) and re.match(r"^policy\s*:", _fold_identity(name)) is not None


def policy_identity(policy_id):
    return POLICY_PREFIX + policy_id


def delegated_id(name):
    """The policy id of a canonical `policy:<id>` identity, else None."""
    if isinstance(name, str) and name.startswith(POLICY_PREFIX) and POLICY_ID_RE.match(name[len(POLICY_PREFIX):]):
        return name[len(POLICY_PREFIX):]
    return None


def is_agent_identity(name):
    """Heuristic only: identities are asserted strings, not authenticated."""
    lowered = re.sub(r"[^a-z0-9.]+", " ", name.strip().lower())
    return (
        lowered.startswith(AGENT_PREFIXES)
        or lowered in STAGES
        or any(word in lowered.split() for word in AGENT_WORDS)
        or is_policy_identity(name)
    )


def not_a_human(name):
    """True for placeholders, control characters, policy identities and obvious agent identities; the one check for human-only decisions."""
    return (
        is_placeholder(name)
        or any(unicodedata.category(char) == "Cc" for char in name)
        or is_agent_identity(name)
    )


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


TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{3}|\.\d{6})?(Z|[+-]\d{2}:\d{2})$")


def parse_timestamp(value):
    """A strict ISO 8601 instant with a seconds field and an explicit offset; anything else is None, never a guess."""
    if not isinstance(value, str) or not TIMESTAMP_RE.match(value):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def iso_instant(moment):
    return moment.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat()


FINDING_SEVERITY_RE = re.compile(r"^[\s\[(*_`#>-]*(critical|high|medium|low)\b", re.IGNORECASE)
SEVERITY_LIMITS = {"None": (), "Low": ("Low",), "Medium": ("Medium", "Low")}


def finding_severity(text):
    match = FINDING_SEVERITY_RE.match(text) if isinstance(text, str) else None
    return match.group(1).capitalize() if match else None


def acceptance_record_reasons(record, settings):
    """Reasons a recorded candidate is outside what the policy may accept, judged from the record alone."""
    reasons = []
    candidate = record["candidate"]
    if candidate is None:
        return ["there is no candidate"]
    fingerprint = candidate["fingerprint"]
    floor = record["policy"]["profile_floor"]
    if "Compliance" in (record["profile"], floor):
        reasons.append("the Compliance profile never delegates")
    elif record["profile"] not in settings["profiles"]:
        reasons.append(f"profile {record['profile']} is not in auto_profiles")
    if "security" in required_stages(record, fingerprint) or any(t.startswith("security:") for t in all_triggers(record)):
        reasons.append("the change is security-triggered or needs the security stage")
    reasons.extend(unsatisfied_stages(record, fingerprint))
    allowed = SEVERITY_LIMITS[settings["max_severity"]]
    for stage in STAGES:
        result = latest_result(record, stage, fingerprint)
        for finding in (result or {}).get("findings", []):
            severity = finding_severity(finding)
            if severity is None:
                reasons.append(f"{stage} finding has no stated severity: {finding[:60]!r}")
            elif severity not in allowed:
                reasons.append(f"{stage} reported a {severity} finding, above auto_accept_max_severity {settings['max_severity']}")
    if record["rejected_candidates"] > settings["max_repairs"]:
        reasons.append(f"{record['rejected_candidates']} rejected candidate(s) exceed auto_accept_max_repairs {settings['max_repairs']}")
    if record["human_corrections"]:
        reasons.append("a human already corrected this package")
    return reasons


def decision_errors(label, identity, decided_at, granted_by, fingerprint, policy_source):
    """A delegated decision stands only on a human-approved policy with this fingerprint that was unexpired when decided."""
    if policy_source is None:
        return [f"{label}: a delegated decision cannot be verified without the approval policy"]
    view = policy_source()
    if view["state"] != "approved":
        return [f"{label}: the approval policy is {view['state']} ({view['reason']})"]
    errors = []
    if identity != policy_identity(view["policy_id"]):
        errors.append(f"{label}: names {identity}, not the approved policy {view['policy_id']}")
    if view["fingerprint"] != fingerprint:
        errors.append(f"{label}: the policy fingerprint does not match the approved policy (it was edited or replaced)")
    if view["granted_by"] != granted_by:
        errors.append(f"{label}: granted_by does not match the human who approved the policy")
    moment = parse_timestamp(decided_at)
    if moment is None or not view["approved_at"] <= moment < view["expires_at"]:
        errors.append(f"{label}: decided outside the policy's validity window")
    return errors


def _reviewed_kinds(record):
    return {item["kind"] for item in (record.get("delegation") or {}).get("reviews", [])}


def _plan_delegation_errors(record, policy_source):
    approval = record["plan"]["approval"] if record["plan"] else None
    if not approval or "policy_fingerprint" not in approval or "plan" in _reviewed_kinds(record):
        return []
    return decision_errors("plan approval", approval["approved_by"], approval["approved_at"],
                           approval["granted_by"], approval["policy_fingerprint"], policy_source)


def delegation_errors(record, policy_source):
    """Every delegated decision in a record, checked against the current policy file; a human review settles it."""
    errors = _plan_delegation_errors(record, policy_source)
    acceptance = record["acceptance"]
    if "policy_fingerprint" in acceptance and "accept" not in _reviewed_kinds(record):
        errors += decision_errors("acceptance", acceptance["decided_by"], acceptance["decided_at"],
                                  acceptance["granted_by"], acceptance["policy_fingerprint"], policy_source)
        view = policy_source() if policy_source is not None else None
        if view is not None and view["state"] == "approved":
            errors += [f"acceptance: {reason}" for reason in acceptance_record_reasons(record, view["settings"])]
    return errors


# --- semantic validation --------------------------------------------------

def validate_record(record, plan=None, current_fingerprint=None, policy_source=None):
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
            errors.extend(plan_binding_errors(record, plan, policy_source))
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
    delegated = "policy_fingerprint" in acceptance
    if status == "accepted" and not (
        acceptance["decision"] == "accepted"
        and _is_str(acceptance["decided_by"])
        and (delegated or not not_a_human(acceptance["decided_by"]))
    ):
        errors.append("accepted requires a recorded human decision")
    if delegated and acceptance["decision"] != "accepted":
        errors.append("a policy can record an acceptance, never a rejection")
    if status == "rejected" and acceptance["decision"] != "rejected":
        errors.append("rejected requires a recorded decision")
    if status not in TERMINAL and acceptance["decision"] != "pending":
        errors.append("acceptance decision recorded before a terminal status")
    errors.extend(delegation_errors(record, policy_source))
    return list(dict.fromkeys(errors))


def plan_binding_errors(record, plan, policy_source=None):
    binding = record["plan"]
    approval = binding["approval"]
    errors = []
    if plan["fingerprint"] != binding["fingerprint"]:
        errors.append("PLAN.md changed after approval; approval is stale")
    if "policy_fingerprint" in approval:
        if not (isinstance(plan["status"], str) and plan["status"].strip() == "approved"):
            errors.append("PLAN.md is not approved")
        elif plan["approved_by"] != approval["approved_by"] or plan["approved_at"] != approval["approved_at"]:
            errors.append("PLAN.md approval metadata differs from the recorded approval")
        errors.extend(_plan_delegation_errors(record, policy_source))
    elif not plan_is_approved(plan):
        errors.append("PLAN.md is not approved")
    elif plan["approved_by"] != approval["approved_by"] or plan["approved_at"] != approval["approved_at"]:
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


def bind_plan(record, plan, delegation=None):
    if record["delivery_status"] != "planned":
        raise invalid("invalid_transition", "A plan can only be approved while the package is planned")
    updated = json.loads(json.dumps(record))
    approval = {"approved_by": plan["approved_by"], "approved_at": plan["approved_at"]}
    if delegation:
        approval.update({"granted_by": delegation["granted_by"], "policy_fingerprint": delegation["policy_fingerprint"]})
    updated["plan"] = {"fingerprint": plan["fingerprint"], "approval": approval}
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
    policy_source = context.get("policy_source")

    def need_human():
        if not human or not_a_human(human):
            raise invalid("human_required", "This decision needs a named human, not an agent identity or a policy")

    if to == "delivering":
        if updated["plan"] is None:
            raise invalid("plan_unapproved", "Approve the plan before delivery")
        errors = plan_binding_errors(updated, plan, policy_source)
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
        errors = plan_binding_errors(updated, plan, policy_source)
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
        errors = validate_record({**updated, "delivery_status": "awaiting-acceptance"}, plan, context["fingerprint"], policy_source)
        if errors:
            raise invalid("assurance_incomplete", "; ".join(errors))
        updated["acceptance"] = {"decision": "accepted", "decided_by": human, "decided_at": now(), "feedback": reason}
    elif to == "rejected":
        need_human()
        updated["acceptance"] = {"decision": "rejected", "decided_by": human, "decided_at": now(), "feedback": reason}
    updated["delivery_status"] = to
    return updated


def unreported_stages(record, fingerprint):
    """Required assurance stages whose latest result for the candidate is not a pass, fail or not_applicable.

    A blocked result does not count as reported: the stage must rerun once the block is cleared.
    """
    reported = ("pass", "fail", "not_applicable")
    return [
        stage for stage in STAGE_ORDER[1:]
        if stage in required_stages(record, fingerprint)
        and (latest_result(record, stage, fingerprint) or {}).get("verdict") not in reported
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
    previously_held = exclusive_lock_held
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
        exclusive_lock_held = previously_held
        os.close(descriptor)


MAX_RECORD_BYTES = 5 * 1024 * 1024
MAX_PLAN_BYTES = 2 * 1024 * 1024

# Deliberate 'about' thresholds; exceeding them warns without blocking.
HISTORY_ENTRY_LINES = 15
CHECK_ITEM_CHARS = 160


def record_size_warnings(record, package_dir):
    """Non-blocking brevity warnings for HISTORY entries and checks items.

    Read-only: never rewrites records. Compliance keeps full evidence and is
    exempt. Unreadable history stays warning-free rather than erroring.
    """
    if not isinstance(record, dict):
        return []
    policy = record.get("policy")
    if "Compliance" in (record.get("profile"), policy.get("profile_floor") if isinstance(policy, dict) else None):
        return []
    package_dir = Path(package_dir)
    warnings = []
    history_path = package_dir / "HISTORY.md"
    if history_path.is_file():
        try:
            history_text = read_limited(history_path, MAX_PLAN_BYTES)
        except (OSError, ProtocolError, ValueError):
            history_text = None
        if history_text is not None:
            lines = history_text.splitlines()
            entries, entry = [], []
            for line in lines:
                if line.startswith("# "):
                    if entry:
                        entries.append(entry)
                    entry = [line]
                elif entry:
                    entry.append(line)
            if entry:
                entries.append(entry)
            for block in entries:
                body = [line for line in block[1:] if line.strip()]
                if len(body) > HISTORY_ENTRY_LINES:
                    warnings.append(
                        f"HISTORY.md entry '{block[0][2:].strip()}' has {len(body)} non-blank lines; keep entries at most about {HISTORY_ENTRY_LINES} lines"
                    )
    results = record.get("stage_results")
    for index, result in enumerate(results if isinstance(results, list) else []):
        if not isinstance(result, dict):
            continue
        checks = result.get("checks")
        for item in checks if isinstance(checks, list) else []:
            if isinstance(item, str) and len(item) > CHECK_ITEM_CHARS:
                warnings.append(
                    f"stage_results[{index}] ({result.get('stage')}): a checks item is {len(item)} characters; keep checks at most about {CHECK_ITEM_CHARS} characters"
                )
    return warnings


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


def update_record(record_path, mutate, expected_revision, plan_path=None, policy_source=None):
    """Under one lock: read record and plan, mutate, validate, replace atomically."""
    record_path = Path(record_path)
    with exclusive_lock(record_path):
        stored = stored_record(record_path, expected_revision)
        plan = parse_plan(read_limited(plan_path, MAX_PLAN_BYTES)) if plan_path else None
        updated = mutate(stored, plan)
        if updated is stored:
            return stored
        updated["state_revision"] = (stored["state_revision"] + 1) if stored else 1
        errors = validate_record(updated, plan, None, policy_source)
        if errors:
            raise invalid("record_invalid", "; ".join(errors))
        write_atomic(record_path, updated)
        return updated


def approve_plan(record_path, plan_path, expected_revision, make_record, by, expected_fingerprint=None, gate_check=None,
                 delegation=None, policy_source=None, extra=None):
    """Record approval in PLAN.md and the run record as one locked operation.

    With `delegation` the approver is the validator acting for a human-approved policy, and only a package with no
    run record yet can be approved this way.
    """
    with exclusive_lock(record_path):
        stored = stored_record(record_path, expected_revision)
        if delegation and stored is not None:
            raise invalid("delegation_refused", "A policy approves a plan only once, before a run record exists; a human approves a replan")
        if stored is not None and stored["delivery_status"] != "planned":
            raise invalid("invalid_transition", "A plan can only be approved while the package is planned")
        current = read_limited(plan_path, MAX_PLAN_BYTES)
        if expected_fingerprint and parse_plan(current)["fingerprint"] != expected_fingerprint:
            raise invalid("plan_changed", "PLAN.md changed since the human reviewed it; show the current plan and ask again")
        if gate_check is not None:
            gate_check(parse_plan(current), current)
        fields = {"status": "approved", "approved_by": by, "approved_at": now()}
        if delegation:
            fields["approved_at"] = delegation["decided_at"]
            fields.update({"granted_by": delegation["granted_by"], "policy_fingerprint": delegation["policy_fingerprint"]})
        edited = set_frontmatter(current, fields)
        updated = bind_plan(stored or make_record(), parse_plan(edited), delegation)
        if extra:
            updated = {**updated, **extra}
        updated["state_revision"] = (stored["state_revision"] + 1) if stored else 1
        errors = validate_record(updated, None, None, policy_source)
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


def next_action(workflow, record, plan, fingerprint, capabilities=None, delegation=None):
    """Derive the single next step from stored facts; read-only and deterministic.

    `delegation` (a Delegation) lets an approved approval policy take the plan or acceptance decision; without it
    every such decision goes to a human.
    """
    policy_source = delegation.view if delegation is not None else None
    if record is None:
        if plan_is_approved(plan):
            return {"action": "approve-plan", "actor": "coordinator", "approved_by": plan["approved_by"],
                    "plan_fingerprint": plan["fingerprint"],
                    "reason": "PLAN.md is marked approved but no run record exists; record it with the approved_by name and --expect-plan-fingerprint"}
        waiting = {"action": "await-plan-approval", "actor": "human", "plan_fingerprint": plan["fingerprint"],
                   "reason": "Show the human this exact plan; a named human must approve it before any product change"}
        if delegation is not None:
            reasons = delegation.plan_reasons(plan)
            if not reasons:
                return delegation.policy_action("policy-approve-plan", {
                    "plan_fingerprint": plan["fingerprint"],
                    "record_with": f"delegate --decision plan --expect-plan-fingerprint {plan['fingerprint']}",
                })
            waiting["policy_reason"] = "; ".join(reasons)
        return waiting
    status = record["delivery_status"]
    revision = record["state_revision"]
    base = {"state_revision": revision, "status": status}
    if status in TERMINAL:
        done = {**base, "action": "done", "actor": "none", "reason": f"The package is {status}"}
        problems = delegation_errors(record, policy_source)
        if problems:
            done["delegation_errors"] = problems
        return done
    if status == "awaiting-acceptance":
        stale = record["candidate"] and fingerprint != record["candidate"]["fingerprint"]
        waiting = {**base, "action": "await-human-decision", "actor": "human",
                   "options": ["accepted", "changes-requested", "rejected"],
                   "warning": "The working tree changed after assurance; accepting is refused until changes are requested and assurance reruns" if stale else None}
        if delegation is not None:
            reasons = delegation.accept_reasons(record, plan, fingerprint)
            if not reasons:
                return delegation.policy_action("policy-accept", {
                    **base, "record_with": f"delegate --decision accept --expected-revision {revision}"})
            waiting["policy_reason"] = "; ".join(reasons)
        return waiting
    if record["plan"] is None:
        return {**base, "action": "await-plan-approval", "actor": "human", "plan_fingerprint": plan["fingerprint"],
                "reason": "The approval was voided; replan, then a named human must approve again"}
    binding = plan_binding_errors(record, plan, policy_source)
    if binding:
        if status == "planned" and "policy_fingerprint" in record["plan"]["approval"]:
            return {**base, "action": "await-plan-approval", "actor": "human", "plan_fingerprint": plan["fingerprint"],
                    "reason": "The policy approval of this plan no longer holds (" + "; ".join(binding)
                              + "); a named human must approve the plan"}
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
            problems = legacy_errors(record) if is_legacy_record(record) else validate_structure(record)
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


FAST_LANE_BLOCKING_RULES = (
    "fast_lane_shape", "fast_lane_basis", "size_xl", "uncertainty_open",
    "security_risk", "protected_path", "path_escape", "path_unparsed", "lane_invalid",
)


def read_tech_text(repo, option=None):
    """TECH.md text for policy checks: the --tech file when given, else .github/TECH.md when present."""
    if option:
        path = Path(option)
        path = path if path.is_absolute() else Path(repo) / path
        if not path.is_file():
            raise ProtocolError(EXIT_USAGE, "tech_missing", f"No such TECH file: {option}")
    else:
        path = Path(repo) / ".github" / "TECH.md"
    return read_limited(path, MAX_PLAN_BYTES) if path.is_file() else None


def check_plan_gates(folder, workflow, plan, plan_text=None, tech_text=None):
    """Refuse to approve a plan whose upstream gates are not satisfied."""
    if not workflow.get("gates"):
        return
    if plan["gates"] not in ("full", "lightweight"):
        raise invalid("gates_invalid", "gates must be full or lightweight")
    if plan["lane"] not in ("full", "fast"):
        raise invalid("lane_invalid", "lane must be fast or omitted")
    if plan["design"] not in ("required", "not-required"):
        raise invalid("design_invalid", "design must be required, not-required, or omitted")
    design_waived = plan["design"] == "not-required"
    if design_waived and weak_statement(plan["design_reason"]):
        raise invalid("design_reason", "design: not-required needs a design_reason (at least two real words, not a placeholder) saying why no contract, boundary, or data model changes")
    if plan["gates"] == "lightweight" or plan["lane"] == "fast":
        if weak_statement(plan["basis"]):
            raise invalid("lightweight_basis", "A lightweight or fast-lane plan must state the existing contract and design it relies on (basis, at least two real words, not a placeholder); the approving human judges whether it is real")
        if plan["lane"] == "fast":
            check_fast_lane_eligibility(plan_text, tech_text)
            known = parse_backlog_stories(folder)
            missing = sorted(set(plan["stories"]) - set(known)) if known else []
            if missing:
                raise invalid("unknown_story", "The plan lists stories that are not in BACKLOG.md: " + ", ".join(missing))
        return
    open_gates = [gate for gate in gate_report(folder, workflow) if not (design_waived and gate["artifact"] == "DESIGN")]
    open_gate = first_open_gate(open_gates)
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
    if parts == tuple(POLICY_RELATIVE.split("/")):
        return approve_policy(repo, by, expected_fingerprint)
    if len(parts) != 3 or parts[0] != "spec" or not ARTIFACT_RE.match(parts[2]):
        raise invalid("artifact_invalid", "Path must be spec/<slug>/PRD.md, BACKLOG.md, DESIGN.md, EPIC-<id>.md, or spec/APPROVAL-POLICY.md")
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
FAST_PLAN_SECTIONS = (
    ("outcome", "Outcome and Demonstration"),
    ("verification", "Verification"),
    ("autonomy", "Autonomy and Escalation"),
)
FAST_LANE_SHAPE = {"size": "S", "risk": "Low", "uncertainty": "Resolved"}
CONTRACT_PATH_RE = re.compile(
    r"(^|[/._-])(contracts?|schemas?|migrations?|openapi|swagger)([/._-]|$)|\.(proto|sql|avsc|graphql|xsd)$")
TEST_SEGMENTS = ("test", "tests", "__tests__")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
TABLE_ROW_RE = re.compile(r"^\s*\|(.*)\|\s*$")
TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{3,}")
BULLET_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
LABEL_RE = re.compile(r"^\*{0,2}([^*:`]+?)\*{0,2}\s*:\s*(.*)$")
AC_REF_RE = re.compile(r"\bAC[\s#-]*(\d+)\b", re.IGNORECASE)
BACKTICK_RE = re.compile(r"`([^`]+)`")
ANGLE_PLACEHOLDER_RE = re.compile(r"^<[^>]*>$")
GLOB_CHARS = "*?[{"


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


PATH_ONLY_CHARS = frozenset("*?./\\")
ANNOTATION_RE = re.compile(r"(?:^|(?<=\s))\(([^()]*)\)")
STRICT_ENTRY_RE = re.compile(r"(?:`(?P<tick>[^`\s]+)`|(?P<bare>[^\s`()]+))[.:]?")
FENCE_RE = re.compile(r"\s*(?:`{3,}|~{3,})(.*)$")
TABLE_SEPARATOR_RE = re.compile(r"[\s|:-]*-{3,}[\s|:-]*")


def _path_placeholder(value):
    """A placeholder, except that `**`, `*`, `.` and the like are real whole-repository paths."""
    bare = value.strip().strip("`").strip()
    return False if bare and set(bare) <= PATH_ONLY_CHARS else _cell_placeholder(value)


def _split_list(text):
    """Split on commas and semicolons outside braces and parentheses so `{a,b}` reaches brace expansion."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char in "{(":
            depth += 1
        elif char in "})":
            depth = max(0, depth - 1)
        elif char in ",;" and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    if depth:
        return re.split(r"[,;]", text)
    return parts + [text[start:]]


def _trim_path(value):
    trimmed = value.strip().rstrip(".;,:").strip()
    return trimmed or (value.strip() if value.strip() and set(value.strip()) <= {"."} else "")


def _looks_like_path(word):
    word = _trim_path(word.strip("\"'"))
    return bool(word) and ("/" in word or "\\" in word or "*" in word or re.search(r"\w\.\w", word) is not None)


def _part_paths(part, residual=False):
    """Candidate paths in one list element: the element itself, its path-like words, and path-like words in parentheticals."""
    paths = []
    for note in ANNOTATION_RE.findall(part):
        paths.extend(_trim_path(word.strip("\"'")) for word in note.split() if _looks_like_path(word))
    rest = _trim_path(ANNOTATION_RE.sub(" ", part))
    if rest and not _path_placeholder(rest):
        words = rest.split()
        if (len(words) == 1 and not residual) or _looks_like_path(rest):
            paths.append(rest)
        if len(words) > 1:
            for word in words:
                for candidate in (_trim_path(word), _trim_path(word.strip("\"'()[]<>"))):
                    if _looks_like_path(candidate) and not _path_placeholder(candidate):
                        paths.append(candidate)
    return paths


def _entry_paths(entry):
    """Every candidate path in one bullet, table cell, or line; never discards text it cannot place.

    Backticked spans and the plain text around them are both scanned, lists are split on commas and
    semicolons outside braces, and parentheticals contribute any path-like words. An entry that is only a
    placeholder or a parenthetical without a path yields nothing.
    """
    spans = BACKTICK_RE.findall(entry)
    texts = [(span, False) for span in spans] + [(BACKTICK_RE.sub(" ", entry), bool(spans))]
    paths = []
    for text, residual in texts:
        for part in _split_list(text):
            paths.extend(dict.fromkeys(_part_paths(part, residual)))
    return paths


def _strict_entry_problem(entry):
    """Why an entry is not one path or glob per list element, optionally in backticks.

    Free text after a path is refused: a words-only note such as `(Makefile)` or `- Dockerfile` could hide
    an extensionless policy name that no pattern match would see.
    """
    for part in _split_list(entry):
        part = part.strip()
        if not part:
            continue
        match = STRICT_ENTRY_RE.fullmatch(part)
        token = match and (match.group("tick") or _trim_path(match.group("bare") or ""))
        if not token or re.fullmatch(r"\(.*\)", token) or _path_placeholder(token):
            return True
    return False


def _path_entries(lines, strict=False):
    """(paths, unparsed) for lines of bullets, table rows, and plain text: one entry per bullet or table cell.

    With strict, the entry (the first cell of a table row) must be a path or glob list; one that is prose,
    holds spaces in a path, or has a parenthetical that could hide a path is reported as unparsed. Only bare
    fence lines are skipped; text after a fence marker is an entry. A bare parenthetical such as `(none)` is
    ignored when real paths are listed, and reported when it is all there is.
    """
    paths, unparsed, ignorable = [], [], []
    for line in lines:
        fence = FENCE_RE.match(line)
        after_fence = bool(fence and fence.group(1).strip())
        if fence:
            line = fence.group(1).strip()
        if not line.strip() or (TABLE_SEPARATOR_RE.fullmatch(line) and not after_fence):
            continue
        row = TABLE_ROW_RE.match(line)
        bullet = BULLET_RE.match(line)
        entries = row.group(1).split("|") if row else [bullet.group(2) if bullet else line]
        for position, entry in enumerate(entries):
            problem = False
            if strict and position == 0 and entry.strip():
                problem = after_fence or _strict_entry_problem(entry)
            paths.extend(_entry_paths(entry))
            if problem:
                bare_note = not after_fence and re.fullmatch(r"\([^`]*\)", entry.strip()) and not _entry_paths(entry)
                (ignorable if bare_note else unparsed).append(entry.strip())
    if not paths:
        unparsed.extend(ignorable)
    return paths, unparsed


def _norm_path(value):
    """Lexical normal form (lowercase, posix, no '.', '..' or '//'); None when the entry is absolute or escapes the repo root."""
    value = value.strip().replace("\\", "/")
    if value.startswith("/") or re.match(r"[A-Za-z]:", value):
        return None
    normal = posixpath.normpath(value)
    if normal == ".":
        return ""
    if normal == ".." or normal.startswith("../"):
        return None
    return normal.casefold()


def _glob_base(value):
    cut = min([value.find(char) for char in GLOB_CHARS if char in value] or [len(value)])
    return value[:cut].rstrip("/")


def _expand_braces(value, limit=64):
    """Expand `{a,b}` groups (fnmatch has none); a runaway expansion is left unexpanded."""
    pending, done = [value], []
    while pending:
        current = pending.pop()
        match = re.search(r"\{([^{}]*)\}", current)
        if not match:
            done.append(current)
        else:
            pending.extend(current[:match.start()] + alt + current[match.end():] for alt in match.group(1).split(","))
        if len(pending) + len(done) > limit:
            return [value]
    return done


def paths_overlap(allowed, pattern):
    """Pure string test: could a file in the allowed entry also match the pattern? Never touches the filesystem.

    An empty or '.' allowed entry covers the whole repository, and an absolute or root-escaping allowed
    entry cannot be bounded, so both overlap every pattern.
    """
    if not pattern.strip():
        return False
    if not allowed.strip():
        return True
    dir_hint = (allowed.strip().replace("\\", "/").endswith("/"), pattern.strip().replace("\\", "/").endswith("/"))
    allowed, pattern = _norm_path(allowed), _norm_path(pattern)
    if allowed is None or pattern == "":
        return True
    if pattern is None:
        return False
    return any(_normalized_overlap(a, p, dir_hint) for a in _expand_braces(allowed) for p in _expand_braces(pattern))


MAX_OVERLAP_CELLS = 250_000


def _segments(path, as_directory):
    """Path segments; an entry that can name a directory (trailing '/', or a last segment without an
    extension) also covers everything beneath it, so it gains a closing '**'."""
    segments = [segment for segment in path.split("/") if segment]
    if segments and (as_directory or not re.search(r".\.[^.]", segments[-1])):
        segments.append("**")
    return segments


def _literal_edges(segment):
    cuts = [index for index, char in enumerate(segment) if char in "*?[]"]
    return segment[:cuts[0]], segment[cuts[-1] + 1:]


def _segment_match(left, right):
    left_glob, right_glob = any(char in left for char in "*?["), any(char in right for char in "*?[")
    if not left_glob and not right_glob:
        return left == right
    if fnmatch.fnmatchcase(left, right) or fnmatch.fnmatchcase(right, left):
        return True
    if left_glob and right_glob:
        (left_head, left_tail), (right_head, right_tail) = _literal_edges(left), _literal_edges(right)
        return (left_head.startswith(right_head) or right_head.startswith(left_head)) \
            and (left_tail.endswith(right_tail) or right_tail.endswith(left_tail))
    return False


def _any_depth(path, policy=False):
    """A slash-less glob (`*.sql`) matches at any depth, as in gitignore. A slash-less policy pattern does too,
    literal or not (`.env`, `Dockerfile`, `auth`); a slash-less literal allowed path and any path with a slash stay anchored."""
    if "/" in path or path == "**" or not (policy or any(char in path for char in "*?[")):
        return path
    return "**/" + path


def _normalized_overlap(allowed, pattern, dir_hint=(False, False)):
    """Can two normalized path sets intersect? Segment-wise glob-versus-glob matching in which '**' spans
    zero or more segments on either side. Pure string logic; oversized inputs fail closed."""
    left, right = _segments(_any_depth(allowed), dir_hint[0]), _segments(_any_depth(pattern, policy=True), dir_hint[1])
    if not left or not right:
        return True
    if len(left) * len(right) > MAX_OVERLAP_CELLS:
        return True
    rows, cols = len(left), len(right)
    table = [[False] * (cols + 1) for _ in range(rows + 1)]
    table[rows][cols] = True
    for i in range(rows, -1, -1):
        for j in range(cols, -1, -1):
            if i == rows and j == cols:
                continue
            a = left[i] if i < rows else None
            b = right[j] if j < cols else None
            if a == "**" or b == "**":
                table[i][j] = (a == "**" and (table[i + 1][j] or (j < cols and table[i][j + 1]))) \
                    or (b == "**" and (table[i][j + 1] or (i < rows and table[i + 1][j])))
            elif a is not None and b is not None:
                table[i][j] = _segment_match(a, b) and table[i + 1][j + 1]
    return table[0][0]


def path_covered(path, allowed_entries):
    path = _norm_path(path)
    if path is None:
        return False
    for allowed in allowed_entries:
        if not allowed.strip():
            continue
        allowed = _norm_path(allowed)
        if allowed is None:
            continue
        if fnmatch.fnmatchcase(path, allowed):
            return True
        base = _glob_base(allowed)
        if not base or path == base or path.startswith(base + "/"):
            return True
    return False


def _policy_lines(block):
    """The bullet's inline value and nested lines; a value still starting with '<' is an unfilled placeholder."""
    if not block or block["value"].startswith("<"):
        return []
    return [block["value"]] + [line for _, line in block["nested"]]


def _policy_text(block):
    return " ".join(_policy_lines(block))


def parse_tech_policy(tech_text):
    """Optional TECH.md bullets: `Protected paths:`, `Security trigger paths:`, `Doc sync: <glob> -> <path>`."""
    policy = {"protected": [], "security": [], "doc_sync": []}
    if not tech_text:
        return policy
    lines = list(enumerate(tech_text.replace("\r\n", "\n").split("\n"), 1))
    for name, label in (("protected", "protected paths"), ("security", "security trigger paths")):
        policy[name] = _path_entries(_policy_lines(_labelled_block(lines, lambda title, label=label: title == label)))[0]
    text = _policy_text(_labelled_block(lines, lambda title: title == "doc sync"))
    if text:
        spans = BACKTICK_RE.findall(text)
        for rule in spans if spans else _split_list(text):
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


def _allowed_paths(sections, strict=False):
    boundary = _find_section(sections, "change boundary")
    if boundary:
        block = _labelled_block(boundary["lines"], lambda title: title.startswith("allowed paths"))
        if block:
            paths, unparsed = _path_entries([block["value"]] + [line for _, line in block["nested"]], strict)
            return paths, unparsed, f"PLAN.md:{block['line']}"
    section = _find_section(sections, "allowed paths")
    if section:
        paths, unparsed = _path_entries([line for _, line in section["lines"]], strict)
        return paths, unparsed, f"PLAN.md:{section['line']}"
    return [], [], "PLAN.md"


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

    lane = meta.get("lane")
    fast = lane == "fast"
    if lane is not None and lane not in ("fast", "full"):
        findings.append(_finding("lane_invalid", "High", "lane must be fast or omitted", "PLAN.md frontmatter"))

    for key, title in (FAST_PLAN_SECTIONS if fast else REQUIRED_PLAN_SECTIONS):
        if not _find_section(sections, key):
            findings.append(_finding("section_missing", "High", f"Required section '{title}' is missing", "PLAN.md"))
    if fast and not (_find_section(sections, "allowed paths") or _find_section(sections, "change boundary")):
        findings.append(_finding("section_missing", "High", "Required section 'Allowed Paths' is missing", "PLAN.md"))

    risk = None
    declared = {}
    for name, value, location in _shape_values(meta, _find_section(sections, "delivery shape")):
        word = _first_word(value)
        if name in FAST_LANE_SHAPE and word:
            declared.setdefault(name, []).append(word)
        if name == "size" and word.upper() == "XL":
            findings.append(_finding("size_xl", "Critical", "Size XL must be split before approval", location))
        elif name == "uncertainty" and word.lower() == "open":
            findings.append(_finding("uncertainty_open", "Critical", "Open uncertainty returns to backlog or design", location))
        elif name == "risk" and word and risk is None:
            risk = word.lower()
    if fast:
        for name, wanted in FAST_LANE_SHAPE.items():
            words = declared.get(name, [])
            if not words:
                findings.append(_finding("fast_lane_shape", "High", f"Fast lane needs {name} {wanted}, but {name} is not declared", "PLAN.md"))
            elif any(word.lower() != wanted.lower() for word in words):
                findings.append(_finding(
                    "fast_lane_shape", "High", f"Fast lane requires {name} {wanted}, found {name} {words[0]}", "PLAN.md"))
        if weak_statement(meta.get("basis", "")):
            findings.append(_finding(
                "fast_lane_basis", "High",
                "Fast lane needs a basis naming the existing contract and design (at least two real words, not a placeholder)",
                "PLAN.md frontmatter"))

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

    allowed, unparsed, allowed_location = _allowed_paths(sections, strict=fast)
    policy = parse_tech_policy(tech_text)
    low_risk = risk == "low" or (fast and risk is None)
    for entry in unparsed:
        findings.append(_finding(
            "path_unparsed", "High",
            f"Allowed path entry '{entry}' is not a single path or glob; list one `path/or/glob` per entry, "
            "separated by commas or semicolons, with no note after the path", allowed_location))
    for path in allowed:
        if _norm_path(path) is None:
            findings.append(_finding(
                "path_escape", "High", f"Allowed path '{path}' is absolute or leaves the repository root", allowed_location))
        for pattern in policy["protected"]:
            if paths_overlap(path, pattern):
                findings.append(_finding(
                    "protected_path", "High", f"Allowed path '{path}' matches protected path '{pattern}'", allowed_location))
        if low_risk:
            for pattern in policy["security"]:
                if paths_overlap(path, pattern):
                    findings.append(_finding(
                        "security_risk", "High",
                        f"Risk is below Moderate but allowed path '{path}' matches security trigger path '{pattern}'", allowed_location))
    design = meta.get("design")
    if design is not None and design not in ("required", "not-required"):
        findings.append(_finding("design_invalid", "High", "design must be required, not-required, or omitted", "PLAN.md frontmatter"))
    elif design == "not-required":
        if weak_statement(meta.get("design_reason", "")):
            findings.append(_finding(
                "design_reason", "High",
                "design: not-required needs a design_reason (at least two real words, not a placeholder)", "PLAN.md frontmatter"))
        for path in allowed:
            normal = _norm_path(path)
            if normal is not None and CONTRACT_PATH_RE.search(normal) and normal.split("/")[0] not in TEST_SEGMENTS:
                findings.append(_finding(
                    "design_contradiction", "Medium",
                    f"design is not-required but allowed path '{path}' names a contract, schema, or migration", allowed_location))
    for source, required in policy["doc_sync"]:
        if any(paths_overlap(path, source) for path in allowed) and not path_covered(required, allowed):
            findings.append(_finding(
                "doc_sync", "Medium", f"Paths matching '{source}' require '{required}' in the allowed paths", allowed_location))

    return sorted(findings, key=lambda item: SEVERITIES.index(item["severity"]))


def check_plan_command(repo, plan_path, tech_option):
    tech_text = read_tech_text(repo, tech_option)
    findings = check_plan(read_limited(plan_path, MAX_PLAN_BYTES), tech_text)
    return {"ok": not any(item["severity"] in BLOCKING_SEVERITIES for item in findings), "findings": findings}


def check_fast_lane_eligibility(plan_text, tech_text):
    """Refuse a fast-lane plan that check-plan finds ineligible; the lane skips the gates, so it is enforced at approval."""
    findings = check_plan(plan_text, tech_text)
    failed = [item for item in findings if item["rule"] in FAST_LANE_BLOCKING_RULES and item["severity"] in BLOCKING_SEVERITIES]
    if failed:
        raise invalid("fast_lane_ineligible",
                      "Fast lane is refused: " + "; ".join(f"[{item['rule']}] {item['message']}" for item in failed)
                      + ". Use the full lane or fix the plan")


def format_findings(findings):
    counts = {name: sum(1 for item in findings if item["severity"] == name) for name in SEVERITIES}
    blocking = counts["Critical"] + counts["High"]
    head = ("FAIL" if blocking else "OK") + " check-plan: " + ", ".join(f"{counts[name]} {name}" for name in SEVERITIES)
    rows = [f"  {item['severity']} [{item['rule']}] {item['location']}: {item['message']}" for item in findings]
    return "\n".join([head] + rows)


# --- approval policy and delegated decisions ------------------------------

POLICY_RELATIVE = "spec/APPROVAL-POLICY.md"
POLICY_APPROVAL_KEYS = ("status", "approved_by", "approved_at", "approved_fingerprint")
POLICY_FIELDS = (
    "policy_id", "expires_at", "max_auto_accepts", "auto_plan_sizes", "auto_plan_risks", "auto_plan_uncertainty",
    "auto_profiles", "auto_accept_max_severity", "auto_accept_max_repairs", "never_delegate_paths",
    "never_delegate_changes", "on_accept",
)
POLICY_ITEM_RE = re.compile(r"^[A-Za-z0-9._/*?\[\]-]{1,200}$")
CHANGE_KINDS = ("public-contract", "dependency", "data-boundary", "destructive", "release")
ALWAYS_PROTECTED_CHANGES = ("destructive", "release")
POLICY_CHOICES = {
    "auto_plan_sizes": ("S", "M"),
    "auto_plan_risks": ("Low", "Moderate"),
    "auto_plan_uncertainty": ("Resolved", "Bounded"),
    "auto_profiles": ("Lean", "Balanced"),
    "never_delegate_changes": CHANGE_KINDS,
}
MAX_AUTO_ACCEPTS_LIMIT = 20
MAX_REPAIRS_LIMIT = 1
MAX_POLICY_DAYS = 366
MAX_POLICY_PATHS = 50
ON_ACCEPT_CHOICES = ("none", "commit")

DEPENDENCY_FILE_RE = re.compile(
    r"(^|/)(package(-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|requirements[^/]*\.txt|pyproject\.toml|poetry\.lock"
    r"|pipfile(\.lock)?|setup\.py|setup\.cfg|go\.(mod|sum)|cargo\.(toml|lock)|gemfile(\.lock)?|pom\.xml"
    r"|build\.gradle(\.kts)?|composer\.(json|lock)|packages\.config|directory\.packages\.props|[^/]+\.(cs|fs|vb)proj)$")
CHANGE_PATH_RULES = (
    ("public-contract", re.compile(r"(^|[/._-])(contracts?|schemas?|openapi|swagger)([/._-]|$)|\.(proto|graphql|avsc|xsd)$"), True),
    ("data-boundary", re.compile(r"(^|[/._-])(migrations?|schemas?)([/._-]|$)|\.sql$"), True),
    ("dependency", DEPENDENCY_FILE_RE, False),
    ("release", re.compile(r"(^|/)\.github/workflows(/|$)|(^|/)(changelog|release|publish)[^/]*(/|$)"), False),
)


def path_change_kinds(path):
    """Change kinds a path names. A heuristic backstop for the plan's own `changes:` declaration."""
    normal = _norm_path(path)
    if normal is None:
        return set(CHANGE_KINDS)
    kinds = set()
    for kind, pattern, skipped_in_tests in CHANGE_PATH_RULES:
        if pattern.search(normal) and not (skipped_in_tests and normal.split("/")[0] in TEST_SEGMENTS):
            kinds.add(kind)
    return kinds


def _policy_choice_errors(meta, key):
    value, allowed = meta[key], POLICY_CHOICES[key]
    if not isinstance(value, list) or not value:
        return [f"{key} must be a non-empty inline list"]
    errors = []
    if len(set(value)) != len(value):
        errors.append(f"{key} repeats an entry")
    bad = [item for item in value if item not in allowed]
    if bad:
        errors.append(f"{key} may only list: {', '.join(allowed)} (found {', '.join(bad)})")
    return errors


def policy_settings(meta):
    """(settings, errors) for a parsed policy frontmatter. There are no defaults: every field must be present and in range."""
    errors = [f"unknown field {key}" for key in sorted(set(meta) - set(POLICY_FIELDS) - set(POLICY_APPROVAL_KEYS))]
    errors += [f"missing field {key}" for key in POLICY_FIELDS if key not in meta]
    if errors:
        return None, errors
    for key in POLICY_FIELDS:
        if key in POLICY_CHOICES or key == "never_delegate_paths":
            continue
        if not isinstance(meta[key], str):
            errors.append(f"{key} must be a single value")
    if errors:
        return None, errors
    settings = {"policy_id": meta["policy_id"]}
    if not POLICY_ID_RE.match(meta["policy_id"]):
        errors.append("policy_id must be 3 to 64 letters, digits, '.', '_' or '-' and start with a letter or digit")
    expires = parse_timestamp(meta["expires_at"])
    settings["expires_at"] = expires
    if expires is None:
        errors.append("expires_at must be an ISO 8601 instant with seconds and an offset, for example 2026-12-31T23:59:59+01:00")
    limit = meta["max_auto_accepts"]
    if re.fullmatch(r"[1-9][0-9]?", limit) and int(limit) <= MAX_AUTO_ACCEPTS_LIMIT:
        settings["max_auto_accepts"] = int(limit)
    else:
        errors.append(f"max_auto_accepts must be a whole number from 1 to {MAX_AUTO_ACCEPTS_LIMIT}")
    repairs = meta["auto_accept_max_repairs"]
    if re.fullmatch(r"[0-9]", repairs) and int(repairs) <= MAX_REPAIRS_LIMIT:
        settings["max_repairs"] = int(repairs)
    else:
        errors.append(f"auto_accept_max_repairs must be 0 or {MAX_REPAIRS_LIMIT}")
    if meta["auto_accept_max_severity"] in SEVERITY_LIMITS:
        settings["max_severity"] = meta["auto_accept_max_severity"]
    else:
        errors.append("auto_accept_max_severity must be None, Low, or Medium")
    if meta["on_accept"] in ON_ACCEPT_CHOICES:
        settings["on_accept"] = meta["on_accept"]
    else:
        errors.append("on_accept must be none or commit")
    for key, name in (("auto_plan_sizes", "sizes"), ("auto_plan_risks", "risks"), ("auto_plan_uncertainty", "uncertainty"),
                      ("auto_profiles", "profiles"), ("never_delegate_changes", "never_changes")):
        problems = _policy_choice_errors(meta, key)
        errors.extend(problems)
        settings[name] = meta[key] if not problems else []
    if not set(ALWAYS_PROTECTED_CHANGES) <= set(settings["never_changes"]):
        errors.append("never_delegate_changes must always include " + ", ".join(ALWAYS_PROTECTED_CHANGES))
    paths = meta["never_delegate_paths"]
    if not isinstance(paths, list) or not paths or len(paths) > MAX_POLICY_PATHS:
        errors.append(f"never_delegate_paths must be an inline list of 1 to {MAX_POLICY_PATHS} paths or globs")
    elif any(_norm_path(item) is None for item in paths):
        errors.append("never_delegate_paths entries must stay inside the repository")
    settings["never_paths"] = paths if isinstance(paths, list) else []
    return (None, errors) if errors else (settings, [])


def _policy_view(state, reason, **extra):
    return {"state": state, "reason": reason, "path": POLICY_RELATIVE, **extra}


def read_policy(repo):
    """The policy file as it is now, judged without a clock: absent, invalid, unapproved, voided or approved.

    The fingerprint covers the body and every field except the four approval fields, so any edit after approval
    voids it. Approval needs a named human; there are no defaults and no placeholder identities.
    """
    repo = Path(repo)
    path = repo / POLICY_RELATIVE
    if path.is_symlink():
        return _policy_view("invalid", "the policy must not be a symbolic link")
    if not path.exists():
        return _policy_view("absent", f"{POLICY_RELATIVE} does not exist")
    if not path.is_file() or (repo / "spec").resolve() not in path.resolve().parents:
        return _policy_view("invalid", "the policy must be a regular file inside spec/")
    try:
        text = read_limited(path, MAX_PLAN_BYTES)
        front, body = split_plan(text)
        meta = parse_frontmatter(front, POLICY_ITEM_RE, True)
    except ProtocolError as error:
        return _policy_view("invalid", error.message)
    except (OSError, ValueError) as error:
        return _policy_view("invalid", f"cannot read the policy: {error}")
    settings, errors = policy_settings(meta)
    if errors:
        return _policy_view("invalid", "; ".join(errors))
    fingerprint = plan_fingerprint(meta, body, POLICY_APPROVAL_KEYS)
    common = {"policy_id": settings["policy_id"], "fingerprint": fingerprint, "settings": settings,
              "expires_at": settings["expires_at"]}
    status, approver = meta.get("status", "draft"), meta.get("approved_by", "pending")
    stamp, stored = meta.get("approved_at", "pending"), meta.get("approved_fingerprint", "pending")
    if not all(isinstance(item, str) for item in (status, approver, stamp, stored)):
        return _policy_view("invalid", "the approval fields must be single values", **common)
    if status != "approved":
        return _policy_view("unapproved", f"status is {status!r}; a named human must approve it", **common)
    if not_a_human(approver):
        return _policy_view("unapproved", "approved_by is not a named human", **common)
    approved_at = parse_timestamp(stamp)
    if approved_at is None:
        return _policy_view("unapproved", "approved_at is not a valid instant", **common)
    if stored != fingerprint:
        return _policy_view("voided", "the policy was edited after it was approved; a human must approve it again", **common)
    window = settings["expires_at"] - approved_at
    if window <= datetime.timedelta(0) or window > datetime.timedelta(days=MAX_POLICY_DAYS):
        return _policy_view("invalid", f"the policy must expire within {MAX_POLICY_DAYS} days after its approval")
    return _policy_view("approved", None, granted_by=approver, approved_at=approved_at, **common)


def policy_active(view, at):
    """(True, None) when the policy may take a decision at `at`, else (False, why). Fails closed on every doubt."""
    if view["state"] != "approved":
        return False, f"the approval policy is {view['state']}: {view['reason']}"
    if at < view["approved_at"]:
        return False, "the clock is earlier than the policy approval; refusing to delegate"
    if at >= view["expires_at"]:
        return False, f"the policy expired at {iso_instant(view['expires_at'])}"
    return True, None


def active_packages(repo):
    """Package folders whose delivery is in progress. An unreadable record counts as in progress."""
    found = []
    for record_path in sorted(Path(repo, "spec").glob("*/deliveries/*/DELIVERY-RUN.json")):
        try:
            record = read_record(record_path)
        except ProtocolError:
            found.append(record_path.parent.name)
            continue
        if isinstance(record, dict) and record.get("delivery_status") in ACTIVE_STATUSES:
            found.append(record_path.parent.name)
    return found


def approve_policy(repo, by, expected_fingerprint):
    """A named human approves the policy as it stands; the approval binds the fingerprint the human reviewed."""
    if not by or not_a_human(by):
        raise invalid("human_required", "Approving a policy needs a named human, not an agent identity or a placeholder")
    if not expected_fingerprint:
        raise invalid("fingerprint_required", "Pass --expect-fingerprint from `policy`, so the approval binds what the human reviewed")
    path = Path(repo) / POLICY_RELATIVE
    with exclusive_lock(path):
        active = active_packages(repo)
        if active:
            raise invalid("delivery_in_progress", "The policy cannot change while a delivery is in progress; open packages: " + ", ".join(sorted(active)))
        view = read_policy(repo)
        if view["state"] in ("absent", "invalid"):
            raise invalid("policy_invalid", view["reason"])
        if view["fingerprint"] != expected_fingerprint:
            raise invalid("artifact_changed", "The policy changed since the human reviewed it; show it again")
        at = current_time()
        if view["state"] == "approved" and policy_active(view, at)[0]:
            raise invalid("policy_already_approved", "The policy is already approved; edit it to change it, then approve the new version")
        expires = view["expires_at"]
        if expires <= at or expires - at > datetime.timedelta(days=MAX_POLICY_DAYS):
            raise invalid("policy_expiry", f"expires_at must be in the future and within {MAX_POLICY_DAYS} days of the approval")
        text = read_limited(path, MAX_PLAN_BYTES)
        edited = set_frontmatter(text, {
            "status": "approved", "approved_by": by, "approved_at": iso_instant(at),
            "approved_fingerprint": view["fingerprint"],
        })
        write_atomic_text(path, edited)
    return {"approved": POLICY_RELATIVE, "policy_id": view["policy_id"], "fingerprint": view["fingerprint"],
            "expires_at": iso_instant(expires)}


def plan_allowed_paths(plan_text):
    """(paths, unparsed) of the plan's allowed paths, read strictly."""
    text = plan_text.replace("\r\n", "\n")
    try:
        front, body = split_plan(text)
    except ProtocolError:
        return [], ["PLAN.md frontmatter"]
    first_line = text[:len(text) - len(body)].count("\n") + 1
    paths, unparsed, _ = _allowed_paths(_plan_sections(body.split("\n"), first_line), strict=True)
    return paths, unparsed


def declared_shape(plan_text):
    """{size|risk|uncertainty: set of lowercase first words} as the plan declares them."""
    text = plan_text.replace("\r\n", "\n")
    try:
        front, body = split_plan(text)
        meta = parse_frontmatter(front)
    except ProtocolError:
        return {}
    first_line = text[:len(text) - len(body)].count("\n") + 1
    sections = _plan_sections(body.split("\n"), first_line)
    shape = {}
    for name, value, _location in _shape_values(meta, _find_section(sections, "delivery shape")):
        word = _first_word(value)
        if name in FAST_LANE_SHAPE and word:
            shape.setdefault(name, set()).add(word.lower())
    return shape


def plan_outcome(plan_path):
    try:
        text = read_limited(plan_path, MAX_PLAN_BYTES).replace("\r\n", "\n")
        front, body = split_plan(text)
    except (ProtocolError, OSError, ValueError):
        return "(PLAN.md unreadable)"
    first_line = text[:len(text) - len(body)].count("\n") + 1
    section = _find_section(_plan_sections(body.split("\n"), first_line), "outcome")
    if section:
        block = _labelled_block(section["lines"], lambda title: title == "outcome")
        if block and not _cell_placeholder(block["value"]):
            return block["value"][:200]
        for _number, line in section["lines"]:
            if line.strip():
                return line.strip(" -*")[:200]
    return "(no outcome line)"


def staged_paths(repo):
    return [item.decode("utf-8", "surrogateescape") for item in git(repo, "diff", "--cached", "--name-only", "-z").split(b"\0") if item]


def scan_delegations(repo):
    """(entries, problems): every delegated decision in the repository's run records, with its review if any."""
    entries, problems = [], []
    repo = Path(repo)
    for record_path in sorted(repo.glob("spec/*/deliveries/*/DELIVERY-RUN.json")):
        package = record_path.parent
        label = package.relative_to(repo).as_posix()
        try:
            record = read_record(record_path)
        except ProtocolError as error:
            problems.append(f"{label}: {error.message}")
            continue
        if record is None or is_legacy_record(record):
            continue
        issues = validate_structure(record)
        if issues:
            problems.append(f"{label}: {'; '.join(issues[:2])}")
            continue
        reviews = {item["kind"]: item for item in (record.get("delegation") or {}).get("reviews", [])}
        approval = record["plan"]["approval"] if record["plan"] else {}
        acceptance = record["acceptance"]
        for kind, part, decided_by, decided_at in (
            ("plan", approval, approval.get("approved_by"), approval.get("approved_at")),
            ("accept", acceptance, acceptance["decided_by"], acceptance["decided_at"]),
        ):
            if "policy_fingerprint" in part:
                entries.append({
                    "delivery_id": record["delivery_id"], "package": label, "record_path": record_path, "kind": kind,
                    "decided_by": decided_by, "decided_at": decided_at, "granted_by": part["granted_by"],
                    "policy_fingerprint": part["policy_fingerprint"], "review": reviews.get(kind), "record": record,
                })
    return entries, problems


def digest_entry(repo, entry):
    shown = {key: entry[key] for key in ("delivery_id", "package", "kind", "decided_by", "decided_at", "granted_by", "policy_fingerprint")}
    shown["outcome"] = plan_outcome(Path(repo) / entry["package"] / "PLAN.md")
    if entry["kind"] != "accept":
        return shown
    record = entry["record"]
    candidate = record["candidate"] or {"base_revision": "HEAD", "changed_paths": []}
    paths = candidate["changed_paths"]
    commit = (record.get("delegation") or {}).get("commit")
    listed = " ".join(shlex.quote(path) for path in paths)
    shown.update({
        "changed_paths": paths, "commit": commit,
        "diff": " ".join(["git", "diff", candidate["base_revision"], "--"] + [shlex.quote(path) for path in paths]),
        "revert": (f"git revert {commit}" if commit else
                   f"git restore --source {candidate['base_revision']} --worktree -- {listed}")
                  + "; the package stays accepted and the revert is new work",
    })
    return shown


def record_reviews(repo, by, decision, delivery_id=None, reason=None, at=None):
    """A human acknowledges every unreviewed delegated decision, or rejects one delegated acceptance after the fact."""
    if not by or not_a_human(by):
        raise invalid("human_required", "A review needs a named human, not an agent identity, a policy, or a placeholder")
    if decision == "rejected" and weak_statement(reason):
        raise invalid("reason_required", "A post-hoc rejection needs a stated reason (at least two real words)")
    stamp = iso_instant(at or current_time())
    reviewed = []
    with exclusive_lock(Path(repo) / POLICY_RELATIVE):
        entries, problems = scan_delegations(repo)
        pending = [item for item in entries if item["review"] is None]
        if delivery_id is not None:
            pending = [item for item in pending if item["delivery_id"] == delivery_id and item["kind"] == "accept"]
            if not pending:
                raise invalid("digest_unknown", f"{delivery_id} has no unreviewed delegated acceptance")
        for record_path in sorted({item["record_path"] for item in pending}):
            kinds = [item["kind"] for item in pending if item["record_path"] == record_path]
            with exclusive_lock(record_path):
                stored = read_record(record_path)
                issues = validate_structure(stored)
                if issues:
                    raise invalid("record_invalid", "; ".join(issues))
                updated = json.loads(json.dumps(stored))
                block = updated.setdefault("delegation", {"commit": None, "reviews": []})
                done = {item["kind"] for item in block["reviews"]}
                for kind in kinds:
                    if kind not in done:
                        block["reviews"].append({"kind": kind, "decision": decision, "by": by, "at": stamp,
                                                 "reason": reason if decision == "rejected" else None})
                updated["state_revision"] = stored["state_revision"] + 1
                issues = validate_structure(updated)
                if issues:
                    raise invalid("record_invalid", "; ".join(issues))
                write_atomic(record_path, updated)
                reviewed.extend(f"{updated['delivery_id']}:{kind}" for kind in kinds)
    return {"reviewed": reviewed, "decision": decision, "problems": problems}


class Delegation:
    """Decides whether the human-approved policy covers one decision. Every instance reads the policy file afresh."""

    def __init__(self, repo, package_dir=None, workflow=None, plan_text=None, tech_text=None, changed_paths=None, at=None):
        self.repo = Path(repo).resolve()
        self.package_dir = package_dir
        self.workflow = workflow
        self.plan_text = plan_text
        self.tech_text = tech_text
        self.changed_paths = changed_paths
        self.at = at if at is not None else current_time()
        self._view = None
        self._counted = None

    def view(self):
        if self._view is None:
            self._view = read_policy(self.repo)
        return self._view

    def policy_gate(self):
        """None when the policy may decide now, else the reason it may not."""
        return policy_active(self.view(), self.at)[1]

    def counter(self):
        if self._counted is None:
            entries, problems = scan_delegations(self.repo)
            self._counted = (sum(1 for item in entries if item["kind"] == "accept" and item["review"] is None), problems)
        return self._counted

    def counter_reasons(self, settings):
        count, problems = self.counter()
        if problems:
            return ["delegated decisions cannot be counted: " + problems[0]]
        if count >= settings["max_auto_accepts"]:
            return [f"{count} delegated acceptance(s) await review and the limit is {settings['max_auto_accepts']}; a human runs digest --ack"]
        return []

    def policy_action(self, action, extra):
        view = self.view()
        return {"action": action, "actor": "coordinator", "policy_id": view["policy_id"],
                "policy_fingerprint": view["fingerprint"], "granted_by": view["granted_by"], **extra,
                "reason": f"The approval policy {view['policy_id']} (approved by {view['granted_by']}) covers this decision; "
                          "the validator re-checks it when it records it"}

    def summary(self):
        view = self.view()
        shown = {"state": view["state"], "reason": view["reason"], "path": POLICY_RELATIVE}
        if "fingerprint" in view:
            shown.update({"policy_id": view["policy_id"], "fingerprint": view["fingerprint"],
                          "expires_at": iso_instant(view["expires_at"])})
            shown["settings"] = {key: (iso_instant(value) if isinstance(value, datetime.datetime) else value)
                                 for key, value in view["settings"].items()}
        if view["state"] == "approved":
            shown.update({"granted_by": view["granted_by"], "approved_at": iso_instant(view["approved_at"])})
        active, why = policy_active(view, self.at)
        shown.update({"active": active, "active_reason": why})
        count, problems = self.counter()
        shown.update({"unreviewed_acceptances": count, "problems": problems})
        return shown

    @staticmethod
    def _path_reasons(paths, settings, label):
        reasons = []
        for path in paths:
            if _norm_path(path) is None:
                reasons.append(f"{label} {path!r} is absolute or leaves the repository")
            for pattern in settings["never_paths"]:
                if paths_overlap(path, pattern):
                    reasons.append(f"{label} {path!r} matches never_delegate_paths entry {pattern!r}")
            for kind in sorted(path_change_kinds(path) & set(settings["never_changes"])):
                reasons.append(f"{label} {path!r} looks like a {kind} change, which never delegates")
        return reasons

    @staticmethod
    def _declared_change_reasons(plan, settings):
        declared = plan["changes"]
        if not isinstance(declared, list):
            return ["the plan's changes must be an inline list"]
        return [f"the plan declares a {kind} change, which never delegates" for kind in settings["never_changes"] if kind in declared]

    def plan_reasons(self, plan, plan_text=None, profile="Balanced", floor="Lean", epic_policy="risk-based", mandatory=()):
        """Why the policy may not approve this plan; an empty list means it may."""
        blocked = self.policy_gate()
        if blocked:
            return [blocked]
        settings, text = self.view()["settings"], plan_text if plan_text is not None else self.plan_text
        if text is None:
            return ["the plan text is unavailable"]
        reasons = []
        if "Compliance" in (profile, floor):
            reasons.append("the Compliance profile never delegates")
        elif profile not in settings["profiles"]:
            reasons.append(f"profile {profile} is not in auto_profiles")
        if epic_policy == "per-story" or "security" in mandatory:
            reasons.append("the security stage is required for this package")
        if self.workflow is not None and self.package_dir is not None:
            try:
                check_plan_gates(self.package_dir.parent.parent, self.workflow, plan, text, self.tech_text)
            except ProtocolError as error:
                reasons.append(error.message)
        shape = declared_shape(text)
        for key, allowed in (("size", settings["sizes"]), ("risk", settings["risks"]), ("uncertainty", settings["uncertainty"])):
            values = shape.get(key, set())
            if len(values) != 1:
                reasons.append(f"the plan must declare {key} exactly once")
            elif next(iter(values)) not in {item.lower() for item in allowed}:
                reasons.append(f"plan {key} {next(iter(values))} is not in the policy's list ({', '.join(allowed)})")
        if self.tech_text is None:
            reasons.append("TECH.md is absent, so protected and security trigger paths cannot be checked")
        try:
            findings = check_plan(text, self.tech_text)
        except ProtocolError as error:
            findings = []
            reasons.append(error.message)
        blocking = sorted({f"{item['severity']} [{item['rule']}]" for item in findings if item["severity"] in BLOCKING_SEVERITIES})
        if blocking:
            reasons.append("check-plan reports " + ", ".join(blocking))
        allowed_paths, unparsed = plan_allowed_paths(text)
        if unparsed or not allowed_paths:
            reasons.append("the allowed paths must be one path or glob per entry, and there must be at least one")
        reasons.extend(self._path_reasons(allowed_paths, settings, "allowed path"))
        for path in allowed_paths:
            for pattern in parse_tech_policy(self.tech_text)["security"]:
                if paths_overlap(path, pattern):
                    reasons.append(f"allowed path {path!r} matches security trigger path {pattern!r}")
        reasons.extend(self._declared_change_reasons(plan, settings))
        reasons.extend(self.counter_reasons(settings))
        return list(dict.fromkeys(reasons))

    def accept_reasons(self, record, plan, fingerprint):
        """Why the policy may not accept this candidate; an empty list means it may."""
        blocked = self.policy_gate()
        if blocked:
            return [blocked]
        settings = self.view()["settings"]
        if record["delivery_status"] != "awaiting-acceptance" or record["candidate"] is None:
            return ["only a package awaiting acceptance with a candidate can be accepted"]
        reasons = list(validate_record(record, plan, fingerprint, self.view))
        reasons.extend(acceptance_record_reasons(record, settings))
        paths = self.changed_paths if self.changed_paths is not None else record["candidate"]["changed_paths"]
        allowed_paths, unparsed = plan_allowed_paths(self.plan_text or "")
        if unparsed or not allowed_paths:
            reasons.append("the allowed paths must be one path or glob per entry, and there must be at least one")
        outside = [path for path in paths if not path_covered(path, allowed_paths)]
        if outside:
            reasons.append("changed paths outside the allowed paths: " + ", ".join(outside[:5]))
        reasons.extend(self._path_reasons(paths, settings, "changed path"))
        if "destructive" in settings["never_changes"] and any(
                not (self.repo / path).exists() and not (self.repo / path).is_symlink() for path in paths):
            reasons.append("the candidate deletes a file, which never delegates")
        reasons.extend(self._declared_change_reasons(plan, settings))
        reasons.extend(self.counter_reasons(settings))
        if settings["on_accept"] == "commit" and staged_paths(self.repo):
            reasons.append("the index already holds staged changes, so a local commit of only this package is not possible")
        return list(dict.fromkeys(reasons))


def commit_paths(repo, paths, subject, body):
    """One local commit of exactly `paths`. Never pushes, never stages anything else, never touches a remote."""
    for path in paths:
        normal = posixpath.normpath(path.replace("\\", "/"))
        if normal.startswith(("/", "../")) or normal in ("..", ".git") or normal.startswith(".git/") or re.match(r"[A-Za-z]:", normal):
            raise invalid("commit_refused", f"Refusing to stage {path!r}")
    if not paths:
        return None
    if staged_paths(repo):
        raise invalid("index_dirty", "The index already holds staged changes; refusing to commit")
    try:
        for start in range(0, len(paths), 100):
            git(repo, "--literal-pathspecs", "add", "--", *paths[start:start + 100])
        staged = set(staged_paths(repo))
        if staged - set(paths):
            raise invalid("commit_refused", "Staging touched paths outside the package; nothing was committed")
        if not staged:
            return None
        git(repo, "commit", "-q", "-m", subject, "-m", body)
    except BaseException:
        for start in range(0, len(paths), 100):
            with contextlib.suppress(ProtocolError):
                git(repo, "--literal-pathspecs", "reset", "-q", "--", *paths[start:start + 100])
        raise
    return head_revision(repo)


def delegate_accept(repo, package_dir, expected_revision, at=None):
    """Accept a package in the policy's name when every condition holds; optionally commit its paths locally."""
    plan_path, record_path = package_dir / "PLAN.md", package_dir / "DELIVERY-RUN.json"
    delegation = Delegation(repo, package_dir, tech_text=read_tech_text(repo), at=at)
    taken = {}

    def decide(stored, plan):
        if stored is None:
            raise invalid("plan_unapproved", "No run record; approve the plan first")
        candidate = facts(repo, package_dir, stored)
        delegation.plan_text = read_limited(plan_path, MAX_PLAN_BYTES)
        delegation.changed_paths = candidate["changed_paths"]
        reasons = delegation.accept_reasons(stored, plan, candidate["fingerprint"])
        if reasons:
            raise invalid("delegation_refused", "; ".join(reasons))
        view = delegation.view()
        updated = json.loads(json.dumps(stored))
        updated["acceptance"] = {
            "decision": "accepted", "decided_by": policy_identity(view["policy_id"]),
            "decided_at": iso_instant(delegation.at), "feedback": f"Accepted under approval policy {view['policy_id']}",
            "granted_by": view["granted_by"], "policy_fingerprint": view["fingerprint"],
        }
        updated["delivery_status"] = "accepted"
        taken.update({"paths": candidate["changed_paths"], "view": view, "base": candidate["base_revision"]})
        return updated

    with exclusive_lock(Path(repo) / POLICY_RELATIVE):
        accepted = update_record(record_path, decide, expected_revision, plan_path, delegation.view)
        view = taken["view"]
        result = {"status": "accepted", "decided_by": policy_identity(view["policy_id"]),
                  "granted_by": view["granted_by"], "policy_fingerprint": view["fingerprint"],
                  "state_revision": accepted["state_revision"], "commit": None}
        if view["settings"]["on_accept"] == "commit":
            subject = f"Deliver {accepted['delivery_id']} (accepted under policy {view['policy_id']})"
            body = f"Policy-Fingerprint: {view['fingerprint']}\nGranted-By: {view['granted_by']}"
            try:
                sha = commit_paths(repo, taken["paths"], subject, body)
                if sha:
                    def record_commit(stored, _plan):
                        updated = json.loads(json.dumps(stored))
                        updated.setdefault("delegation", {"commit": None, "reviews": []})["commit"] = sha
                        return updated

                    update_record(record_path, record_commit, accepted["state_revision"], None, delegation.view)
                    result["commit"] = sha
            except ProtocolError as error:
                result["commit_error"] = error.message
        return result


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
    artifact.add_argument("--path", required=False, default=None, help="spec/<slug>/<ARTIFACT>.md")
    artifact.add_argument("--by", required=True)
    artifact.add_argument("--expect-fingerprint", help="refuse unless the artifact still has this fingerprint (from feature-next)")
    artifact.add_argument("--bundle", default=None, help="comma-separated PRD, BACKLOG, DESIGN, or EPIC-* items to approve together")
    artifact.add_argument("--slug", default=None, help="feature folder holding the bundle artifacts")
    commands.add_parser("validate")
    commands.add_parser("inspect")
    following = commands.add_parser("next", help="print the next required action (read-only)")
    following.add_argument("--workflow", default="bug", help="used only before a run record exists")
    following.add_argument("--capabilities", default=None, help="comma-separated host capabilities; omit to skip the check")
    following.add_argument("--host", default=None, help="derive capabilities from a host profile's verified entries")
    following.add_argument("--queue", default=None, help="comma-separated packages or delivery ids to walk as a queue")
    statistics = commands.add_parser("stats", help="print read-only delivery statistics (read-only)")
    statistics.add_argument("--packages", default=None,
                            help="comma-separated package folders to cover instead of all of spec/")
    approve = commands.add_parser("approve")
    approve.add_argument("--by", required=True)
    approve.add_argument("--workflow", default="bug")
    approve.add_argument("--expect-plan-fingerprint", help="refuse unless PLAN.md still has this fingerprint (from `next`)")
    approve.add_argument("--profile", choices=PROFILES, default="Balanced")
    approve.add_argument("--profile-floor", choices=PROFILES, default="Lean")
    approve.add_argument("--epic-security-policy", choices=EPIC_POLICIES, default="risk-based")
    approve.add_argument("--mandatory-stage", action="append", default=[], choices=STAGES)
    approve.add_argument("--expected-revision", type=int)
    approve.add_argument("--set", dest="set_items", default=None,
                         help="comma-separated packages or delivery ids to approve together as one set")
    approve.add_argument("--set-id", dest="set_id", default=None, help="optional set name stored on each run record")
    move = commands.add_parser("transition")
    move.add_argument("--to", required=True, choices=STATUSES)
    move.add_argument("--expected-revision", type=int, required=True)
    move.add_argument("--capabilities", default="")
    move.add_argument("--host", default=None, help="derive capabilities from a host profile's verified entries")
    move.add_argument("--decided-by")
    move.add_argument("--reason")
    move.add_argument("--human-guided", action="store_true")
    raising = commands.add_parser("raise-profile", help="raise the assurance profile of an open package; never lowers it")
    raising.add_argument("--to", required=True, choices=PROFILES)
    raising.add_argument("--expected-revision", type=int, required=True)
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
    brief = commands.add_parser("acceptance-brief", help="list every queued package awaiting acceptance (read-only)")
    brief.add_argument("--queue", default=None, help="comma-separated packages or delivery ids")
    commands.add_parser("policy", help="show the approval policy, whether it may decide now, and its fingerprint (read-only)")
    digest = commands.add_parser("digest", help="list delegated decisions that no human has reviewed; --ack or --reject records the review")
    digest.add_argument("--ack", action="store_true", help="acknowledge every unreviewed delegated decision (resets the counter)")
    digest.add_argument("--reject", metavar="DELIVERY_ID", help="mark one delegated acceptance rejected after the fact; the package stays accepted")
    digest.add_argument("--by", help="the named human recording the review")
    digest.add_argument("--reason", help="why a delegated acceptance is rejected")
    delegate = commands.add_parser("delegate", help="take a plan or acceptance decision in the approval policy's name when every condition holds")
    delegate.add_argument("--decision", required=True, choices=("plan", "accept"))
    delegate.add_argument("--workflow", default="bug")
    delegate.add_argument("--expect-plan-fingerprint", help="refuse unless PLAN.md still has this fingerprint (from `next`)")
    delegate.add_argument("--profile", choices=PROFILES, default="Balanced")
    delegate.add_argument("--profile-floor", choices=PROFILES, default="Lean")
    delegate.add_argument("--epic-security-policy", choices=EPIC_POLICIES, default="risk-based")
    delegate.add_argument("--mandatory-stage", action="append", default=[], choices=STAGES)
    delegate.add_argument("--expected-revision", type=int)
    return root


def facts(repo, package_dir, record):
    prefix = package_dir.relative_to(repo).as_posix()
    base = record["candidate"]["base_revision"] if record and record["candidate"] else head_revision(repo)
    return compute_candidate(repo, base, prefix)


def legacy_command(command, record):
    if command not in ("validate", "inspect"):
        raise invalid(
            "legacy_record",
            f"The run record is schema {record['schema_version']} (read-only history); the validator only reads it. "
            "Convert an open package with sdp-migrate; accepted and rejected records are never rewritten",
        )
    errors = legacy_errors(record)
    if errors:
        raise ProtocolError(EXIT_INVALID, "invalid_record", "; ".join(errors))
    return legacy_summary(record, errors)


def delegate_command(arguments, repo, package_dir, plan_text, plan, record):
    record_path, plan_path = package_dir / "DELIVERY-RUN.json", package_dir / "PLAN.md"
    if arguments.decision == "accept":
        if record is None:
            raise invalid("plan_unapproved", "No run record; approve the plan first")
        if arguments.expected_revision is None:
            raise ProtocolError(EXIT_USAGE, "usage", "--expected-revision is required to accept")
        return delegate_accept(repo, package_dir, arguments.expected_revision)
    if record is not None:
        raise invalid("delegation_refused", "A policy approves a plan only once, before a run record exists; a human approves a replan")
    selected = load_workflow(arguments.workflow)
    delegation = Delegation(repo, package_dir, selected, plan_text, read_tech_text(repo))
    profile_policy = {
        "profile_floor": arguments.profile_floor,
        "epic_security_policy": arguments.epic_security_policy,
        "mandatory_stages": sorted(set(arguments.mandatory_stage)),
    }

    def gate_check(parsed, text):
        reasons = delegation.plan_reasons(parsed, text, arguments.profile, arguments.profile_floor,
                                          arguments.epic_security_policy, arguments.mandatory_stage)
        if reasons:
            raise invalid("delegation_refused", "; ".join(reasons))

    with exclusive_lock(Path(repo) / POLICY_RELATIVE):
        blocked = delegation.policy_gate()
        if blocked:
            raise invalid("delegation_refused", blocked)
        view = delegation.view()
        granted = {"granted_by": view["granted_by"], "policy_fingerprint": view["fingerprint"],
                   "decided_at": iso_instant(delegation.at)}
        approve_plan(
            record_path, plan_path, None,
            lambda: new_record(package_dir.name, arguments.workflow, arguments.profile, profile_policy),
            policy_identity(view["policy_id"]), arguments.expect_plan_fingerprint, gate_check,
            delegation=granted, policy_source=delegation.view,
        )
    return {"status": "planned", "approved": True, "decided_by": policy_identity(view["policy_id"]),
            "granted_by": view["granted_by"], "policy_fingerprint": view["fingerprint"]}


def digest_command(arguments):
    repo = Path(arguments.repo).resolve()
    if arguments.ack and arguments.reject:
        raise ProtocolError(EXIT_USAGE, "usage", "Use either --ack or --reject, not both")
    if arguments.ack or arguments.reject:
        if not arguments.by:
            raise ProtocolError(EXIT_USAGE, "usage", "--by is required: the named human recording the review")
        if arguments.ack:
            return record_reviews(repo, arguments.by, "acknowledged")
        return record_reviews(repo, arguments.by, "rejected", arguments.reject, arguments.reason)
    entries, problems = scan_delegations(repo)
    pending = [digest_entry(repo, item) for item in entries if item["review"] is None]
    delegation = Delegation(repo)
    view = delegation.view()
    return {
        "unreviewed": pending, "reviewed": len(entries) - len(pending),
        "unreviewed_acceptances": delegation.counter()[0],
        "max_auto_accepts": view["settings"]["max_auto_accepts"] if "settings" in view else None,
        "problems": problems,
    }


def package_next(arguments, repo, package_dir, plan_text, plan, record):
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
    candidate = facts(repo, package_dir, record) if record and record["candidate"] else None
    delegation = Delegation(
        repo, package_dir, workflow, plan_text, read_tech_text(repo),
        candidate["changed_paths"] if candidate else None,
    )
    fingerprint = candidate["fingerprint"] if candidate else None
    return {**next_action(workflow, record, plan, fingerprint, capabilities, delegation), "capability_source": source}


def comma_items(raw, what):
    items = [item.strip() for item in raw.split(",") if item.strip()]
    if not items:
        raise ProtocolError(EXIT_USAGE, "usage", f"{what} needs a comma-separated list")
    return items


def package_name(repo_root, package_dir):
    return package_dir.resolve().relative_to(Path(repo_root)).as_posix()


def resolve_set_item(repo, item):
    try:
        return resolve_package(repo, item)
    except ProtocolError:
        pass
    if not TOKEN_RE.match(item):
        raise ProtocolError(EXIT_USAGE, "usage", f"Cannot resolve a package or delivery id {item!r}")
    repo_root = Path(repo).resolve()
    parents = sorted({match.parent for match in repo_root.glob(f"spec/*/deliveries/{item}/PLAN.md")})
    if len(parents) > 1:
        raise ProtocolError(EXIT_USAGE, "usage", f"{item!r} names deliveries in several features; use the package path")
    if not parents:
        raise ProtocolError(EXIT_USAGE, "usage", f"No package folder matches {item!r}")
    return resolve_package(repo, parents[0].relative_to(repo_root).as_posix())


# --- delivery stats ---------------------------------------------------------

HUMAN_STOP_KINDS = ("plan", "acceptance")


def _human_stop(kind, name):
    return 1 if _is_str(name) and not not_a_human(name) else 0


def _hours_between(start, end):
    if start is None or end is None:
        return None
    seconds = (end - start).total_seconds()
    return round(seconds / 3600.0, 2) if seconds >= 0 else None


def package_stats(record, label):
    """Per-delivery-package aggregates; a metric stays None (unavailable) when the record cannot supply it.

    Envelope values that cannot supply a metric degrade to unavailable; a structurally
    broken stage_results raises and stats_command routes that record to unparsed.
    """
    acceptance = record.get("acceptance")
    acceptance = acceptance if isinstance(acceptance, dict) else {}
    schema4 = not is_legacy_record(record)
    plan = record.get("plan")
    if isinstance(plan, dict):
        plan_approval = plan.get("approval")
        plan_approval = plan_approval if isinstance(plan_approval, dict) else {}
    else:
        plan_approval = {}
    delegated = "policy_fingerprint" in acceptance
    accepted = record.get("delivery_status") == "accepted" and acceptance.get("decision") == "accepted"
    decided_by = acceptance.get("decided_by")
    human_acceptance = (
        record.get("delivery_status") in TERMINAL
        and acceptance.get("decision") in ("accepted", "rejected")
        and _is_str(decided_by) and not delegated and not not_a_human(decided_by)
    )
    stages = {}
    results = record.get("stage_results")
    if results is not None and not isinstance(results, list):
        raise ValueError(f"{label}: stage_results must be a list")
    for result in results or []:
        findings = result.get("findings") if isinstance(result.get("findings"), list) else []
        stages[result.get("stage")] = stages.get(result.get("stage"), 0) + sum(
            1 for item in findings if isinstance(item, str))
    delegation = record.get("delegation")
    reviews = (delegation.get("reviews") if isinstance(delegation, dict) else None) or []
    post_hoc = sum(1 for item in reviews
                   if isinstance(item, dict) and item.get("kind") == "accept" and item.get("decision") == "rejected")
    rejected = record.get("rejected_candidates") if schema4 else record.get("autonomous_rejection_count")
    rejected = rejected if isinstance(rejected, int) and not isinstance(rejected, bool) and rejected >= 0 else None
    repair = None if rejected is None else 1 if rejected > 0 else 0
    return {
        "package": label,
        "schema": record.get("schema_version") if isinstance(record.get("schema_version"), int) else None,
        "status": record.get("delivery_status"),
        "human_stops": {
            "plan": _human_stop("plan", plan_approval.get("approved_by")) if schema4 else None,
            "acceptance": 1 if human_acceptance else (0 if record.get("delivery_status") in TERMINAL else None),
        },
        "plan_to_acceptance_hours": _hours_between(
            parse_timestamp(plan_approval.get("approved_at")),
            parse_timestamp(acceptance.get("decided_at")),
        ) if record.get("delivery_status") in TERMINAL else None,
        "repairs": rejected,
        "repaired": repair,
        "accepted": accepted,
        "auto_accept": delegated and accepted,
        "post_hoc_rejections": post_hoc,
        "findings_by_stage": stages,
    }


def stats_command(arguments, repo):
    """Read-only delivery statistics; never writes anything."""
    repo = Path(repo).resolve()
    if arguments.packages is not None:
        folders = [resolve_set_item(repo, item)[1] for item in (arguments.packages.split(",")) if item]
    else:
        folders = [folder for folder in sorted((repo / "spec").glob("*")) if (folder / "deliveries").is_dir()]
    if not folders:
        raise ProtocolError(EXIT_USAGE, "usage", "No delivery packages with run records under spec/")
    per_package, hours = [], []
    aggregate = {
        "deliveries": 0, "human_stops": 0, "repair_loops": 0,
        "repaired_packages": 0, "accepted": 0, "auto_accepts": 0, "post_hoc_rejections": 0,
        "findings_by_stage": {}, "unparsed": 0,
    }
    for folder in folders:
        records = []
        for record_path in [folder / "DELIVERY-RUN.json"] + sorted((folder / "deliveries").glob("*/DELIVERY-RUN.json")):
            if not record_path.is_file() or record_path.is_symlink():
                continue
            try:
                records.append(json.loads(read_limited(record_path, MAX_RECORD_BYTES)))
            except (OSError, ValueError, RecursionError):
                aggregate["unparsed"] += 1
        label = folder.relative_to(repo).as_posix() if repo in folder.parents else folder.name
        for record in records:
            if not isinstance(record, dict):
                continue
            try:
                per_package.append(package_stats(record, label))
            except (ProtocolError, AttributeError, TypeError, ValueError):
                # A structurally broken record is unparsed, never a crash of the whole aggregate.
                aggregate["unparsed"] += 1
    for row in per_package:
        aggregate["deliveries"] += 1
        for kind in HUMAN_STOP_KINDS:
            if isinstance(row["human_stops"][kind], int):
                aggregate["human_stops"] += row["human_stops"][kind]
        if row["plan_to_acceptance_hours"] is not None:
            hours.append(row["plan_to_acceptance_hours"])
        if row["repairs"] is not None:
            aggregate["repair_loops"] += row["repairs"]
        if row["repaired"] == 1:
            aggregate["repaired_packages"] += 1
        if row["accepted"]:
            aggregate["accepted"] += 1
        if row["auto_accept"]:
            aggregate["auto_accepts"] += 1
        aggregate["post_hoc_rejections"] += row["post_hoc_rejections"]
        for stage, count in row["findings_by_stage"].items():
            aggregate["findings_by_stage"][stage] = aggregate["findings_by_stage"].get(stage, 0) + count
    names = sorted({row["package"] for row in per_package})

    def mean(values):
        return round(sum(values) / len(values), 2) if values else None

    return {
        "read_only": True,
        "scope": "packages" if arguments.packages is not None else "spec",
        "packages": names,
        "per_package": per_package,
        "aggregate": dict(aggregate,
            human_stops_per_package=round(aggregate["human_stops"] / aggregate["deliveries"], 2) if aggregate["deliveries"] else None,
            repair_rate=round(aggregate["repaired_packages"] / aggregate["deliveries"], 2) if aggregate["deliveries"] else None,
            auto_accept_rate=round(aggregate["auto_accepts"] / aggregate["accepted"], 2) if aggregate["accepted"] else None,
            post_hoc_rejection_rate=(round(aggregate["post_hoc_rejections"] / aggregate["auto_accepts"], 2)
                                     if aggregate["auto_accepts"] else None),
            plan_to_acceptance_hours={
                "mean": mean(hours), "min": min(hours) if hours else None,
                "max": max(hours) if hours else None, "available": len(hours),
            },
        ),
    }


def next_queue_command(arguments, repo):
    repo_root = Path(repo).resolve()
    if arguments.package:
        raise ProtocolError(EXIT_USAGE, "usage", "Use either --queue or --package, not both")
    source = "unchecked"
    entries, awaiting = [], []

    def stop_entry(stop, status, reason):
        entry = {**stop, "status": status or "unknown", "action": "inspect", "actor": "human", "reason": reason}
        entries.append(entry)
        return {"action": "inspect", "actor": "human", **entry, "awaiting_acceptance": awaiting,
                "queue": entries, "capability_source": source}

    for item in comma_items(arguments.queue, "--queue"):
        _, package_dir = resolve_set_item(repo, item)
        stop = {"package": package_name(repo_root, package_dir), "delivery_id": package_dir.name}
        status = None
        try:
            record = read_record(package_dir / "DELIVERY-RUN.json")
            status = record["delivery_status"] if record else "planned"
            if not (package_dir / "PLAN.md").is_file():
                raise invalid("plan_missing", "PLAN.md is missing")
            plan_text = read_limited(package_dir / "PLAN.md", MAX_PLAN_BYTES)
            plan = parse_plan(plan_text)
            if record is not None and status == "planned" and plan["sequenced_after"]:
                statuses = prerequisite_statuses(str(repo_root), plan)
                open_names = sorted(name for name, state in statuses.items() if state != "accepted")
                if open_names:
                    entries.append({**stop, "status": status, "action": "await-prerequisite",
                                    "actor": "coordinator", "waiting": True, "prerequisites": statuses,
                                    "reason": "A prerequisite must be accepted before delivery starts: "
                                              + ", ".join(open_names)})
                    continue
            payload = package_next(arguments, repo_root, package_dir, plan_text, plan, record)
        except ProtocolError as error:
            return stop_entry(stop, status, f"[{error.error}] {error.message}")
        source = payload.get("capability_source", source)
        entry = {**stop, **payload}
        if entry["action"] == "done" or entry.get("status") == "awaiting-acceptance":
            if entry.get("status") == "awaiting-acceptance":
                awaiting.append(entry)
            entries.append(entry)
            continue
        entries.append(entry)
        if entry["actor"] == "human":
            return {"action": entry["action"], **entry, "awaiting_acceptance": awaiting,
                    "queue": entries, "capability_source": source}
    if awaiting:
        return {"action": "consolidate-acceptance", "actor": "coordinator", "awaiting_acceptance": awaiting,
                "queue": entries, "capability_source": source}
    actionable = [entry for entry in entries
                  if entry.get("actor") not in ("human", "none") and not entry.get("waiting")]
    if actionable:
        return {**actionable[0], "awaiting_acceptance": awaiting, "queue": entries, "capability_source": source}
    blocked = [entry for entry in entries if entry.get("waiting")]
    if blocked:
        return {"action": "blocked-prerequisites", "actor": "human", "waiting": blocked,
                "queue": entries, "awaiting_acceptance": awaiting, "capability_source": source}
    return {"action": "done", "actor": "none", "queue": entries, "awaiting_acceptance": awaiting,
            "capability_source": source}


def plan_set_gate_check(repo, workflow, package_dir):
    def gate_check(parsed, text):
        tech_text = read_tech_text(repo) if parsed["lane"] == "fast" else None
        check_plan_gates(package_dir.parent.parent, workflow, parsed, text, tech_text)
        if parsed["lane"] != "fast":
            blocking = [item for item in check_plan(text, tech_text) if item["severity"] in BLOCKING_SEVERITIES]
            if blocking:
                raise invalid("plan_blocking", "Plan set refused: " + "; ".join(
                    f"[{item['rule']}] {item['message']}" for item in blocking))
    return gate_check


def approve_set_command(arguments, repo):
    repo_root = Path(repo).resolve()
    if arguments.package:
        raise ProtocolError(EXIT_USAGE, "usage", "Use either --set or --package, not both")
    if not arguments.by or not_a_human(arguments.by):
        raise invalid("human_required", "Approval needs a named human")
    if arguments.set_id and not TOKEN_RE.match(arguments.set_id):
        raise ProtocolError(EXIT_USAGE, "usage", "--set-id must be a simple name")
    items = comma_items(arguments.set_items, "--set")
    resolved = [resolve_set_item(repo, item) for item in items]
    seen = set()
    for _, package_dir in resolved:
        identity = package_name(repo_root, package_dir)
        if identity in seen:
            raise ProtocolError(EXIT_USAGE, "usage", f"{identity} appears twice in the set")
        seen.add(identity)
    selected = load_workflow(arguments.workflow)
    seen_plans = {}
    for _, package_dir in resolved:
        rel = package_name(repo_root, package_dir)
        plan_path = package_dir / "PLAN.md"
        if not plan_path.is_file():
            seen_plans[rel] = invalid("plan_missing", f"{rel}: PLAN.md is missing")
            continue
        try:
            stored = read_record(package_dir / "DELIVERY-RUN.json")
            if stored is not None and not isinstance(stored, dict):
                raise invalid("invalid_record", "Record must be a JSON object")
            if stored is not None and is_legacy_record(stored):
                raise invalid(
                    "legacy_record",
                    f"Legacy schema {stored['schema_version']} record is read-only history; "
                    "migrate an open package with sdp-migrate",
                )
            if stored is not None:
                problems = validate_structure(stored)
                if problems:
                    raise invalid("record_invalid", "; ".join(problems))
                if stored.get("delivery_status") != "planned":
                    raise invalid("invalid_transition",
                                  f"A plan can only be approved while the package is planned; this one is "
                                  f"{stored.get('delivery_status')}")
            current = read_limited(plan_path, MAX_PLAN_BYTES)
            parsed = parse_plan(current)
            tech_text = read_tech_text(repo) if parsed["lane"] == "fast" else None
            check_plan_gates(package_dir.parent.parent, selected, parsed, current, tech_text)
            if parsed["lane"] != "fast":
                blocking = [item for item in check_plan(current, tech_text) if item["severity"] in BLOCKING_SEVERITIES]
                if blocking:
                    raise invalid(
                        "plan_blocking",
                        "; ".join(f"[{item['rule']}] {item['message']}" for item in blocking))
        except ProtocolError as error:
            seen_plans[rel] = ProtocolError(error.code, error.error, f"{rel}: {error.message}")
            continue
        seen_plans[rel] = parsed["fingerprint"]
    failures = [(rel, item) for rel, item in seen_plans.items() if isinstance(item, ProtocolError)]
    if failures:
        raise invalid("set_refused", "Plan set refused; nothing was approved: " + "; ".join(
            f"{rel}: [{item.error}] {item.message}" for rel, item in failures))
    policy = {
        "profile_floor": arguments.profile_floor,
        "epic_security_policy": arguments.epic_security_policy,
        "mandatory_stages": sorted(set(arguments.mandatory_stage)),
    }

    def make_record_for(package_dir):
        def make_record():
            record = new_record(package_dir.name, arguments.workflow, arguments.profile, policy)
            if arguments.set_id:
                record["set_id"] = arguments.set_id
            return record
        return make_record

    approved = []
    fingerprints = {}
    for item in items:
        _, package_dir = resolve_set_item(repo, item)
        rel = package_name(repo_root, package_dir)
        extra = {"set_id": arguments.set_id} if arguments.set_id else None
        stored = read_record(package_dir / "DELIVERY-RUN.json")
        try:
            updated = approve_plan(
                package_dir / "DELIVERY-RUN.json", package_dir / "PLAN.md",
                stored["state_revision"] if stored else None,
                make_record_for(package_dir), arguments.by, seen_plans[rel],
                plan_set_gate_check(repo, selected, package_dir), extra=extra)
        except ProtocolError as error:
            raise ProtocolError(error.code, error.error, f"{rel}: {error.message}")
        approved.append(rel)
        fingerprints[rel] = updated["plan"]["fingerprint"]
    result = {"approved": approved, "plans": fingerprints}
    if arguments.set_id:
        result["set_id"] = arguments.set_id
    return result


def brief_entry(repo, package_dir, record, plan_text):
    plan = parse_plan(plan_text)
    fingerprint = record["candidate"]["fingerprint"]
    front, body = split_plan(plan_text)
    sections = _plan_sections(body.split("\n"), text_line_offset(plan_text, body))
    outcome_section = _find_section(sections, "outcome")
    outcome = ""
    if outcome_section:
        block = _labelled_block(outcome_section["lines"], lambda title: title == "outcome")
        outcome = block["value"] if block else " ".join(
            line.strip() for _, line in outcome_section["lines"] if line.strip())
    results = [item for item in record["stage_results"] if item["candidate_fingerprint"] == fingerprint]
    facts_now = facts(repo, package_dir, record)
    return {
        "package": package_name(repo, package_dir),
        "delivery_id": package_dir.name,
        "outcome": outcome,
        "stages": [{"stage": item["stage"], "verdict": item["verdict"]} for item in results],
        "findings": [finding for item in results for finding in item.get("findings", [])],
        "checks": [check for item in results for check in item.get("checks", [])],
        "changed_paths": record["candidate"]["changed_paths"],
        "candidate_fingerprint": fingerprint,
        "stale": facts_now["fingerprint"] != fingerprint,
        "capability_source": record["capability_source"],
        "state_revision": record["state_revision"],
        "decision": record["acceptance"]["decision"],
        "decide": "accept | reject | correct: <text> (per package)",
        "record_with": [
            f"--package {package_name(repo, package_dir)} transition --to accepted "
            f"--decided-by <human> --expected-revision {record['state_revision']}",
            f"--package {package_name(repo, package_dir)} transition --to rejected "
            f"--decided-by <human> --expected-revision {record['state_revision']}",
        ],
    }


def text_line_offset(plan_text, body):
    return plan_text[:len(plan_text) - len(body)].count("\n") + 1


def acceptance_brief_command(arguments, repo):
    repo_root = Path(repo).resolve()
    if arguments.package:
        raise ProtocolError(EXIT_USAGE, "usage", "Use either --queue or --package, not both")
    entries, blocked = [], []

    def stop_entry(rel, status, reason):
        return {"package": rel, "delivery_id": rel.rsplit("/", 1)[-1], "status": status,
                "action": "inspect", "actor": "human", "reason": reason}

    for item in comma_items(arguments.queue, "--queue"):
        _, package_dir = resolve_set_item(repo, item)
        rel = package_name(repo_root, package_dir)
        record = read_record(package_dir / "DELIVERY-RUN.json")
        if record is not None and not isinstance(record, dict):
            blocked.append(stop_entry(rel, "unknown", "[invalid_record] Record must be a JSON object"))
            continue
        status = record.get("delivery_status") if record else "planned"
        if is_legacy_record(record):
            blocked.append(stop_entry(
                rel, status,
                f"[legacy_record] The run record is schema {record.get('schema_version')} (read-only history); "
                "convert an open package with sdp-migrate"))
            continue
        if status != "awaiting-acceptance":
            if entries or blocked:
                blocked.append({"package": rel, "status": status})
            continue
        problems = validate_structure(record)
        if problems:
            blocked.append(stop_entry(rel, status, "[record_invalid] " + "; ".join(problems)))
            continue
        candidate = record.get("candidate")
        if not isinstance(candidate, dict) or not FINGERPRINT_RE.match(str(candidate.get("fingerprint", ""))):
            blocked.append(stop_entry(rel, status,
                                      "[record_invalid] The awaiting record has no candidate fingerprint to brief"))
            continue
        if not (package_dir / "PLAN.md").is_file():
            raise invalid("plan_missing", f"{rel}: PLAN.md is missing")
        plan_text = read_limited(package_dir / "PLAN.md", MAX_PLAN_BYTES)
        entries.append(brief_entry(repo_root, package_dir, record, plan_text))
    if not entries and not blocked:
        raise invalid("nothing_to_brief", "No package in the queue is awaiting acceptance")
    return {
        "awaiting_acceptance": entries, "skipped": blocked,
        "decide": "accept | reject | correct: <text> (per package)",
    }


def bundle_items(arguments, repo):
    if arguments.path:
        raise ProtocolError(EXIT_USAGE, "usage", "Use either --bundle or --path, not both")
    items = comma_items(arguments.bundle, "--bundle")
    folder = slug_dir(repo, arguments.slug)
    expanded, errors = [], []
    for item in items:
        if item == "EPIC-*":
            match = sorted(path.name for path in folder.glob("EPIC-*.md"))
            if match:
                expanded.extend(match)
            else:
                errors.append(f"EPIC-*: no EPIC-*.md under spec/{arguments.slug}")
            continue
        if item in ("PRD", "BACKLOG", "DESIGN"):
            expanded.append(f"{item}.md")
        elif item.endswith(".md"):
            errors.append(f"{item}: bundle items are PRD, BACKLOG, DESIGN, or EPIC-*")
        else:
            errors.append(f"{item}: bundle items are PRD, BACKLOG, DESIGN, or EPIC-*")
    if len(expanded) != len(set(expanded)):
        raise ProtocolError(EXIT_USAGE, "usage", "The bundle lists an artifact twice")
    return folder, expanded, errors


def approve_bundle_command(arguments, repo):
    repo_root = Path(repo).resolve()
    if not arguments.by or not_a_human(arguments.by):
        raise invalid("human_required", "Approval needs a named human")
    folder, expanded, errors = bundle_items(arguments, repo)
    expected = arguments.expect_fingerprint.split(",") if arguments.expect_fingerprint else None
    if expected and len(expected) != len(expanded):
        raise ProtocolError(
            EXIT_USAGE, "usage",
            f"--expect-fingerprint needs one fingerprint per approved artifact ({', '.join(expanded) or 'none'})")
    expected_map = dict(zip(expanded, expected)) if expected else {}
    errors = list(errors)
    texts = {}
    for name in expanded:
        try:
            text = read_limited(folder / name, MAX_PLAN_BYTES)
        except (ProtocolError, OSError) as error:
            errors.append(f"{name}: {getattr(error, 'message', None) or 'artifact is missing'}")
            continue
        front, body = split_plan(text)
        meta = parse_frontmatter(front)
        if name in expected_map and plan_fingerprint(meta, body) != expected_map[name]:
            errors.append(f"{name}: the artifact changed since the human reviewed it; show it again")
            continue
        if not body.strip() or weak_statement(body.strip()):
            errors.append(f"{name}: the artifact is a placeholder; a named human approves real content")
            continue
        texts[name] = plan_fingerprint(meta, body)
    if errors:
        raise invalid("bundle_refused", "Artifact bundle refused; nothing was approved: " + "; ".join(errors))
    active = {pid: status for pid, (status, _, _) in package_statuses(folder).items() if status in ACTIVE_STATUSES}
    if active:
        raise invalid("delivery_in_progress", "Shared specs are read-only during delivery; open packages: "
                                             + ", ".join(sorted(active)))
    approved = []
    for name in expanded:
        relative = f"spec/{arguments.slug}/{name}"
        try:
            with exclusive_lock(folder / name):
                text = read_limited(folder / name, MAX_PLAN_BYTES)
                front, body = split_plan(text)
                meta = parse_frontmatter(front)
                if name in expected_map and plan_fingerprint(meta, body) != expected_map[name]:
                    raise invalid("artifact_changed",
                                  "The artifact changed since the human reviewed it; show it again")
                edited = set_frontmatter(text, {"status": "approved", "approved_by": arguments.by,
                                                "approved_at": now()})
                write_atomic_text(folder / name, edited)
            approved.append(relative)
        except ProtocolError as error:
            raise ProtocolError(error.code, error.error, f"{name}: {error.message}")
    return {"approved": approved, "bundle": expanded, "fingerprints": texts}


def run(arguments):
    command = arguments.command
    if command == "feature-next":
        return feature_next(arguments.repo, arguments.slug, load_workflow(arguments.workflow))
    if command == "approve-artifact" and getattr(arguments, "bundle", None):
        return approve_bundle_command(arguments, arguments.repo)
    if command == "approve-artifact" and getattr(arguments, "path", None):
        return approve_artifact(arguments.repo, arguments.path, arguments.by, arguments.expect_fingerprint)
    if command == "approve-artifact":
        raise ProtocolError(
            EXIT_USAGE, "usage", "Use either --path or --bundle, not both or neither")
    if command == "policy":
        return {"policy": Delegation(arguments.repo).summary()}
    if command == "digest":
        return digest_command(arguments)
    if command == "approve" and getattr(arguments, "set_items", None):
        return approve_set_command(arguments, arguments.repo)
    if command == "next" and getattr(arguments, "queue", None):
        return next_queue_command(arguments, arguments.repo)
    if command == "stats":
        return stats_command(arguments, arguments.repo)
    if command == "acceptance-brief":
        return acceptance_brief_command(arguments, arguments.repo)
    if not arguments.package:
        raise ProtocolError(EXIT_USAGE, "usage", "--package is required for this command")
    repo, package_dir = resolve_package(arguments.repo, arguments.package)
    plan_path, record_path = package_dir / "PLAN.md", package_dir / "DELIVERY-RUN.json"
    if command != "check-plan":
        legacy = read_record(record_path)
        if legacy is not None and is_legacy_record(legacy):
            return legacy_command(command, legacy)
    if not plan_path.is_file():
        raise ProtocolError(EXIT_USAGE, "plan_missing", "PLAN.md is missing")
    if command == "check-plan":
        return check_plan_command(repo, plan_path, arguments.tech)
    plan_text = read_limited(plan_path, MAX_PLAN_BYTES)
    plan = parse_plan(plan_text)
    record = read_record(record_path)
    policy_source = Delegation(repo).view

    if command in ("validate", "inspect"):
        if record is None:
            return {"status": "planned", "valid": True, "errors": [], "warnings": []}
        fingerprint = None
        if record["delivery_status"] == "awaiting-acceptance":
            fingerprint = facts(repo, package_dir, record)["fingerprint"]
        errors = validate_record(record, plan, fingerprint, policy_source)
        summary = {
            "status": record["delivery_status"], "valid": not errors, "errors": errors,
            "state_revision": record["state_revision"],
            "rejected_candidates": record["rejected_candidates"],
            "capability_source": record["capability_source"],
        }
        if errors:
            raise ProtocolError(EXIT_INVALID, "invalid_record", "; ".join(errors))
        if command == "inspect" and record["candidate"]:
            fp = record["candidate"]["fingerprint"]
            summary["required_stages"] = sorted(required_stages(record, fp))
            summary["unsatisfied"] = unsatisfied_stages(record, fp)
        summary["warnings"] = record_size_warnings(record, package_dir)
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
        candidate = facts(repo, package_dir, record) if record and record["candidate"] else None
        delegation = Delegation(
            repo, package_dir, workflow, plan_text, read_tech_text(repo),
            candidate["changed_paths"] if candidate else None,
        )
        fingerprint = candidate["fingerprint"] if candidate else None
        return {**next_action(workflow, record, plan, fingerprint, capabilities, delegation), "capability_source": source}

    if command == "delegate":
        return delegate_command(arguments, repo, package_dir, plan_text, plan, record)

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

        policy_applied = {}

        def gate_check(parsed, text):
            tech_text = read_tech_text(repo) if parsed["lane"] == "fast" else None
            policy_applied["fast_without_tech"] = parsed["lane"] == "fast" and tech_text is None
            check_plan_gates(package_dir.parent.parent, selected, parsed, text, tech_text)

        approve_plan(
            record_path, plan_path, arguments.expected_revision if record else None,
            make_record, arguments.by, arguments.expect_plan_fingerprint, gate_check,
        )
        result = {"status": "planned", "approved": True}
        if policy_applied.get("fast_without_tech"):
            result["notes"] = ["Fast lane approved without a path policy: .github/TECH.md is absent, so no protected or security trigger paths were checked"]
        return result

    if record is None:
        raise invalid("plan_unapproved", "No run record; approve the plan first")

    def locked_facts(stored):
        return facts(repo, package_dir, stored)

    if command == "raise-profile":
        def raise_profile(stored, _plan):
            status = stored["delivery_status"]
            if status in TERMINAL:
                raise invalid("terminal_state", f"{status} is final")
            if status == "awaiting-acceptance":
                raise invalid("invalid_transition", "Request changes first: the higher profile needs assurance that has not run")
            if PROFILES.index(arguments.to) < PROFILES.index(stored["profile"]):
                raise invalid("profile_lowering", "A profile can be raised, never lowered")
            if arguments.to == stored["profile"]:
                return stored
            updated = json.loads(json.dumps(stored))
            updated["profile"] = arguments.to
            return updated

        updated = update_record(record_path, raise_profile, arguments.expected_revision, plan_path, policy_source)
        return {"status": updated["delivery_status"], "profile": updated["profile"],
                "state_revision": updated["state_revision"]}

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
                "policy_source": policy_source,
            }
            return transition(stored, arguments.to, context)

        updated = update_record(record_path, move, arguments.expected_revision, plan_path, policy_source)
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
            arguments.expected_revision, plan_path, policy_source,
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

        updated = update_record(record_path, dispose, arguments.expected_revision, plan_path, policy_source)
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
