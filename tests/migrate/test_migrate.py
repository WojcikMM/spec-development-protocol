"""Tests for the legacy migration tool. Each scenario is built as a legacy project on disk."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".apm/skills/sdp-migrate/scripts/migrate.py"
spec = importlib.util.spec_from_file_location("sdp_migrate", SCRIPT)
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)
migrate.core = migrate.load_core()
core = migrate.core

PLAN = "---\nstatus: approved\napproved_by: Ada Lovelace\napproved_at: 2026-01-01\n---\n# Plan\n\nBody text.\n"
LIGHT_PLAN = PLAN.replace("---\n# Plan", "gates: lightweight\nbasis: relies on the existing contract and design\n---\n# Plan")
RESTART = ("--status-map", "f-DP-1=planned")
SDP = ROOT / ".apm/skills/sdp-core/scripts/sdp.py"


def have_tag(tag):
    done = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"], capture_output=True)
    return done.returncode == 0


def legacy_record(status="accepted", delivery_id="f-DP-1", audits=(), decided_by="Ada Lovelace", version=3):
    record = {
        "schema_version": version, "run_id": "run-1", "delivery_id": delivery_id, "profile": "Balanced",
        "current_stage": "closed", "completed_stages": ["developer"], "changed_paths": ["src/app.py"],
        "stage_results": [{"stage": "developer", "result": "pass"}], "autonomous_rejection_count": 0,
        "pending_audit": list(audits),
        "acceptance": {"decision": status if status in ("accepted", "rejected") else "pending", "decided_by": decided_by,
                       "decided_at": "2026-01-02T00:00:00Z", "feedback": "ok"},
        "compliance": None,
    }
    if version == 3:
        record.update({"delivery_status": status, "branch": None})
    if status == "planned":
        record.update({"current_stage": "planning", "completed_stages": [], "changed_paths": [], "stage_results": []})
    return record


def tree(root):
    snapshot = {}
    for path in sorted(Path(root).rglob("*")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(".git/") or relative == ".git" or relative.startswith(".sdp-backup"):
            continue
        snapshot[relative] = None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / ".git").mkdir(parents=True)

    def write(self, relative, content):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            content = json.dumps(content, indent=2)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        return path

    def package_054(self, slug="f", package="f-DP-1", status="accepted", audits=(), plan=LIGHT_PLAN, decided_by="Ada Lovelace"):
        base = f"spec/{slug}/deliveries/{package}"
        self.write(f"{base}/PLAN.md", plan)
        self.write(f"{base}/DELIVERY-RUN.json", legacy_record(status, package, audits, decided_by))
        self.write(f"{base}/HISTORY.md", "# History\n\nOriginal entry.\n")
        self.write(f"spec/{slug}/PRD.md", "---\nstatus: approved\n---\nprd\n")
        self.write("spec/ACTIVE.md", f"---\nslug: {slug}\ntitle: Feature\ncurrent_gate: 6\ncurrent_delivery: {package}\n---\n")
        return base

    def project_053(self, slug="f", status="accepted", audits=("epic-audit",), body="Remember: the vendor call is flaky.\n"):
        active = (f"---\nslug: {slug}\ntitle: Feature\ncurrent_gate: 6\ncurrent_delivery: n/a\nfeature_status: in-progress\n"
                  + (f"delivery_status: {status}\n" if status else "") + f"pending_audit: [{', '.join(audits)}]\n---\n{body}")
        self.write("spec/ACTIVE.md", active)
        self.write(f"spec/{slug}/PLAN.md", PLAN)
        self.write(f"spec/{slug}/DELIVERY-RUN.json", legacy_record(status or "accepted", delivery_id="<delivery-id>", version=2))
        self.write(f"spec/{slug}/HISTORY.md", "# History\n\nOld.\n")
        self.write(f"spec/{slug}/PRD.md", "---\nstatus: approved\n---\nprd\n")

    def run_tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = migrate.main(["--repo", str(self.repo), *args])
        return code, json.loads(out.getvalue())

    def record(self, relative):
        return json.loads((self.repo / relative).read_text(encoding="utf-8"))

    def validator(self, base, *args):
        done = subprocess.run([sys.executable, "-B", str(SDP), "--repo", str(self.repo), "--package", base, "--json", *args],
                              capture_output=True, text=True)
        return done.returncode, json.loads(done.stdout)

    def next_action(self, base):
        return self.validator(base, "next")[1]


class AcceptedAndOpenPackageTests(Project):
    def test_preview_changes_nothing(self):
        self.package_054(status="planned")
        before = tree(self.repo)
        code, report = self.run_tool("preview")
        self.assertEqual(0, code, report)
        self.assertEqual("legacy", report["layout"])
        self.assertEqual(before, tree(self.repo))
        self.assertFalse((self.repo / ".sdp-backup").exists())

    def test_terminal_schema_3_records_are_history_and_never_rewritten(self):
        for status in ("accepted", "rejected"):
            with self.subTest(status=status):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                base = self.package_054(status=status)
                before = tree(self.repo)
                code, report = self.run_tool("apply")
                self.assertEqual(0, code, report)
                self.assertEqual("current", report["layout"])
                self.assertEqual([], report["operations"])
                self.assertEqual([{"id": "f-DP-1", "from": base, "to": base, "source_schema": 3, "status": status,
                                   "becomes": status, "kept_as_history": True}], report["packages"])
                self.assertEqual(before, tree(self.repo))
                self.assertEqual(3, self.record(f"{base}/DELIVERY-RUN.json")["schema_version"])

    def test_open_package_restarts_as_planned_only_when_a_human_maps_it_and_its_approval_is_voided(self):
        base = self.package_054(status="delivering", audits=("epic-1-audit",))
        code, report = self.run_tool("apply", *RESTART)
        self.assertEqual(0, code, report)
        record = self.record(f"{base}/DELIVERY-RUN.json")
        self.assertEqual("planned", record["delivery_status"])
        self.assertIsNone(record["plan"])
        self.assertEqual(["epic-1-audit"], record["pending_audit"])
        self.assertTrue((self.repo / base / "DELIVERY-RUN.legacy.json").is_file())
        plan = (self.repo / base / "PLAN.md").read_text()
        self.assertIn("status: draft", plan)
        self.assertIn("approved_by: pending", plan)
        self.assertIn("Body text.", plan)
        history = (self.repo / base / "HISTORY.md").read_text()
        self.assertIn("Original entry.", history)
        self.assertIn("voided", history)
        self.assertIn("Ada Lovelace", history)

    def test_restarted_package_waits_for_a_fresh_human_approval(self):
        base = self.package_054(status="delivering")
        self.run_tool("apply", *RESTART)
        payload = self.next_action(base)
        self.assertEqual(("await-plan-approval", "human"), (payload["action"], payload["actor"]), payload)

    def test_open_statuses_that_do_not_map_cleanly_are_refused_naming_the_field(self):
        for status in ("delivering", "blocked", "changes-requested"):
            with self.subTest(status=status):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                self.package_054(status=status)
                before = tree(self.repo)
                code, report = self.run_tool("apply")
                self.assertEqual(1, code, report)
                message = report["ambiguities"][0]["message"]
                self.assertIn("delivery_status", message)
                self.assertIn("--status-map f-DP-1=planned", message)
                self.assertEqual(before, tree(self.repo))
                code, report = self.run_tool("apply", *RESTART)
                self.assertEqual(0, code, report)
                self.assertEqual("planned", self.record("spec/f/deliveries/f-DP-1/DELIVERY-RUN.json")["delivery_status"])

    def test_rejected_package_is_left_as_it_is(self):
        base = self.package_054(status="rejected")
        original = (self.repo / base / "DELIVERY-RUN.json").read_bytes()
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual(original, (self.repo / base / "DELIVERY-RUN.json").read_bytes())

    def test_a_nested_plan_without_a_run_record_keeps_its_approval(self):
        base = "spec/f/deliveries/f-DP-2"
        self.write(f"{base}/PLAN.md", PLAN)
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual([], report["operations"])
        self.assertEqual(before, tree(self.repo))

    def test_second_run_is_a_no_op_and_current_layout_is_recognized(self):
        self.package_054(status="planned")
        self.run_tool("apply")
        after_first = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual("current", report["layout"])
        self.assertEqual([], report["operations"])
        self.assertEqual(after_first, tree(self.repo))

    def test_shared_specs_and_unrelated_files_are_untouched(self):
        self.package_054(status="planned")
        self.write("src/app.py", "print('x')\n")
        self.write(".github/TECH.md", "# mine\n")
        before = tree(self.repo)
        self.run_tool("apply")
        after = tree(self.repo)
        for path in ("spec/f/PRD.md", "src/app.py", ".github/TECH.md"):
            self.assertEqual(before[path], after[path], path)


class FlatLayout053Tests(Project):
    def test_feature_level_package_moves_into_deliveries_and_active_becomes_a_pointer(self):
        self.project_053()
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertFalse((self.repo / "spec/f/PLAN.md").exists())
        self.assertFalse((self.repo / "spec/f/DELIVERY-RUN.json").exists())
        target = "spec/f/deliveries/f-DP-1"
        record = self.record(f"{target}/DELIVERY-RUN.json")
        self.assertEqual(("accepted", 2), (record["delivery_status"], record["migrated_from"]["schema_version"]))
        self.assertEqual(["epic-audit"], record["pending_audit"])
        active = (self.repo / "spec/ACTIVE.md").read_text()
        self.assertNotIn("feature_status", active)
        self.assertNotIn("pending_audit", active)
        self.assertIn("current_delivery: f-DP-1", active)
        history = (self.repo / target / "HISTORY.md").read_text()
        self.assertIn("Old.", history)
        self.assertIn("vendor call is flaky", history)
        self.assertTrue((self.repo / target / "DELIVERY-RUN.legacy.json").is_file())

    def test_ambiguous_status_blocks_until_a_human_maps_it(self):
        self.project_053(status=None)
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(1, code)
        self.assertTrue(report["ambiguities"])
        self.assertIn("--status-map", report["ambiguities"][0]["message"])
        self.assertEqual(before, tree(self.repo))
        code, report = self.run_tool("apply", "--status-map", "f=accepted")
        self.assertEqual(0, code, report)

    def test_status_map_rejects_unknown_values(self):
        self.project_053(status=None)
        code, report = self.run_tool("apply", "--status-map", "f=done")
        self.assertEqual(2, code)
        self.assertEqual("usage", report["error"])

    def test_not_planned_becomes_planned(self):
        self.project_053(status="not-planned")
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual("planned", self.record("spec/f/deliveries/f-DP-1/DELIVERY-RUN.json")["delivery_status"])


class RefusalTests(Project):
    def test_release_before_053_is_unsupported_with_an_upgrade_path(self):
        self.write("spec/ACTIVE.md", "---\nslug: f\ntitle: T\ncurrent_gate: 3\ncurrent_story: US-1\nstatus: in-progress\n---\n")
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(1, code)
        self.assertEqual("unsupported_legacy_version", report["blockers"][0]["error"])
        self.assertIn("0.5.3", report["blockers"][0]["message"])
        self.assertEqual(before, tree(self.repo))

    def test_unknown_newer_schema_stops(self):
        base = self.package_054()
        record = legacy_record()
        record["schema_version"] = 9
        self.write(f"{base}/DELIVERY-RUN.json", record)
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(1, code)
        self.assertEqual("unknown_newer_schema", report["blockers"][0]["error"])
        self.assertEqual(before, tree(self.repo))

    def test_accepted_without_a_recorded_human_is_never_carried_over(self):
        for who in (None, "TBD", "sdp.orchestrator"):
            with self.subTest(who=who):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                base = self.package_054(decided_by=who)
                record = legacy_record(decided_by=who)
                self.write(f"{base}/DELIVERY-RUN.json", record)
                before = tree(self.repo)
                code, report = self.run_tool("apply")
                self.assertEqual(1, code, report)
                self.assertIn("without a recorded human decision", report["ambiguities"][0]["message"])
                self.assertEqual(before, tree(self.repo))

    def test_unreadable_record_blocks(self):
        base = self.package_054()
        self.write(f"{base}/DELIVERY-RUN.json", "{not json")
        code, report = self.run_tool("apply")
        self.assertEqual(1, code)
        self.assertEqual("record_unreadable", report["blockers"][0]["error"])

    def test_existing_legacy_evidence_is_never_overwritten(self):
        for status, name, args in (("planned", "DELIVERY-RUN.json.bak", ()), ("delivering", "DELIVERY-RUN.legacy.json", RESTART)):
            with self.subTest(name=name):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                base = self.package_054(status=status)
                self.write(f"{base}/{name}", "precious")
                before = tree(self.repo)
                code, report = self.run_tool("apply", *args)
                self.assertEqual(1, code)
                self.assertEqual(before, tree(self.repo))
                self.assertEqual("precious", (self.repo / base / name).read_text())

    def test_linked_feature_folder_is_refused(self):
        outside = Path(self.tmp.name) / "outside"
        (outside / "deliveries/p").mkdir(parents=True)
        (outside / "deliveries/p/PLAN.md").write_text(PLAN)
        (self.repo / "spec").mkdir()
        try:
            os.symlink(outside, self.repo / "spec/f", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        code, report = self.run_tool("apply")
        self.assertEqual(1, code)
        self.assertEqual("path_escape", report["blockers"][0]["error"])
        self.assertEqual([(outside / "deliveries/p/PLAN.md").name], [p.name for p in (outside / "deliveries/p").iterdir()])

    def test_missing_repository_is_a_usage_error(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = migrate.main(["--repo", str(Path(self.tmp.name) / "nope"), "preview"])
        self.assertEqual(2, code)


class AtomicityAndRecoveryTests(Project):
    def test_failure_in_the_middle_restores_everything(self):
        self.package_054(status="delivering")
        self.write("spec/ACTIVE.md", "---\nslug: f\ntitle: T\ncurrent_gate: 6\ncurrent_delivery: f-DP-1\nfeature_status: in-progress\n---\nnotes\n")
        before = tree(self.repo)
        original = os.replace
        calls = {"count": 0}

        def failing(source, destination):
            calls["count"] += 1
            if calls["count"] == 3:
                raise OSError("simulated disk failure")
            return original(source, destination)

        with mock.patch.object(os, "replace", failing):
            code, report = self.run_tool("apply", *RESTART)
        self.assertEqual(3, code)
        self.assertIn("everything was restored", report["message"])
        self.assertEqual(before, tree(self.repo))

    def test_validation_failure_restores_everything(self):
        self.package_054(status="planned")
        before = tree(self.repo)
        with mock.patch.object(migrate, "verify_records", return_value=["forced problem"]):
            code, report = self.run_tool("apply")
        self.assertEqual(1, code)
        self.assertEqual("validation_failed", report["error"])
        self.assertEqual(before, tree(self.repo))

    def test_restore_returns_the_exact_original_tree(self):
        self.package_054(status="delivering")
        before = tree(self.repo)
        code, report = self.run_tool("apply", *RESTART)
        self.assertNotEqual(before, tree(self.repo))
        code, restored = self.run_tool("restore", "--backup", report["backup"])
        self.assertEqual(0, code, restored)
        self.assertEqual(before, tree(self.repo))

    def test_restore_leaves_files_changed_after_migration_alone(self):
        base = self.package_054(status="planned")
        code, report = self.run_tool("apply")
        edited = self.repo / base / "DELIVERY-RUN.json"
        edited.write_text(edited.read_text() + "\n")
        code, restored = self.run_tool("restore", "--backup", report["backup"])
        self.assertEqual(3, code)
        self.assertEqual("restore_conflict", restored["error"])
        self.assertIn("DELIVERY-RUN.json", restored["message"])

    def test_interrupted_migration_is_detected_and_blocks_a_new_apply(self):
        self.package_054()
        folder = self.repo / ".sdp-backup/20260101T000000000000Z"
        folder.mkdir(parents=True)
        (folder / "journal.json").write_text(json.dumps({"complete": False, "restored": False, "operations": [], "created_dirs": []}))
        code, status = self.run_tool("status")
        self.assertEqual(1, len(status["incomplete"]))
        code, report = self.run_tool("apply")
        self.assertEqual(3, code)
        self.assertEqual("incomplete_migration", report["error"])
        code, restored = self.run_tool("restore", "--backup", status["incomplete"][0])
        self.assertEqual(0, code, restored)
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)

    def test_restore_rejects_paths_outside_the_backup_area(self):
        for bad in ("../outside", "spec", "."):
            code, report = self.run_tool("restore", "--backup", bad)
            self.assertNotEqual(0, code, bad)

    def test_keyboard_interrupt_during_apply_restores(self):
        self.package_054(status="delivering")
        before = tree(self.repo)
        original = os.replace

        def interrupted(source, destination):
            raise KeyboardInterrupt()

        with mock.patch.object(os, "replace", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.run_tool("apply", *RESTART)
        self.assertEqual(before, tree(self.repo))


class MalformedAndAmbiguousInputTests(Project):
    def assert_refused(self, *args, error=None):
        before = tree(self.repo)
        code, report = self.run_tool(*args)
        self.assertEqual(1, code, report)
        self.assertEqual(before, tree(self.repo))
        if error:
            self.assertEqual(error, (report.get("blockers") or [{}])[0].get("error") or report.get("error"), report)
        return report

    def set_record(self, base, **changes):
        path = self.repo / base / "DELIVERY-RUN.json"
        record = json.loads(path.read_text())
        record.update(changes)
        path.write_text(json.dumps(record))

    def test_nested_package_is_identified_by_its_folder_not_by_a_record_field(self):
        base = self.package_054(status="planned")
        self.set_record(base, delivery_id="other-DP-9")
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual("f-DP-1", self.record(f"{base}/DELIVERY-RUN.json")["delivery_id"])
        self.assertFalse((self.repo / "spec/f/deliveries/other-DP-9").exists())

    def test_packages_with_the_same_record_id_do_not_overwrite_each_other(self):
        first = self.package_054(package="f-DP-1", status="planned")
        second = self.package_054(package="f-DP-2", status="planned")
        self.set_record(first, delivery_id="f-DP-1", run_id="run-first")
        self.set_record(second, delivery_id="f-DP-1", run_id="run-second")
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual("run-first", json.loads((self.repo / first / "DELIVERY-RUN.json.bak").read_text())["run_id"])
        self.assertEqual("run-second", json.loads((self.repo / second / "DELIVERY-RUN.json.bak").read_text())["run_id"])

    def test_pending_audit_of_the_wrong_type_is_refused_without_a_traceback(self):
        for value in (5, True, "abc", {"a": 1}, [1, 2]):
            with self.subTest(value=value):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                base = self.package_054(status="planned")
                self.set_record(base, pending_audit=value)
                report = self.assert_refused("apply")
                self.assertIn("pending_audit", report["ambiguities"][0]["message"])

    def test_plan_status_of_the_wrong_type_is_refused_without_a_traceback(self):
        self.package_054(status="delivering", plan="---\nstatus: [a]\napproved_by: x\napproved_at: y\n---\nbody\n")
        self.assert_refused("apply", *RESTART)

    def test_rejected_without_a_recorded_decision_is_not_carried_over(self):
        base = self.package_054(status="rejected")
        self.set_record(base, acceptance={"decision": "pending", "decided_by": "Ada Lovelace", "decided_at": "2026-01-02T00:00:00Z"})
        report = self.assert_refused("apply")
        self.assertIn("rejected without a recorded human decision", report["ambiguities"][0]["message"])

    def test_status_map_cannot_invent_a_human_decision(self):
        self.package_054(status="delivering")
        report = self.assert_refused("apply", "--status-map", "f-DP-1=rejected")
        self.assertIn("without a recorded human decision", report["ambiguities"][0]["message"])

    def test_unknown_status_map_target_is_reported(self):
        self.package_054()
        report = self.assert_refused("apply", "--status-map", "typo-DP-9=accepted")
        self.assertEqual("unknown_status_map_target", report["blockers"][0]["error"])

    def test_active_notes_without_a_package_to_hold_them_stop_the_migration(self):
        self.package_054()
        self.write("spec/ACTIVE.md", "---\nslug: ghost\ntitle: T\ncurrent_gate: 6\ncurrent_delivery: n/a\nfeature_status: in-progress\n"
                                      "pending_audit: [a-1]\n---\nkeep this note\n")
        report = self.assert_refused("apply")
        self.assertIn("pending_audit or notes", report["ambiguities"][0]["message"])

    def test_text_that_is_not_utf8_is_never_rewritten_lossily(self):
        base = self.package_054(status="planned")
        (self.repo / base / "HISTORY.md").write_bytes(b"# History\n\ncaf\xe9\n")
        self.assert_refused("apply", error="not_utf8")

    def test_restore_accepts_dotted_backup_paths(self):
        self.package_054(status="delivering")
        before = tree(self.repo)
        code, report = self.run_tool("apply", *RESTART)
        code, restored = self.run_tool("restore", "--backup", "./" + report["backup"] + "/")
        self.assertEqual(0, code, restored)
        self.assertEqual(before, tree(self.repo))

    def test_backup_area_that_leaves_the_repository_is_refused(self):
        self.package_054(status="planned")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, self.repo / ".sdp-backup", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(3, code, report)
        self.assertEqual([], list(outside.iterdir()))
        self.assertEqual(before, tree(self.repo))


def awaiting_record(**changes):
    record = {
        "schema_version": 3, "run_id": "f-DP-1-run-1", "delivery_id": "f-DP-1", "delivery_status": "awaiting-acceptance",
        "branch": None, "profile": "Balanced", "current_stage": "acceptance", "completed_stages": ["developer", "reviewer", "qa"],
        "changed_paths": ["src/app.py"],
        "stage_results": [
            {"stage": "developer", "verdict": "pass", "evidence": ["HISTORY.md"], "findings": [], "checks": ["suite green"]},
            {"stage": "reviewer", "verdict": "pass", "evidence": ["HISTORY.md"], "findings": ["Low (open): naming"], "checks": ["review"]},
            {"stage": "security", "verdict": "not_applicable", "reason": "No security boundary changed."},
            {"stage": "qa", "verdict": "pass", "evidence": ["HISTORY.md"], "findings": [], "checks": ["scenarios"]},
        ],
        "autonomous_rejection_count": 0, "pending_audit": [], "acceptance": None, "compliance": None,
    }
    record.update(changes)
    return record


def run_git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class GitProject(Project):
    """A project in a real Git repository, so a candidate can be identified."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.repo / ".git")
        run_git(self.repo, "init", "-q")
        for key, value in (("user.email", "t@example.com"), ("user.name", "Tester"), ("commit.gpgsign", "false")):
            run_git(self.repo, "config", key, value)
        self.write("src/app.py", "v0\n")
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", "init")

    def awaiting_package(self, record=None, plan=LIGHT_PLAN, edit=True):
        base = "spec/f/deliveries/f-DP-1"
        self.write(f"{base}/PLAN.md", plan)
        self.write(f"{base}/DELIVERY-RUN.json", awaiting_record() if record is None else record)
        self.write(f"{base}/HISTORY.md", "# History\n\nOriginal entry.\n")
        self.write("spec/f/PRD.md", "---\nstatus: approved\n---\nprd\n")
        self.write("spec/ACTIVE.md", "---\nslug: f\ntitle: Feature\ncurrent_gate: 5\ncurrent_delivery: f-DP-1\n---\n")
        if edit:
            self.write("src/app.py", "v1\n")
        return base


class OpenSchema3ConversionTests(GitProject):
    def test_awaiting_acceptance_converts_keeps_a_bak_and_can_then_be_accepted_by_a_human(self):
        base = self.awaiting_package()
        original = (self.repo / base / "DELIVERY-RUN.json").read_bytes()
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        record = self.record(f"{base}/DELIVERY-RUN.json")
        self.assertEqual((4, "awaiting-acceptance", "feature"), (record["schema_version"], record["delivery_status"], record["workflow"]))
        self.assertEqual(original, (self.repo / base / "DELIVERY-RUN.json.bak").read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(), record["migrated_from"]["original_sha256"])
        self.assertEqual({"Ada Lovelace"}, {record["plan"]["approval"]["approved_by"]})
        for path in ("src/app.py", "spec/f/PRD.md"):
            self.assertIn(path, record["candidate"]["changed_paths"])
        self.assertTrue([p for p in record["candidate"]["changed_paths"] if p.startswith(".sdp-backup/")])
        self.assertEqual(["developer", "reviewer", "security", "qa"], [r["stage"] for r in record["stage_results"]])
        self.assertEqual({record["candidate"]["fingerprint"]}, {r["candidate_fingerprint"] for r in record["stage_results"]})
        self.assertEqual("not_applicable", record["stage_results"][2]["verdict"])
        self.assertIn("Converted to schema 4", (self.repo / base / "HISTORY.md").read_text())
        self.assertIn("Original entry.", (self.repo / base / "HISTORY.md").read_text())
        code, payload = self.validator(base, "inspect")
        self.assertEqual((0, True, "awaiting-acceptance"), (code, payload["valid"], payload["status"]), payload)
        self.assertEqual("await-human-decision", self.next_action(base)["action"])
        code, payload = self.validator(base, "transition", "--to", "accepted", "--decided-by", "Ada Lovelace", "--expected-revision", "1")
        self.assertEqual((0, "accepted"), (code, payload["status"]), payload)

    def test_the_recorded_work_that_changed_afterwards_is_still_stale(self):
        base = self.awaiting_package()
        self.run_tool("apply")
        self.write("src/app.py", "v2\n")
        code, payload = self.validator(base, "transition", "--to", "accepted", "--decided-by", "Ada Lovelace", "--expected-revision", "1")
        self.assertEqual((1, "evidence_stale"), (code, payload["error"]), payload)

    def test_shape_of_a_record_with_a_ceiling_exception_and_two_rejections(self):
        text = "The ceiling was exceeded once; confirm or object at acceptance."
        base = self.awaiting_package(awaiting_record(ceiling_exception=text, autonomous_rejection_count=2))
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        record = self.record(f"{base}/DELIVERY-RUN.json")
        self.assertEqual(2, record["rejected_candidates"])
        self.assertTrue(any(text in note for note in record["migrated_from"]["notes"]))
        self.assertIn(text, (self.repo / base / "HISTORY.md").read_text())
        self.assertIn("ceiling_exception", (self.repo / base / "DELIVERY-RUN.json.bak").read_text())

    def test_only_the_latest_result_of_each_stage_is_carried_over(self):
        results = [{"stage": "developer", "verdict": "pass"}, {"stage": "reviewer", "verdict": "fail", "findings": ["High: bug"]},
                   {"stage": "developer", "verdict": "pass"}, {"stage": "reviewer", "verdict": "pass"}]
        base = self.awaiting_package(awaiting_record(stage_results=results))
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        record = self.record(f"{base}/DELIVERY-RUN.json")
        self.assertEqual([("developer", "pass"), ("reviewer", "pass")], [(r["stage"], r["verdict"]) for r in record["stage_results"]])
        self.assertTrue(any("2 earlier stage result" in note for note in record["migrated_from"]["notes"]))

    def test_planned_package_binds_its_human_approved_plan_without_asking_again(self):
        base = "spec/f/deliveries/f-DP-1"
        self.write(f"{base}/PLAN.md", LIGHT_PLAN)
        self.write(f"{base}/DELIVERY-RUN.json", awaiting_record(delivery_status="planned", current_stage="planning", completed_stages=[],
                                                                changed_paths=[], stage_results=[]))
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        record = self.record(f"{base}/DELIVERY-RUN.json")
        self.assertEqual(("planned", "Ada Lovelace"), (record["delivery_status"], record["plan"]["approval"]["approved_by"]))
        self.assertTrue((self.repo / base / "DELIVERY-RUN.json.bak").is_file())
        self.assertIn("approved", (self.repo / base / "PLAN.md").read_text())
        self.assertEqual("start-delivery", self.next_action(base)["action"])

    def test_planned_package_with_an_unapproved_plan_still_needs_approval(self):
        base = "spec/f/deliveries/f-DP-1"
        self.write(f"{base}/PLAN.md", PLAN.replace("status: approved", "status: draft").replace("Ada Lovelace", "pending"))
        self.write(f"{base}/DELIVERY-RUN.json", awaiting_record(delivery_status="planned", completed_stages=[], changed_paths=[], stage_results=[]))
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertIsNone(self.record(f"{base}/DELIVERY-RUN.json")["plan"])
        self.assertEqual("await-plan-approval", self.next_action(base)["action"])

    def test_what_cannot_be_mapped_is_refused_naming_the_field_and_nothing_changes(self):
        cases = {
            "mystery": {"record": {"mystery": 1}},
            "stage_results[0].result": {"record": {"stage_results": [{"stage": "developer", "result": "pass"}]}},
            "reviewer": {"record": {"stage_results": [{"stage": "developer", "verdict": "pass"},
                                                      {"stage": "reviewer", "verdict": "fail", "findings": ["High: bug"]}]}},
            "profile": {"record": {"profile": "Compliance"}},
            "changed_paths": {"record": {"changed_paths": ["src/gone.py"]}},
            "current_stage": {"record": {"current_stage": "review"}},
            "acceptance": {"record": {"acceptance": {"decision": "accepted", "decided_by": "Ada Lovelace"}}},
            "PLAN.md": {"plan": LIGHT_PLAN.replace("status: approved", "status: draft")},
        }
        for field, case in cases.items():
            with self.subTest(field=field):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                run_git(self.repo, "checkout", "-q", "--", "src/app.py")
                record = awaiting_record(**case.get("record", {}))
                self.awaiting_package(record, case.get("plan", LIGHT_PLAN))
                before = tree(self.repo)
                code, report = self.run_tool("apply")
                self.assertEqual(1, code, report)
                message = report["ambiguities"][0]["message"]
                self.assertIn(field, message)
                self.assertIn("cannot convert to schema 4", message)
                self.assertEqual(before, tree(self.repo))

    def test_a_committed_candidate_cannot_be_matched_and_is_refused(self):
        base = self.awaiting_package()
        run_git(self.repo, "add", "src/app.py")
        run_git(self.repo, "commit", "-q", "-m", "work")
        code, report = self.run_tool("apply")
        self.assertEqual(1, code, report)
        self.assertIn("changed_paths", report["ambiguities"][0]["message"])
        self.assertEqual(3, self.record(f"{base}/DELIVERY-RUN.json")["schema_version"])


class OpenSchema3WithoutGitTests(Project):
    def test_a_candidate_that_cannot_be_identified_is_refused(self):
        self.write("spec/f/deliveries/f-DP-1/PLAN.md", LIGHT_PLAN)
        self.write("spec/f/deliveries/f-DP-1/DELIVERY-RUN.json", awaiting_record())
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(1, code, report)
        self.assertIn("changed_paths", report["ambiguities"][0]["message"])
        self.assertEqual(before, tree(self.repo))


class TerminalHistoryTests(Project):
    def test_inspect_reads_the_terminal_record_the_migration_left_alone(self):
        base = self.package_054(status="accepted")
        before = (self.repo / base / "DELIVERY-RUN.json").read_bytes()
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertEqual(before, (self.repo / base / "DELIVERY-RUN.json").read_bytes())
        code, payload = self.validator(base, "inspect")
        self.assertEqual((0, "accepted", True, 3), (code, payload["status"], payload["legacy"], payload["schema_version"]), payload)


class RepositoryHistoryTests(unittest.TestCase):
    def test_this_repositorys_accepted_schema_3_records_are_untouched_and_still_inspectable(self):
        spec_root = ROOT / "spec"
        history = [path for path in sorted(spec_root.glob("sdp-2-*/**/*")) if path.is_file()]
        records = sorted(spec_root.glob("sdp-2-*/deliveries/*/DELIVERY-RUN.json"))
        if not records:
            self.skipTest("the accepted sdp-2 history is not part of this checkout")
        before = {path: path.read_bytes() for path in history}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            migrate.main(["--repo", str(ROOT), "preview"])
        report = json.loads(out.getvalue())
        self.assertEqual([], [op for op in report["operations"] if op["path"].startswith("spec/sdp-2-")])
        kept = {item["id"] for item in report["packages"] if item.get("kept_as_history")}
        self.assertTrue({path.parent.name for path in records} <= kept, kept)
        self.assertEqual(before, {path: path.read_bytes() for path in history})
        for path in records:
            with self.subTest(package=path.parent.name):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = core.main(["--repo", str(ROOT), "--package", path.parent.relative_to(ROOT).as_posix(), "--json", "inspect"])
                payload = json.loads(out.getvalue())
                self.assertEqual((0, "accepted", True, True), (code, payload["status"], payload["valid"], payload["legacy"]), payload)


@unittest.skipUnless(have_tag("v0.5.4"), "release tag v0.5.4 is not available in this checkout")
class CopiedFileTests(Project):
    def install_054(self):
        names = subprocess.run(["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", "-z", "v0.5.4", "--", ".apm"],
                               capture_output=True).stdout.decode().split("\0")
        for name in filter(None, names):
            data = subprocess.run(["git", "-C", str(ROOT), "show", f"v0.5.4:{name}"], capture_output=True).stdout
            self.write(".github/" + name[len(".apm/"):], data)
        self.write(".github/sdp-version", "v0.5.4\n")
        self.write(".github/TECH.md", "# project policy\n")

    def test_manifest_covers_every_file_of_the_released_installation(self):
        self.install_054()
        manifest = json.loads(migrate.MANIFEST_PATH.read_text())
        owned = set(migrate.classify_legacy_files(self.repo, manifest)[0]["owned"])
        self.assertIn(".github/agents/sdp.developer.agent.md", owned)
        self.assertIn(".github/sdp-version", owned)
        self.assertNotIn(".github/TECH.md", owned)

    def test_preview_never_plans_removals_without_the_explicit_flags(self):
        self.install_054()
        code, report = self.run_tool("preview")
        self.assertEqual(0, code, report)
        self.assertFalse(any(op["op"] in ("remove", "rmdir_if_empty") for op in report["operations"]))

    def test_removal_needs_confirmation_that_the_package_is_installed(self):
        self.install_054()
        code, report = self.run_tool("apply", "--remove-legacy-files")
        self.assertEqual(1, code)
        self.assertEqual("confirmation_required", report["blockers"][0]["error"])
        self.assertTrue((self.repo / ".github/agents/sdp.developer.agent.md").exists())

    def test_verified_copies_move_to_the_backup_and_customized_ones_stay(self):
        self.install_054()
        custom = self.repo / ".github/agents/sdp.developer.agent.md"
        custom.write_text(custom.read_text() + "\n# my team's rule\n")
        pristine = self.repo / ".github/agents/sdp.reviewer.agent.md"
        before = pristine.read_bytes()
        code, report = self.run_tool("apply", "--remove-legacy-files", "--confirm-replacement-installed")
        self.assertEqual(0, code, report)
        self.assertTrue(custom.exists())
        self.assertFalse(pristine.exists())
        self.assertTrue((self.repo / ".github/TECH.md").exists())
        self.assertIn(".github/agents/sdp.developer.agent.md", report["legacy_files"]["customized"])
        backed_up = self.repo / report["backup"] / "files/.github/agents/sdp.reviewer.agent.md"
        self.assertEqual(before, backed_up.read_bytes())
        code, restored = self.run_tool("restore", "--backup", report["backup"])
        self.assertEqual(0, code, restored)
        self.assertEqual(before, pristine.read_bytes())

    def test_line_ending_conversion_does_not_make_a_file_look_customized(self):
        self.install_054()
        target = self.repo / ".github/agents/sdp.reviewer.agent.md"
        target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
        code, report = self.run_tool("preview", "--remove-legacy-files", "--confirm-replacement-installed")
        self.assertEqual(0, code, report)
        self.assertIn(".github/agents/sdp.reviewer.agent.md", report["legacy_files"]["owned"])

    def test_apm_managed_files_are_never_removed(self):
        self.install_054()
        self.write("apm.lock.yaml", "deployed_files:\n  - .github/agents/sdp.reviewer.agent.md\n")
        code, report = self.run_tool("apply", "--remove-legacy-files", "--confirm-replacement-installed")
        self.assertEqual(0, code, report)
        self.assertTrue((self.repo / ".github/agents/sdp.reviewer.agent.md").exists())
        self.assertIn(".github/agents/sdp.reviewer.agent.md", report["legacy_files"]["apm_managed"])

    def test_without_the_installer_marker_nothing_is_removed(self):
        self.install_054()
        (self.repo / ".github/sdp-version").unlink()
        code, report = self.run_tool("apply", "--remove-legacy-files", "--confirm-replacement-installed")
        self.assertEqual(1, code)
        self.assertEqual("no_installer_marker", report["blockers"][0]["error"])
        self.assertTrue((self.repo / ".github/agents/sdp.reviewer.agent.md").exists())

    def test_never_deletes_the_project_policy_file_or_unrelated_github_content(self):
        self.install_054()
        self.write(".github/workflows/ci.yml", "name: ci\n")
        self.run_tool("apply", "--remove-legacy-files", "--confirm-replacement-installed")
        self.assertEqual("# project policy\n", (self.repo / ".github/TECH.md").read_text())
        self.assertEqual("name: ci\n", (self.repo / ".github/workflows/ci.yml").read_text())

    def test_empty_directories_left_by_removal_are_cleaned_but_populated_ones_stay(self):
        self.install_054()
        self.write(".github/agents/my-own.agent.md", "mine")
        self.run_tool("apply", "--remove-legacy-files", "--confirm-replacement-installed")
        self.assertTrue((self.repo / ".github/agents/my-own.agent.md").exists())
        self.assertFalse((self.repo / ".github/prompts").exists())


def digest(data):
    return hashlib.sha256(data).hexdigest()


class ForgedJournalTests(Project):
    STAMP = ".sdp-backup/20260101T000000000000Z"

    def forge(self, path, content=b"forged\n"):
        with contextlib.suppress(OSError, ValueError):
            self.write(f"{self.STAMP}/files/{path}", content)
        self.write(f"{self.STAMP}/journal.json", {
            "version": 1, "tool": "sdp-migrate 1", "complete": False, "restored": False, "created_dirs": [],
            "operations": [{"op": "write", "path": path, "existed": True, "started": True, "done": True,
                            "backup_sha256": digest(content), "written_sha256": digest(b"current\n")}]})

    def test_a_forged_journal_cannot_make_restore_write_outside_what_the_migration_writes(self):
        targets = (".git/hooks/pre-commit", ".GIT/hooks/pre-commit", ".github/workflows/x.yml", "src/app.py",
                   "spec/../.git/config", "../outside.txt", "C:/Windows/forged.txt", "/etc/forged")
        for target in targets:
            with self.subTest(target=target):
                shutil.rmtree(self.repo / ".sdp-backup", ignore_errors=True)
                live = self.repo / target.replace(".GIT", ".git")
                if target.startswith((".git", ".GIT", "src")):
                    self.write(live.relative_to(self.repo).as_posix(), b"current\n")
                self.forge(target)
                outside = Path(self.tmp.name) / "outside.txt"
                code, report = self.run_tool("restore", "--backup", self.STAMP)
                self.assertEqual((3, "journal_untrusted"), (code, report["error"]), report)
                if live.exists() and live.is_file():
                    self.assertEqual(b"current\n", live.read_bytes())
                self.assertFalse(outside.exists())

    def test_a_forged_journal_with_a_removal_or_directory_outside_the_allowed_set_is_refused(self):
        self.write(".github/workflows/x.yml", b"current\n")
        self.write(f"{self.STAMP}/journal.json", {
            "version": 1, "tool": "sdp-migrate 1", "complete": False, "restored": False, "created_dirs": [".github/workflows"],
            "operations": [{"op": "remove", "path": ".github/workflows/x.yml", "existed": True, "started": True, "done": True}]})
        before = tree(self.repo)
        code, report = self.run_tool("restore", "--backup", self.STAMP)
        self.assertEqual((3, "journal_untrusted"), (code, report["error"]), report)
        self.assertEqual(before, tree(self.repo))

    def test_a_malformed_journal_is_refused_without_a_traceback(self):
        self.write(f"{self.STAMP}/journal.json", {"operations": [5], "created_dirs": []})
        code, report = self.run_tool("restore", "--backup", self.STAMP)
        self.assertEqual((3, "journal_untrusted"), (code, report["error"]), report)

    def test_the_migrations_own_journal_still_restores(self):
        self.package_054(status="delivering")
        before = tree(self.repo)
        code, report = self.run_tool("apply", *RESTART)
        code, restored = self.run_tool("restore", "--backup", report["backup"])
        self.assertEqual(0, code, restored)
        self.assertEqual(before, tree(self.repo))


class StatusMapAndDecisionTests(Project):
    def test_status_map_cannot_reopen_an_accepted_or_rejected_record(self):
        for status in ("accepted", "rejected"):
            with self.subTest(status=status):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                base = self.package_054(status=status)
                before = tree(self.repo)
                code, report = self.run_tool("apply", *RESTART)
                self.assertEqual(1, code, report)
                self.assertEqual("status_map_terminal", report["blockers"][0]["error"])
                self.assertIn("f-DP-1", report["blockers"][0]["message"])
                self.assertIn(status, report["blockers"][0]["message"])
                self.assertEqual(before, tree(self.repo))
                self.assertEqual(3, self.record(f"{base}/DELIVERY-RUN.json")["schema_version"])

    def awaiting_without_git(self, **changes):
        base = "spec/f/deliveries/f-DP-1"
        self.write(f"{base}/PLAN.md", LIGHT_PLAN)
        self.write(f"{base}/DELIVERY-RUN.json", awaiting_record(**changes))
        self.write(f"{base}/HISTORY.md", "# History\n\nOriginal entry.\n")
        return base

    def test_a_human_decision_closes_an_open_awaiting_package_with_unverifiable_evidence(self):
        for decision in ("accepted", "rejected"):
            with self.subTest(decision=decision):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                base = self.awaiting_without_git()
                original = (self.repo / base / "DELIVERY-RUN.json").read_bytes()
                code, report = self.run_tool("apply", "--decide", f"f-DP-1={decision}", "--by", "Ada Lovelace",
                                             "--feedback", "Reviewed the committed work.\n# not a heading")
                self.assertEqual(0, code, report)
                record = self.record(f"{base}/DELIVERY-RUN.json")
                self.assertEqual((4, decision), (record["schema_version"], record["delivery_status"]))
                self.assertEqual({"decision": decision, "decided_by": "Ada Lovelace"},
                                 {key: record["acceptance"][key] for key in ("decision", "decided_by")})
                self.assertTrue(record["acceptance"]["decided_at"])
                self.assertIn("Reviewed the committed work.", record["acceptance"]["feedback"])
                self.assertIsNone(record["candidate"])
                self.assertEqual([], record["stage_results"])
                self.assertEqual(digest(original), record["migrated_from"]["original_sha256"])
                self.assertTrue(any("unverifiable" in note for note in record["migrated_from"]["notes"]))
                self.assertEqual(original, (self.repo / base / "DELIVERY-RUN.json.bak").read_bytes())
                history = (self.repo / base / "HISTORY.md").read_text()
                self.assertIn("Human decision recorded", history)
                self.assertIn("Original entry.", history)
                self.assertFalse([line for line in history.splitlines() if line.startswith("# not a heading")])
        code, payload = self.validator(base, "inspect")
        self.assertEqual((0, True, "rejected"), (code, payload["valid"], payload["status"]), payload)

    def test_a_decision_is_never_inferred_and_only_fits_an_awaiting_schema_3_record(self):
        base = self.awaiting_without_git()
        before = tree(self.repo)
        cases = {
            "human_required": ["--decide", "f-DP-1=accepted"],
            "human_required ": ["--decide", "f-DP-1=accepted", "--by", "orchestrator"],
            "usage": ["--by", "Ada Lovelace"],
            "usage ": ["--decide", "f-DP-1=planned", "--by", "Ada Lovelace"],
            "usage  ": ["--decide", "f-DP-1=accepted", "--by", "Ada Lovelace", "--status-map", "f-DP-1=planned"],
        }
        for error, arguments in cases.items():
            with self.subTest(arguments=arguments):
                code, report = self.run_tool("apply", *arguments)
                self.assertEqual((2, error.strip()), (code, report["error"]), report)
                self.assertEqual(before, tree(self.repo))
        code, report = self.run_tool("apply", "--decide", "other-DP-9=accepted", "--by", "Ada Lovelace")
        self.assertEqual((1, "unknown_decide_target"), (code, report["blockers"][0]["error"]), report)
        self.assertEqual(3, self.record(f"{base}/DELIVERY-RUN.json")["schema_version"])

    def test_a_decision_is_refused_for_other_statuses(self):
        for status in ("planned", "accepted", "rejected"):
            with self.subTest(status=status):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                self.package_054(status=status)
                before = tree(self.repo)
                code, report = self.run_tool("apply", "--decide", "f-DP-1=accepted", "--by", "Ada Lovelace")
                self.assertEqual(1, code, report)
                self.assertIn("awaiting-acceptance", report["ambiguities"][0]["message"])
                self.assertEqual(before, tree(self.repo))

    def test_a_compliance_package_cannot_be_accepted_on_unverifiable_evidence(self):
        base = self.awaiting_without_git(profile="Compliance")
        before = tree(self.repo)
        code, report = self.run_tool("apply", "--decide", "f-DP-1=accepted", "--by", "Ada Lovelace")
        self.assertEqual(1, code, report)
        self.assertIn("profile", report["ambiguities"][0]["message"])
        self.assertEqual(before, tree(self.repo))
        code, report = self.run_tool("apply", "--decide", "f-DP-1=rejected", "--by", "Ada Lovelace")
        self.assertEqual(0, code, report)
        self.assertEqual("rejected", self.record(f"{base}/DELIVERY-RUN.json")["delivery_status"])


class ConversionBindingTests(GitProject):
    def convert(self, *arguments, record=None, plan=LIGHT_PLAN, expect=0):
        base = self.awaiting_package(record, plan)
        before = tree(self.repo)
        code, report = self.run_tool("apply", *arguments)
        self.assertEqual(expect, code, report)
        if expect:
            self.assertEqual(before, tree(self.repo))
        return base, report

    def test_the_fingerprint_is_computed_after_every_other_write_and_restore_returns_the_tree(self):
        base = self.awaiting_package()
        self.write("spec/ACTIVE.md", "---\nslug: f\ntitle: Feature\ncurrent_gate: 5\ncurrent_delivery: f-DP-1\nfeature_status: in-progress\n"
                                      "delivery_status: awaiting-acceptance\npending_audit: []\n---\nA note.\n")
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.assertNotIn("feature_status", (self.repo / "spec/ACTIVE.md").read_text())
        code, payload = self.validator(base, "inspect")
        self.assertEqual((0, True, "awaiting-acceptance"), (code, payload["valid"], payload["status"]), payload)
        self.assertEqual(migrate.DEFAULT_POLICY, self.record(f"{base}/DELIVERY-RUN.json")["policy"])
        code, restored = self.run_tool("restore", "--backup", report["backup"])
        self.assertEqual(0, code, restored)
        self.assertEqual(before, tree(self.repo))

    def test_a_forged_backup_file_is_part_of_the_candidate(self):
        base = self.awaiting_package()
        code, report = self.run_tool("apply")
        self.assertEqual(0, code, report)
        self.write(".sdp-backup/20260101T000000000000Z/files/spec/forged.txt", b"forged\n")
        code, payload = self.validator(base, "transition", "--to", "accepted", "--decided-by", "Ada Lovelace", "--expected-revision", "1")
        self.assertEqual((1, "evidence_stale"), (code, payload["error"]), payload)

    def test_a_conversion_interrupted_before_the_record_is_written_is_reported_as_incomplete(self):
        base = self.awaiting_package()
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        record = self.repo / base / "DELIVERY-RUN.json"
        record.write_bytes((self.repo / base / "DELIVERY-RUN.json.bak").read_bytes())
        code, status = self.run_tool("status")
        self.assertEqual([report["backup"]], status["incomplete"])
        code, restored = self.run_tool("restore", "--backup", report["backup"])
        self.assertEqual(0, code, restored)
        self.assertEqual(before, tree(self.repo))

    def test_only_one_awaiting_package_is_converted_per_run(self):
        self.awaiting_package()
        second = "spec/f/deliveries/f-DP-2"
        self.write(f"{second}/PLAN.md", LIGHT_PLAN)
        self.write(f"{second}/DELIVERY-RUN.json", awaiting_record(delivery_id="f-DP-2", run_id="f-DP-2-run-1"))
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(1, code, report)
        self.assertIn("only one awaiting-acceptance package", report["ambiguities"][0]["message"])
        self.assertEqual(before, tree(self.repo))

    def test_changes_outside_the_package_and_spec_that_were_never_recorded_are_refused(self):
        self.awaiting_package()
        self.write("other/one.txt", "1\n")
        self.write("other/two.txt", "2\n")
        before = tree(self.repo)
        code, report = self.run_tool("apply")
        self.assertEqual(1, code, report)
        message = report["ambiguities"][0]["message"]
        self.assertIn("changed_paths", message)
        self.assertIn("2 changed path(s)", message)
        self.assertIn("other/one.txt", message)
        self.assertEqual(before, tree(self.repo))

    def test_directory_entries_match_by_prefix_and_entries_inside_the_package_are_ignored(self):
        record = awaiting_record(changed_paths=["src/", "spec/f/deliveries/f-DP-1/HISTORY.md"])
        base, _ = self.convert(record=record)
        self.assertEqual("awaiting-acceptance", self.record(f"{base}/DELIVERY-RUN.json")["delivery_status"])

    def test_a_record_naming_only_package_files_or_a_missing_change_says_why(self):
        _, report = self.convert(record=awaiting_record(changed_paths=["spec/f/deliveries/f-DP-1/HISTORY.md"]), expect=1)
        self.assertIn("outside this package", report["ambiguities"][0]["message"])
        shutil.rmtree(self.repo / "spec")
        _, report = self.convert(record=awaiting_record(changed_paths=["src/app.py", "docs/gone.md"]), expect=1)
        message = report["ambiguities"][0]["message"]
        self.assertIn("docs/gone.md", message)
        self.assertIn("no uncommitted change", message)
        self.assertIn("--decide f-DP-1=accepted|rejected", message)

    def test_a_plan_that_approve_would_refuse_is_not_bound(self):
        weak = LIGHT_PLAN.replace("relies on the existing contract and design", "n/a")
        for name, plan in {"open gates": PLAN, "weak basis": weak}.items():
            with self.subTest(name):
                shutil.rmtree(self.repo / "spec", ignore_errors=True)
                run_git(self.repo, "checkout", "-q", "--", "src/app.py")
                _, report = self.convert(plan=plan, expect=1)
                self.assertIn("approval gate checks", report["ambiguities"][0]["message"])

    def test_triggers_from_every_result_are_carried_and_still_require_their_stage(self):
        results = [
            {"stage": "developer", "verdict": "pass"},
            {"stage": "reviewer", "verdict": "pass", "detected_triggers": ["security:secrets"]},
            {"stage": "reviewer", "verdict": "pass"},
            {"stage": "security", "verdict": "not_applicable", "reason": "No security boundary changed."},
        ]
        base, _ = self.convert(record=awaiting_record(stage_results=results))
        record = self.record(f"{base}/DELIVERY-RUN.json")
        reviewer = [item for item in record["stage_results"] if item["stage"] == "reviewer"]
        self.assertEqual([["security:secrets"]], [item["detected_triggers"] for item in reviewer])
        self.assertEqual("changes-requested", record["delivery_status"])
        self.assertTrue(any("security" in note and "changes-requested" in note for note in record["migrated_from"]["notes"]))

    def test_the_project_policy_is_applied_and_a_missing_required_stage_blocks_acceptance(self):
        record = awaiting_record(profile="Lean")
        base, _ = self.convert("--profile-floor", "Balanced", "--epic-security-policy", "per-story", "--mandatory-stage", "security",
                               record=record)
        converted = self.record(f"{base}/DELIVERY-RUN.json")
        self.assertEqual("Balanced", converted["profile"])
        self.assertEqual({"profile_floor": "Balanced", "epic_security_policy": "per-story", "mandatory_stages": ["security"]}, converted["policy"])
        self.assertEqual("changes-requested", converted["delivery_status"])
        notes = " ".join(converted["migrated_from"]["notes"])
        self.assertIn("profile raised from Lean to Balanced", notes)
        self.assertIn("mandatory stages security", notes)
        code, payload = self.validator(base, "inspect")
        self.assertEqual((0, True, "changes-requested"), (code, payload["valid"], payload["status"]), payload)
        code, payload = self.validator(base, "transition", "--to", "accepted", "--decided-by", "Ada Lovelace", "--expected-revision", "1")
        self.assertEqual((1, "invalid_transition"), (code, payload["error"]), payload)

    def test_unknown_policy_values_are_a_usage_error(self):
        self.awaiting_package()
        for arguments in (("--profile-floor", "Platinum"), ("--epic-security-policy", "never"), ("--mandatory-stage", "wizard")):
            with self.subTest(arguments=arguments):
                code, report = self.run_tool("apply", *arguments)
                self.assertEqual(2, code, report)

    def test_free_text_from_the_old_record_stays_on_one_line_in_history(self):
        text = "First line.\n# Injected heading\n> quoted\n- bullet"
        base, _ = self.convert(record=awaiting_record(ceiling_exception=text))
        history = (self.repo / base / "HISTORY.md").read_text()
        self.assertIn("First line. # Injected heading > quoted - bullet", history)
        self.assertFalse([line for line in history.splitlines() if line.startswith(("# Injected", "> quoted"))])

    def test_a_committed_candidate_can_be_closed_by_an_explicit_human_decision(self):
        base = self.awaiting_package()
        run_git(self.repo, "add", "src/app.py")
        run_git(self.repo, "commit", "-q", "-m", "work")
        code, report = self.run_tool("apply", "--decide", "f-DP-1=accepted", "--by", "Ada Lovelace")
        self.assertEqual(0, code, report)
        code, payload = self.validator(base, "inspect")
        self.assertEqual((0, True, "accepted"), (code, payload["valid"], payload["status"]), payload)
        self.assertEqual("Ada Lovelace", self.record(f"{base}/DELIVERY-RUN.json")["acceptance"]["decided_by"])


if __name__ == "__main__":
    unittest.main()
