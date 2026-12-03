"""Non-blocking size warnings from validate and inspect (lean records)."""

import hashlib
import json
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import test_validator as tv  # noqa: E402

sdp = tv.sdp
HUMAN = tv.HUMAN
CAPS = tv.CAPS
PLAN = tv.PLAN


class WarningBase(tv.Base):
    def result(self, stage, verdict="pass", checks=()):
        args = ["result", "--stage", stage, "--verdict", verdict,
                "--expected-revision", str(self.repo.revision(self.pkg))]
        for item in checks:
            args += ["--check", item]
        return self.repo.cli(self.pkg, *args)

    def await_delivery(self, checks=()):
        self.approve()
        self.assertEqual(0, self.move("delivering", caps=CAPS)[0])
        self.repo.edit("done\n")
        for stage in ("developer", "reviewer"):
            self.assertEqual(0, self.result(stage, checks=checks)[0])
        code, payload = self.move("awaiting-acceptance")
        self.assertEqual(0, code, payload)


def tree_hashes(root):
    files = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and ".git" not in path.parts:
            files[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def write_history(root, entry_lines):
    lines = ["# History: f-DP-1 - Greeting"] + entry_lines
    (root / "HISTORY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


class ChecksWarningTests(WarningBase):
    def test_over_cap_check_item_warns_once_per_stage_result(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery(checks=("x" * 161,))
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertTrue(payload["valid"])
        self.assertEqual(2, len(payload["warnings"]))
        self.assertTrue(all("checks item" in item for item in payload["warnings"]))
        self.assertIn("(developer)", payload["warnings"][0])
        self.assertIn("(reviewer)", payload["warnings"][1])

    def test_short_checks_stay_warning_free(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery(checks=("dotnet test",))
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertEqual([], payload["warnings"])

    def test_compliance_is_exempt(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        code, payload = self.repo.cli(self.pkg, "approve", "--by", HUMAN,
                                      "--profile", "Compliance", "--profile-floor", "Compliance")
        self.assertEqual(0, code, payload)
        self.assertEqual(0, self.move("delivering", caps=CAPS)[0])
        self.repo.edit("done\n")
        self.assertEqual(0, self.result("developer", checks=("x" * 161,))[0])
        self.assertEqual(0, self.result("reviewer", checks=("x" * 161,))[0])
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertEqual([], payload["warnings"])

    def test_inspect_carries_the_same_warnings(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery(checks=("x" * 161,))
        code, payload = self.repo.cli(self.pkg, "inspect")
        self.assertEqual(0, code)
        self.assertEqual(2, len(payload["warnings"]))


class HistoryWarningTests(WarningBase):
    def test_over_cap_history_entry_warns(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery()
        write_history(self.repo.root / self.pkg, [f"entry line {index}" for index in range(1, 17)])
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertTrue(payload["valid"])
        self.assertEqual(1, len(payload["warnings"]))
        self.assertIn("HISTORY.md", payload["warnings"][0])
        self.assertIn("16", payload["warnings"][0])

    def test_warnings_are_read_only_and_nonblocking(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery(checks=("x" * 161,))
        write_history(self.repo.root / self.pkg, [f"entry line {index}" for index in range(1, 17)])
        before = tree_hashes(self.repo.root / self.pkg)
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertEqual(3, len(payload["warnings"]))
        self.assertEqual(before, tree_hashes(self.repo.root / self.pkg))

    def test_exit_code_unchanged_for_invalid_records_with_warnings(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery(checks=("x" * 161,))
        self.repo.edit("tree changed after assurance\n")
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(1, code)
        self.assertFalse(payload.get("ok", True))


class LegacySchemaTests(WarningBase):
    def test_schema_three_record_keeps_no_warnings_key(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery()
        record_path = self.repo.root / self.pkg / "DELIVERY-RUN.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["schema_version"] = 3
        record_path.write_text(json.dumps(record), encoding="utf-8")
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertNotIn("warnings", payload)


class PlannedRecordTests(WarningBase):
    def test_planned_branch_has_empty_warnings(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertEqual([], payload["warnings"])


class MalformedRecordTests(WarningBase):
    """Malformed records keep the clean invalid_record payload and never crash."""

    def corrupt(self, mutation):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery()
        record_path = self.repo.root / self.pkg / "DELIVERY-RUN.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if mutation:
            mutation(record)
        record_path.write_text(json.dumps(record), encoding="utf-8")
        return record

    def set_broken_element(self, record):
        record["stage_results"] = ["broken"]

    def set_non_list(self, record):
        record["stage_results"] = "broken"

    def set_non_dict_policy(self, record):
        record["policy"] = "broken"

    def test_broken_stage_result_keeps_the_clean_invalid_payload(self):
        self.corrupt(self.set_broken_element)
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(1, code)
        self.assertFalse(payload.get("ok", True))
        self.assertEqual("invalid_record", payload.get("error"))
        self.assertIn("stage_results[0]: must be an object", payload.get("message", ""))

    def test_non_list_stage_results_stays_clean(self):
        self.corrupt(self.set_non_list)
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(1, code)
        self.assertFalse(payload.get("ok", True))
        self.assertEqual("invalid_record", payload.get("error"))
        self.assertIn("stage_results must be a list", payload.get("message", ""))

    def test_non_dict_policy_stays_clean(self):
        self.corrupt(self.set_non_dict_policy)
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(1, code)
        self.assertFalse(payload.get("ok", True))
        self.assertEqual("invalid_record", payload.get("error"))
        self.assertIn("policy must contain", payload.get("message", ""))

    def test_inspect_on_broken_record_is_also_clean(self):
        self.corrupt(self.set_broken_element)
        code, payload = self.repo.cli(self.pkg, "inspect")
        self.assertEqual(1, code)
        self.assertFalse(payload.get("ok", True))
        self.assertEqual("invalid_record", payload.get("error"))
        self.assertIn("stage_results[0]: must be an object", payload.get("message", ""))

    def test_warnings_still_fire_for_valid_over_cap_records(self):
        self.pkg = self.repo.package("f-DP-1", "", PLAN)
        self.await_delivery(checks=("x" * 161,))
        code, payload = self.repo.cli(self.pkg, "validate")
        self.assertEqual(0, code)
        self.assertEqual(2, len(payload["warnings"]))

    def test_record_size_warnings_direct_unit(self):
        record = self.corrupt(None)
        record["profile"] = "Balanced"
        record["stage_results"] = [
            {"stage": "developer", "verdict": "pass", "candidate_fingerprint": "a" * 64,
             "findings": [], "checks": ["x" * 161], "evidence": [], "detected_triggers": []}]
        warnings = sdp.record_size_warnings(record, self.repo.root / self.pkg)
        self.assertEqual(1, len(warnings))
        self.assertIn("checks item", warnings[0])
        self.assertEqual([], sdp.record_size_warnings(None, self.repo.root / self.pkg))
        self.assertEqual([], sdp.record_size_warnings("broken", self.repo.root / self.pkg))


if __name__ == "__main__":
    unittest.main()
