"""/deliver routes to the schema 4 engine: its advanced actions are validator commands, and schema 3 records stay readable history."""

import json
import re
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import test_feature as tf  # noqa: E402
import test_validator as tv  # noqa: E402

sdp = tv.sdp
HUMAN = tv.HUMAN
CAPS = tv.CAPS
ROOT = Path(__file__).resolve().parents[2]
APM = ROOT / ".apm"


def front(path):
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return dict(line.split(":", 1) for line in text.split("---\n")[1].splitlines() if ":" in line and not line.startswith(" "))


class RoutingTests(unittest.TestCase):
    def test_deliver_and_its_alias_route_to_the_coordinator(self):
        for name in ("deliver", "run-workflow"):
            with self.subTest(prompt=name):
                self.assertEqual("sdp.coordinator", front(APM / f"prompts/{name}.prompt.md")["agent"].strip())
        self.assertIn("alias of `/deliver`", (APM / "prompts/run-workflow.prompt.md").read_text(encoding="utf-8"))

    def test_the_coordinator_runs_the_workflow_skill_and_dispatches_the_independent_workers(self):
        text = (APM / "agents/sdp.coordinator.agent.md").read_text(encoding="utf-8")
        self.assertIn("`sdp-workflows` skill", text)
        agents = front(APM / "agents/sdp.coordinator.agent.md")["agents"]
        for worker in ("sdp.developer", "sdp.reviewer", "sdp.security", "sdp.qa"):
            self.assertIn(worker, agents)
            self.assertTrue((APM / f"agents/{worker}.agent.md").is_file())

    def test_every_advanced_action_names_the_validator_command_it_maps_to(self):
        skill = (APM / "skills/sdp-workflows/SKILL.md").read_text(encoding="utf-8")
        section = skill.split("## Entry command: `/deliver`")[1].split("## Package loop")[0]
        commands = set(re.findall(r"`V ([a-z][a-z-]*)", section))
        known = set(sdp.parser()._subparsers._group_actions[0].choices)
        self.assertLessEqual(commands, known)
        self.assertGreaterEqual(commands, {"next", "approve", "raise-profile", "transition", "inspect"})
        for action in ("--profile compliance", "resume [delivery-id]", "`inspect`", "`reject`"):
            self.assertIn(action, section)
        prompt = (APM / "prompts/deliver.prompt.md").read_text(encoding="utf-8")
        for action in ("--profile compliance", "resume", "inspect", "reject", "raise-profile", "transition --to rejected"):
            self.assertIn(action, prompt)


class LegacyRecordTests(tf.FeatureBase):
    def legacy(self, status="accepted", package=None, decided_by=HUMAN):
        package = package or self.pkg
        record = {
            "schema_version": 3, "run_id": "run-1", "delivery_id": "f-DP-1", "delivery_status": status, "branch": None,
            "profile": "Balanced", "current_stage": "closed", "completed_stages": ["developer"], "changed_paths": [],
            "stage_results": [{"stage": "developer", "verdict": "pass"}], "autonomous_rejection_count": 0, "pending_audit": [],
            "acceptance": {"decision": status, "decided_by": decided_by, "decided_at": "2026-11-05"} if status == "accepted" else None,
            "compliance": None,
        }
        path = self.repo.root / package / "DELIVERY-RUN.json"
        path.write_text(json.dumps(record, indent=2))
        return path

    def test_inspect_reads_an_accepted_schema_3_record_without_changing_it(self):
        path = self.legacy()
        (self.repo.root / self.pkg / "PLAN.md").write_text("no frontmatter in this old plan\n")
        before = path.read_bytes()
        for command in ("inspect", "validate"):
            code, payload = self.repo.cli(self.pkg, command)
            self.assertEqual((0, "accepted", True, True, 3), (code, payload["status"], payload["valid"], payload["legacy"], payload["schema_version"]), payload)
        self.assertEqual(before, path.read_bytes())

    def test_an_open_schema_3_record_is_readable_with_a_conversion_hint(self):
        self.legacy("awaiting-acceptance")
        code, payload = self.repo.cli(self.pkg, "inspect")
        self.assertEqual((0, "awaiting-acceptance"), (code, payload["status"]))
        self.assertIn("sdp-migrate", payload["next"])

    def test_an_accepted_record_without_a_named_human_is_reported_invalid(self):
        self.legacy(decided_by="sdp.orchestrator")
        code, payload = self.repo.cli(self.pkg, "inspect")
        self.assertEqual((1, "invalid_record"), (code, payload["error"]))

    def test_commands_that_would_write_refuse_a_schema_3_record_and_leave_it_alone(self):
        path = self.legacy("awaiting-acceptance")
        before = path.read_bytes()
        attempts = (
            ("next",), ("approve", "--by", HUMAN),
            ("transition", "--to", "accepted", "--decided-by", HUMAN, "--expected-revision", "0"),
            ("result", "--stage", "developer", "--verdict", "pass", "--expected-revision", "0"),
            ("raise-profile", "--to", "Compliance", "--expected-revision", "0"),
        )
        for args in attempts:
            with self.subTest(command=args[0]):
                code, payload = self.repo.cli(self.pkg, *args)
                self.assertEqual((1, "legacy_record"), (code, payload["error"]), payload)
                self.assertIn("sdp-migrate", payload["message"])
        self.assertEqual(before, path.read_bytes())

    def test_accepted_schema_3_packages_still_count_for_feature_progress_and_prerequisites(self):
        first = self.repo.package("f-DP-1", "stories: [STORY-1]\n")
        self.legacy("accepted", first)
        self.all_gates_approved()
        payload = self.fnext()
        self.assertEqual((["STORY-1"], ["STORY-2"]), (payload["stories_done"], payload["available_stories"]))
        second = self.repo.package("f-DP-2", "sequenced_after: [f-DP-1]\n")
        self.approve(second)
        code, payload = self.move("delivering", second, caps=CAPS)
        self.assertEqual((0, "delivering"), (code, payload["status"]), payload)

    def test_the_schema_4_validator_message_for_a_schema_3_shape_still_says_migrate(self):
        record = sdp.new_record("p", "bug", "Lean", {"profile_floor": "Lean", "epic_security_policy": "risk-based", "mandatory_stages": []})
        record["schema_version"] = 3
        self.assertTrue(any("migrate" in item for item in sdp.validate_structure(record)))


class DeliverActionTests(tv.Base):
    def next(self, *extra):
        code, payload = self.repo.cli(self.pkg, "next", "--capabilities", CAPS, *extra)
        self.assertEqual(0, code, payload)
        return payload

    def revision(self):
        return str(self.repo.revision(self.pkg))

    def test_bare_deliver_approves_the_exact_plan_the_human_reviewed(self):
        payload = self.next()
        self.assertEqual(("await-plan-approval", "human"), (payload["action"], payload["actor"]))
        shown = payload["plan_fingerprint"]
        plan = self.repo.root / self.pkg / "PLAN.md"
        tv.write_lf(plan, plan.read_text() + "Added after review.\n")
        code, refused = self.repo.cli(self.pkg, "approve", "--by", HUMAN, "--expect-plan-fingerprint", shown)
        self.assertEqual((1, "plan_changed"), (code, refused["error"]))
        shown = self.next()["plan_fingerprint"]
        self.assertEqual(0, self.repo.cli(self.pkg, "approve", "--by", HUMAN, "--expect-plan-fingerprint", shown)[0])
        self.assertEqual("start-delivery", self.next()["action"])

    def test_an_already_approved_plan_is_recorded_with_its_own_approver(self):
        plan = self.repo.root / self.pkg / "PLAN.md"
        tv.write_lf(plan, plan.read_text().replace("status: draft", "status: approved").replace(
            "approved_by: pending", f"approved_by: {HUMAN}").replace("approved_at: pending", "approved_at: 2026-11-27"))
        payload = self.next()
        self.assertEqual(("approve-plan", HUMAN), (payload["action"], payload["approved_by"]))

    def test_compliance_requested_with_the_first_approval_requires_every_stage(self):
        self.approve(None, "--profile", "Compliance")
        self.assertEqual(0, self.move("delivering", caps=CAPS)[0])
        self.pass_all()
        payload = self.next()
        self.assertEqual(("run-stage", "security"), (payload["action"], payload["stage"]), payload)

    def test_compliance_can_be_raised_later_and_never_lowered(self):
        self.start()
        self.pass_all()
        self.assertEqual("request-acceptance", self.next()["action"])
        code, payload = self.repo.cli(self.pkg, "raise-profile", "--to", "Compliance", "--expected-revision", self.revision())
        self.assertEqual((0, "Compliance"), (code, payload["profile"]), payload)
        self.assertEqual(("run-stage", "security"), (self.next()["action"], self.next()["stage"]))
        code, payload = self.repo.cli(self.pkg, "raise-profile", "--to", "Lean", "--expected-revision", self.revision())
        self.assertEqual((1, "profile_lowering"), (code, payload["error"]))
        revision = self.revision()
        code, payload = self.repo.cli(self.pkg, "raise-profile", "--to", "Compliance", "--expected-revision", revision)
        self.assertEqual((0, int(revision)), (code, payload["state_revision"]))

    def test_the_profile_cannot_be_raised_while_awaiting_acceptance_or_after_a_decision(self):
        self.reach_awaiting()
        code, payload = self.repo.cli(self.pkg, "raise-profile", "--to", "Compliance", "--expected-revision", self.revision())
        self.assertEqual((1, "invalid_transition"), (code, payload["error"]))
        self.assertEqual(0, self.move("accepted", decided_by=HUMAN)[0])
        code, payload = self.repo.cli(self.pkg, "raise-profile", "--to", "Compliance", "--expected-revision", self.revision())
        self.assertEqual((1, "terminal_state"), (code, payload["error"]))

    def test_resume_continues_from_what_the_record_and_working_tree_say(self):
        self.start()
        self.repo.edit("work\n")
        self.assertEqual(0, self.result("developer")[0])
        payload = self.next()
        self.assertEqual(("run-stage", "reviewer"), (payload["action"], payload["stage"]))
        self.assertEqual(0, self.result("reviewer", "fail", findings=["High: wrong"])[0])
        self.assertEqual("changes-requested", self.repo.record(self.pkg)["delivery_status"])
        self.assertEqual("resume-delivery", self.next()["action"])

    def test_inspect_and_next_never_change_the_record(self):
        self.reach_awaiting()
        path = self.repo.root / self.pkg / "DELIVERY-RUN.json"
        before = path.read_bytes()
        code, payload = self.repo.cli(self.pkg, "inspect")
        self.assertEqual((0, "awaiting-acceptance", ["developer", "reviewer"]), (code, payload["status"], payload["required_stages"]))
        self.assertEqual("await-human-decision", self.next()["action"])
        self.assertEqual(before, path.read_bytes())

    def test_reject_records_a_named_humans_decision_and_an_agent_cannot_reject(self):
        self.reach_awaiting()
        code, payload = self.move("rejected", decided_by="sdp.reviewer", reason="no")
        self.assertEqual((1, "human_required"), (code, payload["error"]))
        self.assertEqual(0, self.move("rejected", decided_by=HUMAN, reason="wrong outcome")[0])
        record = self.repo.record(self.pkg)
        self.assertEqual(("rejected", "rejected", HUMAN), (record["delivery_status"], record["acceptance"]["decision"], record["acceptance"]["decided_by"]))
        self.assertEqual("done", self.next()["action"])

    def test_a_correction_after_the_brief_needs_a_named_human_and_returns_to_repair(self):
        self.reach_awaiting()
        code, payload = self.move("changes-requested", reason="rename the greeting")
        self.assertEqual((1, "human_required"), (code, payload["error"]))
        self.assertEqual(0, self.move("changes-requested", decided_by=HUMAN, reason="rename the greeting")[0])
        self.assertEqual(1, self.repo.record(self.pkg)["human_corrections"])
        self.assertEqual("resume-delivery", self.next()["action"])


if __name__ == "__main__":
    unittest.main()
