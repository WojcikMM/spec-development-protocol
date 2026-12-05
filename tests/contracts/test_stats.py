"""Read-only delivery statistics from run records (schema 3 and 4)."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import test_validator as tv  # noqa: E402

sdp = tv.sdp

STAMP_PLAN = "2026-01-01T10:00:00+00:00"
STAMP_ACCEPT = "2026-01-02T10:00:00+00:00"


def run_stats(args):
    import contextlib
    import io
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sdp.main(args)
    return code, json.loads(out.getvalue().strip())


def schema4_record(status="accepted", plan=None, acceptance=None, rejected=1, reviews=None):
    record = {
        "schema_version": 4,
        "run_id": "f-DP-1-run-1",
        "delivery_id": "f-DP-1",
        "workflow": "bug",
        "profile": "Lean",
        "branch": None,
        "delivery_status": status,
        "state_revision": 3,
        "policy": {"epic": "risk-based", "profile_floor": "Lean"},
        "plan": plan,
        "candidate": None,
        "stage_results": [
            {"stage": "developer", "verdict": "pass", "candidate_fingerprint": "a" * 64,
             "findings": ["finding one"], "checks": ["dotnet test"], "evidence": [], "detected_triggers": []},
            {"stage": "reviewer", "verdict": "pass", "candidate_fingerprint": "a" * 64,
             "findings": [], "checks": [], "evidence": [], "detected_triggers": []},
        ],
        "trigger_dispositions": [],
        "rejected_candidates": rejected,
        "human_corrections": 0,
        "pending_audit": [],
        "acceptance": acceptance or {"decision": "pending", "decided_by": None, "decided_at": None, "feedback": None},
        "blocked_reason": None,
        "capability_source": None,
        "migrated_from": None,
        "compliance": None,
    }
    if reviews is not None:
        record["delegation"] = {"commit": None, "reviews": reviews}
    return record


class StatsBase(unittest.TestCase):
    def legacy_stats_repo(self):
        """Build deterministic schema-3 records without local delivery history."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        counts = [(0, 1, 2, 1), (1, 0, 3, 1), (1, 0, 4, 1),
                  (2, 0, 1, 1), (0, 0, 3, 0)]
        for index, (repairs, developer, reviewer, security) in enumerate(counts, 1):
            delivery_id = f"sdp-fast-delivery-DP-{index}"
            folder = root / "spec" / "sdp-fast-delivery" / "deliveries" / delivery_id
            folder.mkdir(parents=True)
            record = {
                "schema_version": 3,
                "delivery_id": delivery_id,
                "delivery_status": "accepted",
                "autonomous_rejection_count": repairs,
                "acceptance": {"decision": "accepted", "decided_by": "Ada Lovelace",
                               "decided_at": STAMP_ACCEPT},
                "stage_results": [
                    {"stage": stage, "verdict": "pass",
                     "findings": [f"{stage} finding {number}" for number in range(count)]}
                    for stage, count in (("developer", developer), ("reviewer", reviewer),
                                         ("security", security), ("qa", 0))
                ],
            }
            (folder / "DELIVERY-RUN.json").write_text(json.dumps(record), encoding="utf-8")
        return root


class FixtureStatsTests(StatsBase):
    def test_expected_numbers_over_legacy_records(self):
        root = self.legacy_stats_repo()
        code, payload = run_stats(["--repo", str(root), "--json", "stats", "--packages", "spec/sdp-fast-delivery"])
        self.assertEqual(0, code)
        aggregate = payload["aggregate"]
        self.assertEqual(["spec/sdp-fast-delivery"], payload["packages"])
        self.assertEqual(5, aggregate["deliveries"])
        self.assertEqual(5, aggregate["human_stops"])
        self.assertEqual(1.0, aggregate["human_stops_per_package"])
        self.assertEqual(4, aggregate["repair_loops"])
        self.assertEqual(3, aggregate["repaired_packages"])
        self.assertEqual(0.6, aggregate["repair_rate"])
        self.assertEqual(5, aggregate["accepted"])
        self.assertEqual(0, aggregate["auto_accepts"])
        self.assertEqual(0.0, aggregate["auto_accept_rate"])
        self.assertEqual(0, aggregate["post_hoc_rejections"])
        self.assertIsNone(aggregate["post_hoc_rejection_rate"])
        self.assertEqual({"developer": 1, "reviewer": 13, "security": 4, "qa": 0},
                         aggregate["findings_by_stage"])
        self.assertIsNone(aggregate["plan_to_acceptance_hours"]["mean"])
        self.assertIsNone(aggregate["plan_to_acceptance_hours"]["min"])
        self.assertIsNone(aggregate["plan_to_acceptance_hours"]["max"])
        self.assertEqual(0, aggregate["plan_to_acceptance_hours"]["available"])
        self.assertEqual(5, len(payload["per_package"]))
        row = payload["per_package"][0]
        self.assertEqual(3, row["schema"])
        self.assertIsNone(row["human_stops"]["plan"])
        self.assertEqual(1, row["human_stops"]["acceptance"])

    def test_default_scope_covers_all_of_spec(self):
        root = self.legacy_stats_repo()
        code, payload = run_stats(["--repo", str(root), "--json", "stats"])
        self.assertEqual(0, code)
        self.assertEqual("spec", payload["scope"])
        self.assertEqual(["spec/sdp-fast-delivery"], payload["packages"])


class Schema4StatsTests(StatsBase):
    def temp_package(self, record):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        folder = root / "spec" / "f" / "deliveries" / "f-DP-1"
        folder.mkdir(parents=True)
        (folder / "DELIVERY-RUN.json").write_text(json.dumps(record), encoding="utf-8")
        return root

    def test_plan_to_acceptance_hours_and_repairs(self):
        record = schema4_record(
            status="accepted",
            plan={"fingerprint": "a" * 64,
                  "approval": {"approved_by": "Ada Lovelace", "approved_at": STAMP_PLAN}},
            acceptance={"decision": "accepted", "decided_by": "Ada Lovelace",
                        "decided_at": STAMP_ACCEPT, "feedback": None},
            rejected=2)
        code, payload = run_stats(["--repo", str(self.temp_package(record)), "--json", "stats",
                                  "--packages", "spec/f"])
        self.assertEqual(0, code)
        aggregate = payload["aggregate"]
        self.assertEqual(24.0, aggregate["plan_to_acceptance_hours"]["mean"])
        self.assertEqual(24.0, aggregate["plan_to_acceptance_hours"]["min"])
        self.assertEqual(1, aggregate["plan_to_acceptance_hours"]["available"])
        self.assertEqual(2, aggregate["human_stops"])
        self.assertEqual(2, aggregate["repair_loops"])
        self.assertEqual(1.0, aggregate["repair_rate"])

    def test_delegated_acceptance_counts_as_auto_accept(self):
        record = schema4_record(
            status="accepted",
            plan={"fingerprint": "a" * 64,
                  "approval": {"approved_by": "Ada Lovelace", "approved_at": STAMP_PLAN,
                               "granted_by": "sdp.orchestrator", "policy_fingerprint": "b" * 64}},
            acceptance={"decision": "accepted", "decided_by": "sdp.orchestrator",
                        "decided_at": STAMP_ACCEPT, "feedback": None,
                        "policy_fingerprint": "b" * 64})
        code, payload = run_stats(["--repo", str(self.temp_package(record)), "--json", "stats",
                                  "--packages", "spec/f"])
        self.assertEqual(0, code)
        aggregate = payload["aggregate"]
        self.assertEqual(1, aggregate["auto_accepts"])
        self.assertEqual(1.0, aggregate["auto_accept_rate"])
        self.assertEqual(1, aggregate["human_stops"])
        self.assertEqual(0.0, aggregate["post_hoc_rejection_rate"])

    def test_post_hoc_rejection_rate(self):
        record = schema4_record(
            status="accepted",
            plan={"fingerprint": "a" * 64,
                  "approval": {"approved_by": "Ada Lovelace", "approved_at": STAMP_PLAN}},
            acceptance={"decision": "accepted", "decided_by": "sdp.orchestrator",
                        "decided_at": STAMP_ACCEPT, "feedback": None,
                        "policy_fingerprint": "b" * 64},
            reviews=[{"kind": "accept", "decision": "rejected", "by": "Ada Lovelace",
                      "at": "2026-01-03T10:00:00+00:00", "reason": "the delegated call missed a criterion"}])
        code, payload = run_stats(["--repo", str(self.temp_package(record)), "--json", "stats",
                                  "--packages", "spec/f"])
        self.assertEqual(0, code)
        aggregate = payload["aggregate"]
        self.assertEqual(1, aggregate["post_hoc_rejections"])
        self.assertEqual(1.0, aggregate["post_hoc_rejection_rate"])

    def test_open_delivery_leaves_acceptance_metrics_unavailable(self):
        record = schema4_record(
            status="delivering",
            plan={"fingerprint": "a" * 64,
                  "approval": {"approved_by": "Ada Lovelace", "approved_at": STAMP_PLAN}})
        code, payload = run_stats(["--repo", str(self.temp_package(record)), "--json", "stats",
                                  "--packages", "spec/f"])
        self.assertEqual(0, code)
        row = payload["per_package"][0]
        self.assertEqual(1, row["human_stops"]["plan"])
        self.assertIsNone(row["human_stops"]["acceptance"])
        self.assertIsNone(row["plan_to_acceptance_hours"])
        self.assertIsNone(payload["aggregate"]["auto_accept_rate"])
        self.assertIsNone(payload["aggregate"]["plan_to_acceptance_hours"]["mean"])
        self.assertEqual(0, payload["aggregate"]["plan_to_acceptance_hours"]["available"])

    def test_conflicting_scope_flags_are_a_usage_error(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        code, payload = run_stats(["--repo", str(tmp.name), "--package", "spec/x", "--json", "stats"])
        self.assertEqual(2, code)
        self.assertEqual("usage", payload.get("error"))

    def test_broken_record_is_unparsed_and_never_crashes_the_aggregate(self):
        valid = schema4_record(
            status="accepted",
            plan={"fingerprint": "a" * 64,
                  "approval": {"approved_by": "Ada Lovelace", "approved_at": STAMP_PLAN}},
            acceptance={"decision": "accepted", "decided_by": "Ada Lovelace",
                        "decided_at": STAMP_ACCEPT, "feedback": None},
            rejected=1)
        broken = schema4_record()
        broken["stage_results"] = ["broken"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        good_folder = root / "spec" / "f" / "deliveries" / "f-DP-1"
        good_folder.mkdir(parents=True)
        (good_folder / "DELIVERY-RUN.json").write_text(json.dumps(valid), encoding="utf-8")
        bad_folder = root / "spec" / "g" / "deliveries" / "g-DP-1"
        bad_folder.mkdir(parents=True)
        (bad_folder / "DELIVERY-RUN.json").write_text(json.dumps(broken), encoding="utf-8")
        code, payload = run_stats(["--repo", str(root), "--json", "stats"])
        self.assertEqual(0, code)
        aggregate = payload["aggregate"]
        self.assertEqual(1, aggregate["unparsed"])
        self.assertEqual(1, aggregate["deliveries"])
        self.assertEqual(["spec/f"], payload["packages"])


class ReadOnlyTests(StatsBase):
    def test_stats_never_writes_the_tree(self):
        root = self.legacy_stats_repo()

        def tree_hashes(base):
            files = {}
            for path in sorted(base.rglob("*")):
                if path.is_file():
                    files[str(path.relative_to(base))] = hashlib.sha256(path.read_bytes()).hexdigest()
            return files

        before = tree_hashes(root / "spec")
        code, _ = run_stats(["--repo", str(root), "--json", "stats"])
        self.assertEqual(0, code)
        self.assertEqual(before, tree_hashes(root / "spec"))


if __name__ == "__main__":
    unittest.main()
