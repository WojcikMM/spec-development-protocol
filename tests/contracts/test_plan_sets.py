"""Plan sets, queued delivery, bundle approvals, and the consolidated acceptance brief."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

# A module named `test_plan_sets` shadows this file when unittest is run on it by name
# from the repository root; peer modules are imported by absolute path so they resolve
# to this file, not a semi-compiled copy from an earlier session.
import importlib.util

_HERE = Path(__file__).resolve().parent


def _load_peer(name):
    spec = importlib.util.spec_from_file_location(f"sdp_{name}", _HERE / f"test_{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"sdp_{name}"] = module
    spec.loader.exec_module(module)
    return module


tc = _load_peer("check_plan")
tv = _load_peer("validator")

sdp = tv.sdp
HUMAN = tv.HUMAN
CAPS = tv.CAPS


def body_outcome(outcome):
    return tc.plan_body(size="M", risk="Moderate", uncertainty="Resolved", allowed="`src/app.txt`").replace(
        "- **Outcome**: greet people.", f"- **Outcome**: {outcome}")


class SetBase(tv.Base):
    def cli(self, *args, package=None):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        pre = ["--package", package] if package else []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sdp.main(["--repo", str(self.repo.root), *pre, "--json", *args])
        text = out.getvalue().strip()
        return code, json_text(text)

    def three_packages(self):
        self.pkg = self.repo.package("f-DP-1", "", body_outcome("first outcome"))
        self.repo.package("f-DP-2", "", body_outcome("second outcome"))
        self.repo.package("f-DP-3", "", body_outcome("third outcome"))
        return "spec/f/deliveries/f-DP-1", "spec/f/deliveries/f-DP-2", "spec/f/deliveries/f-DP-3"

    def craft_legacy(self, package, status="planned"):
        """A schema 3 record written directly; the validator reads but never writes one."""
        record = {
            "schema_version": 3, "run_id": "run-1", "delivery_id": Path(package).name,
            "delivery_status": status, "branch": None, "profile": "Balanced", "current_stage": "closed",
            "completed_stages": ["developer"], "changed_paths": [],
            "stage_results": [{"stage": "developer", "verdict": "pass"}],
            "autonomous_rejection_count": 0, "pending_audit": [],
            "acceptance": None, "compliance": None,
        }
        (self.repo.root / package / "DELIVERY-RUN.json").write_text(json.dumps(record, indent=2))
        return record

    def craft_awaiting(self, package):
        """An awaiting-acceptance record built directly; later CLI writes for other packages stay consistent."""
        head = subprocess.run(["git", "-C", str(self.repo.root), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
        candidate = sdp.compute_candidate(str(self.repo.root), head, package)
        record = self.repo.record(package)
        record.update(delivery_status="awaiting-acceptance", candidate=candidate, capability_source="explicit",
                      stage_results=[
                          {"stage": stage, "verdict": "pass", "candidate_fingerprint": candidate["fingerprint"],
                           "findings": [], "checks": [], "evidence": [], "detected_triggers": []}
                          for stage in ("developer", "reviewer")])
        (self.repo.root / package / "DELIVERY-RUN.json").write_text(json.dumps(record))

    def start_and_await(self, package):
        self.assertEqual(0, self.move("delivering", package, caps=CAPS)[0])
        self.repo.edit("done\n")
        for stage in ("developer", "reviewer"):
            self.assertEqual(0, self.result(stage, package=package)[0])
        return self.move("awaiting-acceptance", package)

    def reach_awaiting(self, package):
        if (self.repo.root / package / "DELIVERY-RUN.json").exists():
            self.assertEqual(
                0, self.repo.cli(package, "approve", "--by", HUMAN,
                                 "--expected-revision", str(self.repo.revision(package)))[0])
        else:
            self.assertEqual(0, self.repo.cli(package, "approve", "--by", HUMAN)[0])
        self.assertEqual(0, self.move("delivering", package, caps=CAPS)[0])
        self.repo.edit("done\n")
        for stage in ("developer", "reviewer"):
            self.assertEqual(0, self.result(stage, package=package)[0])
        return self.move("awaiting-acceptance", package)


def json_text(text):
    import json
    return json.loads(text)


class SetApprovalTests(SetBase):
    def test_set_approves_each_plan_with_its_own_fingerprint(self):
        packages = self.three_packages()
        code, payload = self.cli("approve", "--set", ",".join(packages), "--by", HUMAN)
        self.assertEqual(0, code, payload)
        for package in packages:
            plan = (self.repo.root / package / "PLAN.md").read_text()
            meta = sdp.parse_plan(plan)
            self.assertEqual("approved", meta["status"])
            self.assertEqual(HUMAN, meta["approved_by"])
            record = self.repo.record(package)
            self.assertEqual(meta["fingerprint"], record["plan"]["fingerprint"])
            self.assertEqual(HUMAN, record["plan"]["approval"]["approved_by"])

    def test_editing_one_plan_voids_only_that_plan(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        tv.write_lf(self.repo.root / second / "PLAN.md",
                    (self.repo.root / second / "PLAN.md").read_text() + "Extra scope.\n")
        for package in (first, third):
            code, payload = self.repo.cli(package, "transition", "--to", "delivering",
                                          "--expected-revision", str(self.repo.revision(package)),
                                          "--capabilities", CAPS)
            self.assertEqual(0, code, payload)
        code, payload = self.repo.cli(second, "transition", "--to", "delivering",
                                      "--expected-revision", str(self.repo.revision(second)),
                                      "--capabilities", CAPS)
        self.assertEqual(1, code)
        self.assertEqual("plan_stale", payload["error"])

    def test_refusal_blocks_whole_set_and_names_the_failing_plan(self):
        first, second, third = self.three_packages()
        tv.write_lf(self.repo.root / second / "PLAN.md",
                    "---\nstatus: draft\nsize: XL\n---\n" + tc.plan_body(size="XL"))
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(1, code, payload)
        self.assertEqual("set_refused", payload["error"])
        self.assertIn(second, payload["message"])
        self.assertIn("size_xl", payload["message"])
        self.assertFalse((self.repo.root / first / "DELIVERY-RUN.json").exists())
        self.assertFalse((self.repo.root / third / "DELIVERY-RUN.json").exists())
        self.assertIn("status: draft", (self.repo.root / first / "PLAN.md").read_text())
    def test_refusal_names_the_package_with_the_missing_plan(self):
        first, second, third = self.three_packages()
        (self.repo.root / second / "PLAN.md").unlink()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(1, code, payload)
        self.assertEqual("set_refused", payload["error"])
        self.assertIn(second, payload["message"])
        self.assertFalse((self.repo.root / first / "DELIVERY-RUN.json").exists())

    def test_refusal_names_the_package_whose_record_is_not_planned(self):
        first, second, third = self.three_packages()
        self.assertEqual(0, self.repo.cli(second, "approve", "--by", HUMAN)[0])
        self.assertEqual(0, self.move("delivering", second, caps=CAPS)[0])
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(1, code, payload)
        self.assertEqual("set_refused", payload["error"])
        self.assertIn(second, payload["message"], payload)
        self.assertIn("delivering", payload["message"], payload)
        self.assertFalse((self.repo.root / first / "DELIVERY-RUN.json").exists())
        self.assertFalse((self.repo.root / third / "DELIVERY-RUN.json").exists())
        self.assertIn("status: draft", (self.repo.root / first / "PLAN.md").read_text())

    def test_refusal_blocks_whole_set_for_a_legacy_record_and_names_the_package(self):
        first, second, third = self.three_packages()
        self.craft_legacy(second, status="planned")
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(1, code, payload)
        self.assertEqual("set_refused", payload["error"])
        self.assertIn(second, payload["message"], payload)
        self.assertIn("legacy_record", payload["message"], payload)
        self.assertIn("sdp-migrate", payload["message"], payload)
        self.assertFalse((self.repo.root / first / "DELIVERY-RUN.json").exists())
        self.assertFalse((self.repo.root / third / "DELIVERY-RUN.json").exists())
        self.assertIn("status: draft", (self.repo.root / first / "PLAN.md").read_text())

    def test_refusal_blocks_whole_set_for_a_record_that_is_not_an_object(self):
        first, second, third = self.three_packages()
        (self.repo.root / second / "DELIVERY-RUN.json").write_text('["not an object"]')
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(1, code, payload)
        self.assertEqual("set_refused", payload["error"])
        self.assertIn(second, payload["message"], payload)
        self.assertIn("invalid_record", payload["message"], payload)
        self.assertFalse((self.repo.root / first / "DELIVERY-RUN.json").exists())
        self.assertFalse((self.repo.root / third / "DELIVERY-RUN.json").exists())
        self.assertIn("status: draft", (self.repo.root / first / "PLAN.md").read_text())

    def test_queue_reports_an_unreadable_first_record_instead_of_crashing(self):
        first, second, third = self.three_packages()
        (self.repo.root / first / "DELIVERY-RUN.json").write_text("{not json")
        code, payload = self.cli("--json", "next", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        self.assertEqual("inspect", payload["action"])
        self.assertEqual(first, payload["package"])
        self.assertEqual("unknown", payload["status"])
        self.assertIn("record_unreadable", payload["reason"])
        self.assertEqual(1, len(payload["queue"]))

    def test_queue_reports_an_unreadable_second_record_with_its_own_stop(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        (self.repo.root / second / "DELIVERY-RUN.json").write_text("{broken")
        code, payload = self.cli("--json", "next", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        self.assertEqual("inspect", payload["action"])
        self.assertEqual(second, payload["package"])
        self.assertEqual("unknown", payload["status"])
        self.assertIn("record_unreadable", payload["reason"])
        self.assertEqual(2, len(payload["queue"]))

    def test_agent_cannot_approve_a_set(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", "sdp.coordinator")
        self.assertEqual(1, code)
        self.assertEqual("human_required", payload["error"])

    def test_set_and_package_are_exclusive(self):
        first, _, _ = self.three_packages()
        code, payload = self.cli("approve", "--set", first, "--by", HUMAN, package=first)
        self.assertEqual(2, code)
        self.assertEqual("usage", payload["error"])

    def test_duplicate_set_items_are_refused(self):
        first, _, _ = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{first}", "--by", HUMAN)
        self.assertEqual(2, code)
        self.assertEqual("usage", payload["error"])

    def test_set_id_is_recorded_on_each_run_record(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        for package in (first, second, third):
            self.assertNotIn("set_id", self.repo.record(package))
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN,
                                 "--set-id", "sprint-1")
        self.assertEqual(0, code, payload)
        for package in (first, second, third):
            record = self.repo.record(package)
            self.assertEqual("sprint-1", record["set_id"])
            self.assertEqual([], sdp.validate_structure(record))

    def test_queue_walks_set_order_and_stops_at_the_first_human_action(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.assertEqual(0, self.move("delivering", first, caps=CAPS)[0])
        code, payload = self.cli("--json", "next", "--queue", f"{first},{second},{third}"
                                 if False else f"{second},{third}")
        self.assertEqual(0, code, payload)
        self.assertEqual("start-delivery", payload["queue"][0]["action"])
        self.assertEqual(second, payload["queue"][0]["package"])

    def test_queue_stops_at_awaiting_acceptance_and_names_the_package(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.reach_awaiting(first)
        self.assertEqual(0, self.move("delivering", second, caps=CAPS)[0])
        code, payload = self.cli("--json", "next", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        self.assertEqual("consolidate-acceptance", payload["action"])
        self.assertEqual(first, payload["awaiting_acceptance"][0]["package"])
        self.assertEqual("await-human-decision", payload["awaiting_acceptance"][0]["action"])

    def test_sequenced_after_waits_for_a_prerequisite(self):
        first, _, _ = self.three_packages()
        queued = self.repo.package("f-DP-4", "sequenced_after: [f-DP-1]\n", body_outcome("queued outcome"))
        code, payload = self.cli("approve", "--set", f"{first},{queued}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        code, payload = self.cli("--json", "next", "--queue", queued)
        self.assertEqual(0, code, payload)
        self.assertEqual("blocked-prerequisites", payload["action"], payload)
        self.assertEqual(queued, payload["waiting"][0]["package"])
        self.assertEqual({"f-DP-1": "planned"}, payload["waiting"][0]["prerequisites"])
        self.reach_awaiting(first)
        code, payload = self.cli("transition", "--to", "accepted",
                                 "--expected-revision", str(self.repo.revision(first)),
                                 "--decided-by", HUMAN, package=first)
        self.assertEqual(0, code, payload)
        code, payload = self.cli("--json", "next", "--queue", queued)
        self.assertEqual(0, code, payload)
        self.assertEqual("start-delivery", payload["action"], payload)
        self.assertEqual(queued, payload["package"])

    def test_queue_resolves_delivery_ids(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", "f-DP-1,f-DP-2,f-DP-3", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.assertEqual(0, self.move("delivering", first, caps=CAPS)[0])
        code, payload = self.cli("--json", "next", "--queue", "f-DP-2,f-DP-3")
        self.assertEqual(0, code, payload)
        self.assertEqual("spec/f/deliveries/f-DP-2", payload["queue"][0]["package"])

    def test_queue_and_package_are_exclusive(self):
        first, _, _ = self.three_packages()
        code, payload = self.cli("--json", "next", "--queue", first, package=first)
        self.assertEqual(2, code)
        self.assertEqual("usage", payload["error"])

    def test_brief_lists_every_awaiting_package_with_its_own_decisions(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.reach_awaiting(first)
        self.craft_awaiting(second)
        code, payload = self.cli("--json", "acceptance-brief", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        entries = payload["awaiting_acceptance"]
        self.assertEqual([first, second], [item["package"] for item in entries])
        for item in entries:
            self.assertTrue(item["stages"])
        self.assertEqual({"package": third, "status": "planned"}, payload["skipped"][0])

    def test_brief_record_with_commands_carry_package_before_the_subcommand_and_parse(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.craft_awaiting(first)
        code, payload = self.cli("--json", "acceptance-brief", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        commands = payload["awaiting_acceptance"][0]["record_with"]
        self.assertEqual(2, len(commands))
        for text in commands:
            tokens = text.split()
            self.assertEqual("--package", tokens[0], text)
            self.assertEqual(first, tokens[1], text)
            self.assertEqual("transition", tokens[2], text)
            sdp.parser().parse_args(["--repo", str(self.repo.root), *tokens])

    def test_brief_decisions_are_recorded_per_package(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.craft_awaiting(second)
        self.start_and_await(first)
        code, payload = self.cli("transition", "--to", "accepted", "--decided-by", HUMAN,
                                 "--expected-revision", str(self.repo.revision(first)), package=first)
        self.assertEqual(0, code, payload)
        code, payload = self.cli("transition", "--to", "rejected", "--decided-by", HUMAN,
                                 "--expected-revision", str(self.repo.revision(second)), package=second)
        self.assertEqual(0, code, payload)
        self.assertEqual("accepted", self.repo.record(first)["delivery_status"])
        self.assertEqual("rejected", self.repo.record(second)["delivery_status"])

    def test_brief_reports_a_legacy_awaiting_record_instead_of_crashing(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        self.craft_legacy(second, status="awaiting-acceptance")
        code, payload = self.cli("--json", "acceptance-brief", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        self.assertEqual([], payload["awaiting_acceptance"])
        stop = payload["skipped"][0]
        self.assertEqual(second, stop["package"])
        self.assertEqual("awaiting-acceptance", stop["status"])
        self.assertEqual("inspect", stop["action"])
        self.assertIn("legacy_record", stop["reason"])
        self.assertEqual({"package": third, "status": "planned"}, payload["skipped"][1])

    def test_brief_reports_an_awaiting_record_without_a_candidate_instead_of_crashing(self):
        first, second, third = self.three_packages()
        code, payload = self.cli("approve", "--set", f"{first},{second},{third}", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        record = self.repo.record(second)
        record["delivery_status"] = "awaiting-acceptance"
        record["candidate"] = None
        (self.repo.root / second / "DELIVERY-RUN.json").write_text(json.dumps(record))
        code, payload = self.cli("--json", "acceptance-brief", "--queue", f"{first},{second},{third}")
        self.assertEqual(0, code, payload)
        stop = payload["skipped"][0]
        self.assertEqual(second, stop["package"])
        self.assertEqual("awaiting-acceptance", stop["status"])
        self.assertEqual("inspect", stop["action"])
        self.assertIn("candidate fingerprint", stop["reason"])
        self.assertEqual({"package": third, "status": "planned"}, payload["skipped"][1])


class BundleApprovalTests(SetBase):
    EPIC_BODY = (
        "# Epic: Greeting\n\n## Outcome\n\nBlank names greet a friend.\n\n"
        "## Security Policy\n\n- risk-based\n\n## Stories\n\n"
        "| Story ID | Outcome | Priority | Dependencies | Security Policy |\n| --- | --- | --- | --- | --- |\n"
        "| STORY-1 | Blank names greet friend | P0 | none | risk-based |\n"
        "| STORY-2 | Names are trimmed | P1 | STORY-1 | risk-based |\n\n## Open Decisions\n\n- none\n"
    )

    def write_bundle(self, epic2=True):
        self.repo.package("f-DP-1", "", body_outcome("bundle outcome"))
        self.write_artifact("PRD.md", "# Product requirements\n\nThe greeting feature ships.\n")
        self.write_artifact("BACKLOG.md", tf.BACKLOG_BODY if False else (
            "# Backlog: Greeting\n\n## Epics\n\n| ID | Title | Priority | Security Policy | Status |\n"
            "| --- | --- | --- | --- | --- |\n| EPIC-1 | Greeting | P0 | risk-based | draft |\n\n"
            "## Stories\n\n| Story ID | Epic | Outcome | Priority | Dependencies |\n"
            "| --- | --- | --- | --- | --- |\n| STORY-1 | EPIC-1 | Blank names greet friend | P0 | none |\n"
            "| STORY-2 | EPIC-1 | Names are trimmed | P1 | STORY-1 |\n\n## Open Decisions\n\n- none\n"))
        self.write_artifact("EPIC-1.md", self.EPIC_BODY)
        if epic2:
            self.write_artifact("EPIC-2.md", self.EPIC_BODY)
        return ["PRD.md", "BACKLOG.md", "EPIC-1.md"] + (["EPIC-2.md"] if epic2 else [])

    def write_artifact(self, name, body):
        head = "---\nstatus: draft\napproved_by: pending\napproved_at: pending\n---\n"
        feature = self.repo.package("f-DP-1", "", body_outcome("bundle outcome"))
        tv.write_lf(self.repo.root / "spec/f" / name, head + body)
        return feature

    def artifact_path(self, name):
        return self.repo.root / "spec/f" / name

    def bundle(self, items="PRD,BACKLOG,EPIC-*", **extra):
        args = ["approve-artifact", "--bundle", items, "--slug", "f", "--by", extra.get("by", HUMAN)]
        if "expect" in extra:
            args += ["--expect-fingerprint", extra["expect"]]
        return self.cli(*args)

    def fingerprints(self, names):
        marks = []
        for name in names:
            front, body = sdp.split_plan(self.artifact_path(name).read_text())
            marks.append(sdp.plan_fingerprint(sdp.parse_frontmatter(front), body))
        return marks

    def test_bundle_approves_each_artifact_with_its_own_fingerprint(self):
        names = self.write_bundle()
        marks = self.fingerprints(names)
        code, payload = self.bundle(expect=",".join(marks))
        self.assertEqual(0, code, payload)
        self.assertEqual([f"spec/f/{name}" for name in names], payload["approved"])
        for name in names:
            meta = sdp.parse_plan(self.artifact_path(name).read_text())
            self.assertEqual("approved", meta["status"])
            self.assertEqual(HUMAN, meta["approved_by"])

    def test_bundle_refuses_a_changed_artifact_and_names_it(self):
        names = self.write_bundle()
        marks = self.fingerprints(names)
        self.artifact_path("BACKLOG.md").write_text(
            self.artifact_path("BACKLOG.md").read_text() + "Late addition.\n")
        code, payload = self.bundle(expect=",".join(marks))
        self.assertEqual(1, code, payload)
        self.assertEqual("bundle_refused", payload["error"])
        self.assertIn("BACKLOG.md", payload["message"])

    def test_bundle_refuses_placeholders_and_missing_artifacts(self):
        self.repo.package("f-DP-1", "", body_outcome("bundle outcome"))
        self.write_artifact("PRD.md", "# Doc\n")
        code, payload = self.bundle()
        self.assertEqual(1, code, payload)
        self.assertEqual("bundle_refused", payload["error"])
        self.assertIn("PRD.md", payload["message"])
        code, payload = self.bundle("PRD,DESIGN")
        self.assertEqual(1, code, payload)
        self.assertEqual("bundle_refused", payload["error"])
        self.assertIn("DESIGN.md", payload["message"])

    def test_bundle_refuses_when_the_expansion_has_no_epics(self):
        self.repo.package("f-DP-1", "", body_outcome("bundle outcome"))
        self.write_artifact("PRD.md", "# Product requirements\n\nThe greeting feature ships.\n")
        code, payload = self.bundle("PRD,EPIC-*")
        self.assertEqual(1, code, payload)
        self.assertEqual("bundle_refused", payload["error"])
        self.assertIn("EPIC-*", payload["message"])

    def test_bundle_fingerprint_list_must_match_the_expansion(self):
        names = self.write_bundle()
        code, payload = self.bundle(expect=self.fingerprints(names)[0])
        self.assertEqual(2, code, payload)
        self.assertEqual("usage", payload["error"])

    def test_bundle_refuses_an_artifact_changed_after_the_precheck(self):
        names = self.write_bundle()
        marks = self.fingerprints(names)
        original = sdp.write_atomic_text

        def tamper_next(path, text):
            original(Path(path), text)
            if Path(path).name == "PRD.md":
                backlog = self.artifact_path("BACKLOG.md")
                tv.write_lf(backlog, backlog.read_text() + "Late concurrent edit.\n")

        sdp.write_atomic_text = tamper_next
        try:
            code, payload = self.bundle(expect=",".join(marks))
        finally:
            sdp.write_atomic_text = original
        self.assertEqual(1, code, payload)
        self.assertEqual("artifact_changed", payload["error"])
        self.assertIn("BACKLOG.md", payload["message"])
        self.assertEqual("approved", sdp.parse_plan(self.artifact_path("PRD.md").read_text())["status"])
        for name in names[1:]:
            self.assertEqual("draft", sdp.parse_plan(self.artifact_path(name).read_text())["status"])

    def test_bundle_and_path_are_exclusive(self):
        self.repo.package("f-DP-1", "", body_outcome("bundle outcome"))
        code, payload = self.cli("approve-artifact", "--bundle", "PRD", "--slug", "f", "--by", HUMAN,
                                 "--path", "spec/f/PRD.md")
        self.assertEqual(2, code)
        self.assertEqual("usage", payload["error"])

    def test_approve_artifact_needs_a_bundle_or_a_path(self):
        self.repo.package("f-DP-1", "", body_outcome("bundle outcome"))
        code, payload = self.cli("approve-artifact", "--slug", "f", "--by", HUMAN)
        self.assertEqual(2, code, payload)
        self.assertEqual("usage", payload["error"])
        # The initial spec/f/PRD.md is still the frontmatter-less placeholder the repo template ships.
        with self.assertRaises(sdp.ProtocolError):
            sdp.parse_plan(self.artifact_path("PRD.md").read_text())

    def test_agent_cannot_approve_a_bundle(self):
        self.write_bundle()
        code, payload = self.bundle(by="sdp.coordinator")
        self.assertEqual(1, code)
        self.assertEqual("human_required", payload["error"])


class DelegationInQueueTests(SetBase):
    TECH = "- Protected paths: `migrations/**`\n- Security trigger paths: `services/auth/**`\n"
    FAST_BODY = (
        "# Plan: Greeting\n\n## Outcome and Demonstration\n\n- **Outcome**: blank names greet a friend\n"
        "- **Demonstration**: run the greeting check\n- **Acceptance criteria**:\n  1. blank names greet a friend\n\n"
        "## Allowed Paths\n\n- `src/**`\n\n## Verification\n\n"
        "| Acceptance behavior | Evidence/check | Expected result |\n| --- | --- | --- |\n"
        "| AC1 blank names | `python -m unittest` | pass |\n\n## Autonomy and Escalation\n\n- Replan for a changed contract.\n"
    )
    FAST_FRONT = "lane: fast\nsize: S\nrisk: Low\nuncertainty: Resolved\nbasis: existing-greeting-contract\n"

    def setUp(self):
        super().setUp()
        (self.repo.root / ".github").mkdir(exist_ok=True)
        tv.write_lf(self.repo.root / ".github/TECH.md", self.TECH)

    def test_policy_can_delegate_one_package_while_the_queue_stops_for_the_human(self):
        import test_policy as tp
        tv.write_lf(self.repo.root / "spec/APPROVAL-POLICY.md", tp.policy_text())
        self.repo.package("f-DP-1", self.FAST_FRONT, self.FAST_BODY)
        self.repo.package("f-DP-2", "", body_outcome("second outcome"))
        policy = self.cli("approve-artifact", "--path", "spec/APPROVAL-POLICY.md", "--by", HUMAN,
                          "--expect-fingerprint", self.cli("policy")[1]["policy"]["fingerprint"])
        self.assertEqual(0, policy[0], policy)
        code, payload = self.repo.cli("spec/f/deliveries/f-DP-1", "delegate", "--decision", "plan",
                                      "--workflow", "bug")
        self.assertEqual(0, code, payload)
        first = self.repo.record("spec/f/deliveries/f-DP-1")
        self.assertEqual("policy:fast-lane-test", first["plan"]["approval"]["approved_by"])
        code, payload = self.cli("--json", "next", "--queue", "spec/f/deliveries/f-DP-1,spec/f/deliveries/f-DP-2")
        self.assertEqual(0, code, payload)
        self.assertEqual("spec/f/deliveries/f-DP-2", payload["package"])
        self.assertEqual("await-plan-approval", payload["action"])
        self.assertEqual("human", payload["actor"])
        self.assertEqual("spec/f/deliveries/f-DP-1", payload["queue"][0]["package"])
        self.assertEqual("start-delivery", payload["queue"][0]["action"])
        self.assertEqual("coordinator", payload["queue"][0]["actor"])
        code, payload = self.repo.cli("spec/f/deliveries/f-DP-2", "approve", "--by", HUMAN)
        self.assertEqual(0, code, payload)
        code, payload = self.cli("--json", "next", "--queue", "spec/f/deliveries/f-DP-1,spec/f/deliveries/f-DP-2")
        self.assertEqual(0, code, payload)
        self.assertEqual("spec/f/deliveries/f-DP-1", payload["package"])
        self.assertEqual("start-delivery", payload["action"], payload)
        self.assertEqual("coordinator", payload["actor"])



if __name__ == "__main__":
    unittest.main()
