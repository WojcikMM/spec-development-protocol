"""Delegated approval: the human-approved policy, its eligibility rules, forged delegation, the digest, and the local commit."""

import copy
import datetime
import json
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.dont_write_bytecode = True
import test_feature as tf  # noqa: E402
import test_validator as tv  # noqa: E402

sdp = tv.sdp
HUMAN = tv.HUMAN
CAPS = tv.CAPS
ROOT = Path(__file__).resolve().parents[2]
POLICY = "spec/APPROVAL-POLICY.md"
TECH = "- Protected paths: `migrations/**`\n- Security trigger paths: `services/auth/**`\n"
FAST_FRONT = tf.FAST + "basis: existing-greeting-contract\n"
LIGHT_FRONT = "gates: lightweight\nbasis: existing-greeting-contract\n"
FAST_BODY = """# Plan: Greeting

## Outcome and Demonstration

- **Outcome**: blank names greet a friend
- **Demonstration**: run the greeting check
- **Acceptance criteria**:
  1. blank names greet a friend

## Allowed Paths

- `src/**`

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| AC1 blank names | `python -m unittest` | pass |

## Autonomy and Escalation

- Replan for a changed contract.
"""
FULL_BODY = """# Plan: Greeting

## Outcome and Demonstration

- **Outcome**: blank names greet a friend
- **Demonstration**: run the greeting check
- **Acceptance criteria**:
  1. blank names greet a friend

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | {size} |
| Risk | {risk} |
| Uncertainty | {uncertainty} |

## Change Boundary

- **Allowed paths**:
  - `{allowed}`

## Work

1. Implement it.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| AC1 blank names | {evidence} | pass |

## Autonomy and Escalation

- Replan for a changed contract.
"""


def full_plan(size="S", risk="Low", uncertainty="Resolved", allowed="src/**", evidence="`python -m unittest`"):
    return FULL_BODY.format(size=size, risk=risk, uncertainty=uncertainty, allowed=allowed, evidence=evidence)


def instant(delta=datetime.timedelta(0)):
    moment = datetime.datetime.now(datetime.timezone.utc) + delta
    return moment.replace(microsecond=0).isoformat()


def policy_fields(**overrides):
    fields = {
        "policy_id": "fast-lane-test",
        "expires_at": instant(datetime.timedelta(days=30)),
        "max_auto_accepts": "3",
        "auto_plan_sizes": "[S]",
        "auto_plan_risks": "[Low]",
        "auto_plan_uncertainty": "[Resolved]",
        "auto_profiles": "[Lean, Balanced]",
        "auto_accept_max_severity": "Low",
        "auto_accept_max_repairs": "0",
        "never_delegate_paths": "[.github/workflows/**, db/migrations/**, secrets/**]",
        "never_delegate_changes": "[public-contract, dependency, data-boundary, destructive, release]",
        "on_accept": "none",
    }
    fields.update(overrides)
    return fields


def policy_text(drop=(), extra="", body="\n# Approval Policy\n\nTest policy.\n", **overrides):
    fields = policy_fields(**overrides)
    lines = ["status: draft", "approved_by: pending", "approved_at: pending", "approved_fingerprint: pending"]
    lines += [f"{key}: {value}" for key, value in fields.items() if key not in drop]
    return "---\n" + "\n".join(lines) + "\n" + extra + "---\n" + body


def git_out(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


class PolicyBase(tf.FeatureBase):
    def setUp(self):
        super().setUp()
        self.pkg = self.repo.package("f-DP-1", FAST_FRONT, FAST_BODY)
        (self.repo.root / ".github").mkdir(exist_ok=True)
        tv.write_lf(self.repo.root / ".github/TECH.md", TECH)
        self.write_policy()
        self.base_committed = False

    def policy_path(self):
        return self.repo.root / POLICY

    def write_policy(self, **kwargs):
        tv.write_lf(self.policy_path(), policy_text(**kwargs))

    def policy(self):
        code, payload = self._feature_cli("policy")
        self.assertEqual(0, code, payload)
        return payload["policy"]

    def approve_policy(self, by=HUMAN, fingerprint=None):
        if fingerprint is None:
            fingerprint = self.policy().get("fingerprint", "none")
        return self._feature_cli("approve-artifact", "--path", POLICY, "--by", by, "--expect-fingerprint", fingerprint)

    def grant(self, **kwargs):
        if kwargs:
            self.write_policy(**kwargs)
        code, payload = self.approve_policy()
        self.assertEqual(0, code, payload)
        return self.policy()

    def commit_all(self):
        tv.run_git(self.repo.root, "add", "-A")
        tv.run_git(self.repo.root, "commit", "-q", "--allow-empty", "-m", "fixture")

    def reset(self):
        tv.run_git(self.repo.root, "checkout", "--", ".")
        tv.run_git(self.repo.root, "clean", "-fdq")

    def settle(self):
        if self.base_committed:
            self.reset()
        else:
            self.commit_all()
            self.base_committed = True

    def next(self, package=None):
        code, payload = self.repo.cli(package or self.pkg, "next", "--workflow", "feature", "--capabilities", CAPS)
        self.assertEqual(0, code, payload)
        return payload

    def delegate_plan(self, package=None, *extra):
        return self.repo.cli(package or self.pkg, "delegate", "--decision", "plan", "--workflow", "feature", *extra)

    def accept(self, package=None):
        package = package or self.pkg
        return self.repo.cli(package, "delegate", "--decision", "accept", "--expected-revision", str(self.repo.revision(package)))

    def set_plan(self, front, body, package=None):
        return self.repo.package((package or self.pkg).rsplit("/", 1)[1], front, body)

    def deliver_to_awaiting(self, package=None, text="done\n", reviewer_findings=(), extra=()):
        package = package or self.pkg
        self.commit_all()
        code, payload = self.delegate_plan(package)
        self.assertEqual(0, code, payload)
        self.assertEqual(0, self.move("delivering", package, caps=CAPS)[0])
        self.repo.edit(text)
        for name in extra:
            self.repo.edit("extra\n", name)
        self.assertEqual(0, self.result("developer", "pass", package)[0])
        self.assertEqual(0, self.result("reviewer", "pass", package, findings=reviewer_findings)[0])
        code, payload = self.move("awaiting-acceptance", package)
        self.assertEqual(0, code, payload)

    def crafted_awaiting(self, edit=None, mutate=None, package=None, plan_body=None):
        """An awaiting-acceptance record built directly, so one eligibility condition can fail alone."""
        package = package or self.pkg
        self.settle()
        if plan_body is not None:
            self.set_plan(FAST_FRONT, plan_body, package)
        code, payload = self.delegate_plan(package)
        self.assertEqual(0, code, payload)
        head = git_out(self.repo.root, "rev-parse", "HEAD")
        (edit or (lambda: self.repo.edit("done\n")))()
        candidate = sdp.compute_candidate(self.repo.root, head, package)
        record = self.repo.record(package)
        passing = [
            {"stage": stage, "verdict": "pass", "candidate_fingerprint": candidate["fingerprint"],
             "findings": [], "checks": [], "evidence": [], "detected_triggers": []}
            for stage in ("developer", "reviewer")
        ]
        record.update(delivery_status="awaiting-acceptance", candidate=candidate, stage_results=passing, capability_source="explicit")
        if mutate:
            mutate(record, candidate["fingerprint"])
        (self.repo.root / package / "DELIVERY-RUN.json").write_text(json.dumps(record))
        return record

    def accepted_by_policy(self):
        """A package accepted through the real commands; returns the accepted record."""
        self.deliver_to_awaiting()
        code, payload = self.accept()
        self.assertEqual(0, code, payload)
        return self.repo.record(self.pkg)


class AgentIdentityTests(unittest.TestCase):
    def test_every_spelling_of_a_policy_identity_is_not_a_human(self):
        for name in ("policy:x", "Policy:x", "POLICY: fast-lane", "policy :x", " policy:x", "policy\uff1ax", "pol\u200bicy:x", "policy:"):
            with self.subTest(name=name):
                self.assertTrue(sdp.is_agent_identity(name))
                self.assertTrue(sdp.not_a_human(name))

    def test_control_characters_never_make_a_human_name(self):
        for name in ("Ada\nstatus: approved", "Ada\tLovelace", "Ada\x00"):
            with self.subTest(name=name):
                self.assertTrue(sdp.not_a_human(name))
        self.assertFalse(sdp.not_a_human(HUMAN))

    def test_a_canonical_delegated_identity_names_its_policy(self):
        self.assertEqual("fast-lane-1", sdp.delegated_id("policy:fast-lane-1"))
        for name in ("policy:", "policy:ab", "Policy:fast-lane", "policy:a b", "ada"):
            self.assertIsNone(sdp.delegated_id(name), name)


class PolicyApprovalTests(PolicyBase):
    def test_only_a_named_human_can_approve_the_policy(self):
        fingerprint = self.policy()["fingerprint"]
        before = self.policy_path().read_bytes()
        for name in ("sdp.coordinator", "Copilot", "ci-bot", "policy:fast-lane-test", "pending", "none", "<identity>", "Ada\nstatus: approved"):
            with self.subTest(name=name):
                code, payload = self.approve_policy(name, fingerprint)
                self.assertEqual((1, "human_required"), (code, payload["error"]), payload)
        self.assertEqual(before, self.policy_path().read_bytes())

    def test_approval_binds_the_fingerprint_the_human_reviewed(self):
        self.assertEqual("fingerprint_required", self._feature_cli(
            "approve-artifact", "--path", POLICY, "--by", HUMAN)[1]["error"])
        code, payload = self.approve_policy(fingerprint="0" * 64)
        self.assertEqual("artifact_changed", payload["error"])
        self.assertEqual("unapproved", self.policy()["state"])

    def test_a_human_approval_activates_the_policy_and_stores_the_fingerprint(self):
        reviewed = self.policy()
        self.assertEqual(("unapproved", False), (reviewed["state"], reviewed["active"]))
        approved = self.grant()
        self.assertEqual(("approved", True, HUMAN, reviewed["fingerprint"]), (approved["state"], approved["active"], approved["granted_by"], approved["fingerprint"]))
        text = self.policy_path().read_text()
        self.assertIn(f"approved_fingerprint: {reviewed['fingerprint']}", text)
        self.assertEqual("policy_already_approved", self.approve_policy()[1]["error"])

    def test_any_edit_after_approval_voids_it(self):
        self.grant()
        original = self.policy_path().read_text()
        for label, edited in (
            ("field", original.replace("max_auto_accepts: 3", "max_auto_accepts: 4")),
            ("list", original.replace("[S]", "[S, M]")),
            ("body", original + "More.\n"),
            ("expiry", original.replace("expires_at: ", "expires_at: 2099-01-01T00:00:00+00:00 # ", 1)),
        ):
            with self.subTest(label):
                tv.write_lf(self.policy_path(), edited)
                view = self.policy()
                self.assertNotEqual("approved", view["state"], view)
                self.assertFalse(view["active"])
        tv.write_lf(self.policy_path(), original)
        self.assertEqual("approved", self.policy()["state"])

    def test_a_hand_written_approval_does_not_count(self):
        text = policy_text().replace("status: draft", "status: approved")
        for label, approver, stored in (
            ("agent approver", "sdp.coordinator", self.policy()["fingerprint"]),
            ("policy approver", "policy:fast-lane-test", self.policy()["fingerprint"]),
            ("no stored fingerprint", HUMAN, "pending"),
            ("wrong stored fingerprint", HUMAN, "0" * 64),
        ):
            with self.subTest(label):
                forged = text.replace("approved_by: pending", f"approved_by: {approver}").replace(
                    "approved_at: pending", f"approved_at: {instant()}").replace("approved_fingerprint: pending", f"approved_fingerprint: {stored}")
                tv.write_lf(self.policy_path(), forged)
                self.assertFalse(self.policy()["active"], self.policy())
                self.assertIn(self.policy()["state"], ("unapproved", "voided"))

    def test_the_shipped_template_is_invalid_until_a_human_fills_it_in(self):
        tv.write_lf(self.policy_path(), (ROOT / ".apm/templates/APPROVAL-POLICY.md").read_text(encoding="utf-8"))
        self.assertEqual("invalid", self.policy()["state"])
        code, payload = self.approve_policy(fingerprint="0" * 64)
        self.assertEqual("policy_invalid", payload["error"])
        filled = (ROOT / ".apm/templates/APPROVAL-POLICY.md").read_text(encoding="utf-8").replace(
            "<policy-id>", "template-check").replace(
            "<ISO instant with an offset, at most 366 days after approval>", instant(datetime.timedelta(days=30)))
        tv.write_lf(self.policy_path(), filled)
        self.assertEqual("unapproved", self.policy()["state"])

    def test_the_policy_cannot_change_while_a_delivery_is_in_progress(self):
        other = self.repo.package("f-DP-9", FAST_FRONT, FAST_BODY)
        self.write_record(other, "delivering")
        code, payload = self.approve_policy()
        self.assertEqual("delivery_in_progress", payload["error"])

    def test_expiry_must_lie_in_the_future_and_within_a_year(self):
        for label, expires, error in (
            ("past", instant(datetime.timedelta(days=-1)), "policy_expiry"),
            ("too far", instant(datetime.timedelta(days=400)), "policy_expiry"),
        ):
            with self.subTest(label):
                self.write_policy(expires_at=expires)
                self.assertEqual(error, self.approve_policy()[1]["error"])

    def test_the_policy_must_be_a_regular_file_inside_spec(self):
        target = self.repo.root / "elsewhere.md"
        tv.write_lf(target, policy_text())
        self.policy_path().unlink()
        try:
            self.policy_path().symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.assertEqual("invalid", self.policy()["state"])


class PolicyStrictnessTests(PolicyBase):
    def state(self, **kwargs):
        drop = kwargs.pop("drop", ())
        extra = kwargs.pop("extra", "")
        tv.write_lf(self.policy_path(), policy_text(drop=drop, extra=extra, **kwargs))
        return sdp.read_policy(self.repo.root)

    def test_a_valid_draft_is_unapproved_and_a_bad_field_makes_it_invalid(self):
        self.assertEqual("unapproved", self.state()["state"])
        cases = {
            "unknown key": {"extra": "delegate_everything: true\n"},
            "missing expiry": {"drop": ("expires_at",)},
            "missing path list": {"drop": ("never_delegate_paths",)},
            "unparsable expiry": {"expires_at": "tomorrow"},
            "expiry without offset": {"expires_at": "2030-01-01T00:00:00"},
            "expiry date only": {"expires_at": "2030-01-01"},
            "placeholder expiry": {"expires_at": "<ISO timestamp>"},
            "placeholder id": {"policy_id": "<policy-id>"},
            "short id": {"policy_id": "ab"},
            "id with a colon": {"policy_id": "policy:x"},
            "zero accepts": {"max_auto_accepts": "0"},
            "too many accepts": {"max_auto_accepts": "21"},
            "non-numeric accepts": {"max_auto_accepts": "many"},
            "signed accepts": {"max_auto_accepts": "+3"},
            "list as accepts": {"max_auto_accepts": "[3]"},
            "two repairs": {"auto_accept_max_repairs": "2"},
            "high severity": {"auto_accept_max_severity": "High"},
            "xl size": {"auto_plan_sizes": "[S, XL]"},
            "high risk": {"auto_plan_risks": "[High]"},
            "open uncertainty": {"auto_plan_uncertainty": "[Open]"},
            "compliance listed": {"auto_profiles": "[Lean, Compliance]"},
            "empty profiles": {"auto_profiles": "[]"},
            "scalar list": {"auto_plan_sizes": "S"},
            "repeated entry": {"auto_plan_sizes": "[S, S]"},
            "destructive dropped": {"never_delegate_changes": "[public-contract, dependency, data-boundary, release]"},
            "release dropped": {"never_delegate_changes": "[public-contract, dependency, data-boundary, destructive]"},
            "unknown change kind": {"never_delegate_changes": "[destructive, release, other]"},
            "empty never paths": {"never_delegate_paths": "[]"},
            "absolute never path": {"never_delegate_paths": "[/etc/**]"},
            "escaping never path": {"never_delegate_paths": "[../x/**]"},
            "brace never path": {"never_delegate_paths": "[{a,b}/**]"},
            "bad on_accept": {"on_accept": "push"},
            "nested yaml": {"extra": "owner:\n  name: x\n"},
            "duplicate key": {"extra": "on_accept: none\n"},
            "unclosed list": {"auto_plan_sizes": "[S"},
        }
        for label, kwargs in cases.items():
            with self.subTest(label):
                view = self.state(**kwargs)
                self.assertEqual("invalid", view["state"], (label, view))

    def test_the_longest_allowed_window_is_a_year(self):
        self.assertEqual("unapproved", self.state(expires_at=instant(datetime.timedelta(days=360)))["state"])


class EligibilityTests(PolicyBase):
    def assert_human(self, payload, *needles):
        self.assertEqual(("await-plan-approval", "human"), (payload["action"], payload["actor"]), payload)
        for needle in needles:
            self.assertIn(needle, payload["policy_reason"])

    def test_without_an_approved_policy_the_human_action_explains_why(self):
        self.assert_human(self.next(), "unapproved")
        self.policy_path().unlink()
        self.assert_human(self.next(), "absent")

    def test_an_eligible_plan_is_offered_for_policy_approval(self):
        self.grant()
        payload = self.next()
        self.assertEqual(("policy-approve-plan", "coordinator"), (payload["action"], payload["actor"]), payload)
        self.assertEqual(("fast-lane-test", HUMAN), (payload["policy_id"], payload["granted_by"]))
        self.assertIn("delegate --decision plan", payload["record_with"])

    def test_each_plan_condition_failing_alone_goes_to_a_human(self):
        self.grant()
        cases = {
            "size": (LIGHT_FRONT, full_plan(size="M"), "size m is not"),
            "risk": (LIGHT_FRONT, full_plan(risk="Moderate"), "risk moderate is not"),
            "uncertainty": (LIGHT_FRONT, full_plan(uncertainty="Bounded"), "uncertainty bounded is not"),
            "check-plan high finding": (LIGHT_FRONT, full_plan(evidence="TBD"), "check-plan reports High"),
            "security trigger path": (LIGHT_FRONT, full_plan(allowed="services/auth/**"), "security trigger path"),
            "never_delegate path": (LIGHT_FRONT, full_plan(allowed="secrets/**"), "never_delegate_paths"),
            "never_delegate via a broad path": (LIGHT_FRONT, full_plan(allowed="**"), "never_delegate_paths"),
            "declared change": (LIGHT_FRONT + "changes: [dependency]\n", full_plan(), "declares a dependency change"),
            "dependency path": (LIGHT_FRONT, full_plan(allowed="package.json"), "dependency change"),
            "workflow path": (LIGHT_FRONT, full_plan(allowed=".github/workflows/ci.yml"), "never_delegate_paths"),
            "contract path": (LIGHT_FRONT, full_plan(allowed="src/contracts/api.json"), "public-contract"),
            "open gate": ("", full_plan(), "Gate 1"),
        }
        control = self.next()
        self.assertEqual("policy-approve-plan", control["action"])
        for label, (front, body, needle) in cases.items():
            with self.subTest(label):
                self.set_plan(front, body)
                self.assert_human(self.next(), needle)
        self.set_plan(LIGHT_FRONT, full_plan())
        self.assertEqual("policy-approve-plan", self.next()["action"])

    def test_an_unreadable_allowed_path_list_goes_to_a_human(self):
        self.grant()
        body = FAST_BODY.replace("- `src/**`", "- handler only (src/**)")
        self.set_plan(FAST_FRONT, body)
        self.assert_human(self.next(), "allowed paths")

    def test_without_tech_md_no_path_policy_can_be_checked_so_nothing_delegates(self):
        self.grant()
        (self.repo.root / ".github/TECH.md").unlink()
        self.assert_human(self.next(), "TECH.md is absent")

    def test_compliance_and_security_requirements_never_delegate(self):
        self.grant()
        before = (self.repo.root / self.pkg / "PLAN.md").read_bytes()
        for label, args, needle in (
            ("compliance profile", ("--profile", "Compliance"), "Compliance"),
            ("compliance floor", ("--profile-floor", "Compliance"), "Compliance"),
            ("per-story security", ("--epic-security-policy", "per-story"), "security stage"),
            ("mandatory security", ("--mandatory-stage", "security"), "security stage"),
        ):
            with self.subTest(label):
                code, payload = self.delegate_plan(None, *args)
                self.assertEqual((1, "delegation_refused"), (code, payload["error"]), payload)
                self.assertIn(needle, payload["message"])
                self.assertFalse((self.repo.root / self.pkg / "DELIVERY-RUN.json").exists())
        self.assertEqual(before, (self.repo.root / self.pkg / "PLAN.md").read_bytes())

    def test_an_expired_policy_never_delegates_and_the_clock_is_checked_both_ways(self):
        self.grant()
        now = datetime.datetime.now(datetime.timezone.utc)
        for label, moment, needle in (
            ("expired", now + datetime.timedelta(days=31), "expired"),
            ("clock before approval", now - datetime.timedelta(days=1), "clock is earlier"),
        ):
            with self.subTest(label), unittest.mock.patch.object(sdp, "current_time", lambda moment=moment: moment):
                self.assert_human(self.next(), needle)
                code, payload = self.delegate_plan()
                self.assertEqual((1, "delegation_refused"), (code, payload["error"]), payload)
        self.assertEqual("policy-approve-plan", self.next()["action"])

    def test_a_voided_policy_never_delegates(self):
        self.grant()
        tv.write_lf(self.policy_path(), self.policy_path().read_text() + "edited\n")
        self.assert_human(self.next(), "voided")
        self.assertEqual("delegation_refused", self.delegate_plan()[1]["error"])

    def test_a_plan_marked_approved_by_a_policy_is_never_taken_as_a_human_approval(self):
        plan = self.repo.root / self.pkg / "PLAN.md"
        forged = plan.read_text().replace("status: draft", "status: approved").replace(
            "approved_by: pending", "approved_by: policy:fast-lane-test").replace("approved_at: pending", f"approved_at: {instant()}")
        tv.write_lf(plan, forged)
        self.assertEqual("await-plan-approval", self.next()["action"])
        self.grant()
        self.assertEqual("policy-approve-plan", self.next()["action"])


class AcceptEligibilityTests(PolicyBase):
    def setUp(self):
        super().setUp()
        self.grant()

    def verdict(self, **kwargs):
        self.crafted_awaiting(**kwargs)
        payload = self.next()
        if payload["action"] == "policy-accept":
            return payload, ""
        self.assertEqual(("await-human-decision", "human"), (payload["action"], payload["actor"]), payload)
        return payload, payload["policy_reason"]

    def test_a_clean_candidate_is_offered_for_policy_acceptance(self):
        payload, _ = self.verdict()
        self.assertEqual(("policy-accept", "coordinator", "fast-lane-test"), (payload["action"], payload["actor"], payload["policy_id"]))
        self.assertIn("delegate --decision accept", payload["record_with"])

    def test_each_acceptance_condition_failing_alone_goes_to_a_human(self):
        def finding(text):
            return lambda record, fp: record["stage_results"][1].update(findings=[text])

        def trigger(record, fp):
            record["stage_results"][0]["detected_triggers"] = ["security:auth"]

        def without_reviewer(record, fp):
            record["stage_results"] = [item for item in record["stage_results"] if item["stage"] != "reviewer"]
        def outside():
            self.repo.edit("done\n")
            self.repo.edit("x\n", "notes.txt")

        def deleted():
            (self.repo.root / "src/app.txt").unlink()

        def manifest():
            self.repo.edit("done\n")
            self.repo.edit("{}\n", "src/package.json")

        cases = {
            "medium finding": ({"mutate": finding("Medium - unclear naming")}, "above auto_accept_max_severity"),
            "finding without a severity": ({"mutate": finding("looks fine to me")}, "no stated severity"),
            "repair": ({"mutate": lambda r, fp: r.update(rejected_candidates=1)}, "auto_accept_max_repairs"),
            "human correction": ({"mutate": lambda r, fp: r.update(human_corrections=1)}, "human already corrected"),
            "security trigger": ({"mutate": trigger}, "security"),
            "reviewer missing": ({"mutate": without_reviewer}, "reviewer: no result"),
            "outside allowed paths": ({"edit": outside}, "outside the allowed paths"),
            "deleted file": ({"edit": deleted}, "deletes a file"),
            "dependency manifest": ({"edit": manifest}, "dependency change"),
            "compliance profile": ({"mutate": lambda r, fp: r.update(profile="Compliance")}, "Compliance"),
        }
        for label, (kwargs, needle) in cases.items():
            with self.subTest(label):
                _, reason = self.verdict(**kwargs)
                self.assertIn(needle, reason, label)
        payload, _ = self.verdict()
        self.assertEqual("policy-accept", payload["action"])

    def test_a_changed_path_matching_never_delegate_goes_to_a_human(self):
        self.write_policy(never_delegate_paths="[.github/workflows/**, src/secret/**]")
        self.assertEqual(0, self.approve_policy()[0])

        def secret():
            self.repo.edit("done\n")
            (self.repo.root / "src/secret").mkdir(exist_ok=True)
            self.repo.edit("x\n", "src/secret/key.txt")

        self.crafted_awaiting(edit=secret, plan_body=FAST_BODY.replace("`src/**`", "`src/*.txt`"))
        payload = self.next()
        self.assertEqual("await-human-decision", payload["action"], payload)
        self.assertIn("never_delegate_paths", payload["policy_reason"])

    def test_a_stale_working_tree_goes_to_a_human(self):
        self.crafted_awaiting()
        self.repo.edit("changed after review\n")
        payload = self.next()
        self.assertEqual("await-human-decision", payload["action"])
        self.assertIn("stale", payload["policy_reason"])

    def test_the_acceptance_gate_follows_the_clock(self):
        self.crafted_awaiting()
        later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=60)
        with unittest.mock.patch.object(sdp, "current_time", lambda: later):
            payload = self.next()
            self.assertEqual("await-human-decision", payload["action"])
            self.assertIn("expired", payload["policy_reason"])
            code, refused = self.accept()
            self.assertEqual((1, "delegation_refused"), (code, refused["error"]), refused)
        self.assertEqual("awaiting-acceptance", self.repo.record(self.pkg)["delivery_status"])

    def test_a_profile_outside_auto_profiles_goes_to_a_human(self):
        self.write_policy(auto_profiles="[Balanced]")
        self.assertEqual(0, self.approve_policy()[0])
        _, reason = self.verdict(mutate=lambda r, fp: r.update(profile="Lean"))
        self.assertIn("auto_profiles", reason)

    def test_a_medium_finding_is_acceptable_only_when_the_policy_says_so(self):
        self.write_policy(auto_accept_max_severity="Medium")
        self.assertEqual(0, self.approve_policy()[0])
        payload, _ = self.verdict(mutate=lambda r, fp: r["stage_results"][1].update(findings=["Medium - naming"]))
        self.assertEqual("policy-accept", payload["action"])
        payload, reason = self.verdict(mutate=lambda r, fp: r["stage_results"][1].update(findings=["High - injection"]))
        self.assertIn("above auto_accept_max_severity", reason)

    def test_the_repair_allowance_is_honored(self):
        self.write_policy(auto_accept_max_repairs="1")
        self.assertEqual(0, self.approve_policy()[0])
        payload, _ = self.verdict(mutate=lambda r, fp: r.update(rejected_candidates=1))
        self.assertEqual("policy-accept", payload["action"])


class DelegationScenarioTests(PolicyBase):
    def test_a_policy_approves_and_accepts_a_fast_lane_package_then_the_digest_clears(self):
        self.grant()
        self.commit_all()
        payload = self.next()
        self.assertEqual("policy-approve-plan", payload["action"])
        code, payload = self.delegate_plan()
        self.assertEqual((0, "policy:fast-lane-test"), (code, payload["decided_by"]), payload)
        record = self.repo.record(self.pkg)
        approval = record["plan"]["approval"]
        self.assertEqual(("policy:fast-lane-test", HUMAN, self.policy()["fingerprint"]),
                         (approval["approved_by"], approval["granted_by"], approval["policy_fingerprint"]))
        plan_text = (self.repo.root / self.pkg / "PLAN.md").read_text()
        self.assertIn("approved_by: policy:fast-lane-test", plan_text)
        self.assertEqual("start-delivery", self.next()["action"])
        self.assertEqual(0, self.move("delivering", caps=CAPS)[0])
        self.repo.edit("done\n")
        self.assertEqual(0, self.result("developer")[0])
        self.assertEqual(0, self.result("reviewer")[0])
        self.assertEqual("request-acceptance", self.next()["action"])
        self.assertEqual(0, self.move("awaiting-acceptance")[0])
        payload = self.next()
        self.assertEqual("policy-accept", payload["action"])
        code, accepted = self.accept()
        self.assertEqual((0, "accepted", "policy:fast-lane-test", HUMAN), (code, accepted["status"], accepted["decided_by"], accepted["granted_by"]), accepted)
        record = self.repo.record(self.pkg)
        self.assertEqual("accepted", record["delivery_status"])
        acceptance = record["acceptance"]
        self.assertEqual(("accepted", "policy:fast-lane-test", HUMAN, self.policy()["fingerprint"]),
                         (acceptance["decision"], acceptance["decided_by"], acceptance["granted_by"], acceptance["policy_fingerprint"]))
        self.assertEqual(0, self.repo.cli(self.pkg, "validate")[0])
        self.assertEqual("done", self.next()["action"])
        self.assertIsNone(accepted["commit"])

        code, listing = self._feature_cli("digest")
        self.assertEqual(0, code, listing)
        kinds = sorted(item["kind"] for item in listing["unreviewed"])
        self.assertEqual(["accept", "plan"], kinds)
        entry = next(item for item in listing["unreviewed"] if item["kind"] == "accept")
        self.assertEqual("blank names greet a friend", entry["outcome"])
        self.assertEqual(["src/app.txt"], entry["changed_paths"])
        self.assertTrue(entry["diff"].startswith("git diff ") and entry["diff"].endswith("-- src/app.txt"))
        self.assertIn("revert is new work", entry["revert"])
        self.assertEqual((1, 3), (listing["unreviewed_acceptances"], listing["max_auto_accepts"]))

        code, refused = self._feature_cli("digest", "--ack", "--by", "sdp.coordinator")
        self.assertEqual((1, "human_required"), (code, refused["error"]))
        code, refused = self._feature_cli("digest", "--ack")
        self.assertEqual(2, code)
        code, acked = self._feature_cli("digest", "--ack", "--by", HUMAN)
        self.assertEqual(0, code, acked)
        self.assertEqual(2, len(acked["reviewed"]))
        listing = self._feature_cli("digest")[1]
        self.assertEqual(([], 0), (listing["unreviewed"], listing["unreviewed_acceptances"]))
        review = self.repo.record(self.pkg)["delegation"]["reviews"]
        self.assertEqual({"acknowledged"}, {item["decision"] for item in review})
        self.assertEqual("accepted", self.repo.record(self.pkg)["delivery_status"])
        self.assertEqual(0, self.repo.cli(self.pkg, "validate")[0])

    def test_the_same_package_with_a_medium_finding_stops_for_a_human(self):
        self.grant()
        self.deliver_to_awaiting(reviewer_findings=["Medium - naming is unclear"])
        payload = self.next()
        self.assertEqual(("await-human-decision", "human"), (payload["action"], payload["actor"]), payload)
        self.assertIn("Medium finding", payload["policy_reason"])
        code, refused = self.accept()
        self.assertEqual((1, "delegation_refused"), (code, refused["error"]))
        self.assertEqual("awaiting-acceptance", self.repo.record(self.pkg)["delivery_status"])
        code, payload = self.move("accepted", decided_by=HUMAN)
        self.assertEqual(0, code, payload)
        self.assertEqual({}, {k: v for k, v in self.repo.record(self.pkg)["acceptance"].items() if k in ("granted_by", "policy_fingerprint")})

    def test_a_plan_is_approved_by_a_policy_only_once_before_a_record_exists(self):
        self.grant()
        self.assertEqual(0, self.delegate_plan()[0])
        code, payload = self.delegate_plan()
        self.assertEqual((1, "delegation_refused"), (code, payload["error"]))

    def test_the_counter_stops_delegation_until_a_human_acknowledges(self):
        self.grant(max_auto_accepts="1")
        self.accepted_by_policy()
        self.commit_all()
        second = self.repo.package("f-DP-2", FAST_FRONT, FAST_BODY)
        payload = self.next(second)
        self.assertEqual("await-plan-approval", payload["action"])
        self.assertIn("await review", payload["policy_reason"])
        self.assertEqual("delegation_refused", self.delegate_plan(second)[1]["error"])
        self.assertEqual(0, self._feature_cli("digest", "--ack", "--by", HUMAN)[0])
        self.assertEqual("policy-approve-plan", self.next(second)["action"])

    def test_the_counter_cannot_be_reset_by_the_validator_paths_or_by_an_agent(self):
        self.grant(max_auto_accepts="1")
        self.accepted_by_policy()
        for args in (("digest", "--ack", "--by", "policy:fast-lane-test"), ("digest", "--ack", "--by", "bot"),
                     ("digest", "--reject", "f-DP-1", "--by", "Copilot", "--reason", "not good enough")):
            code, payload = self._feature_cli(*args)
            self.assertEqual((1, "human_required"), (code, payload["error"]), args)
        self.assertEqual(1, self._feature_cli("digest")[1]["unreviewed_acceptances"])

    def test_a_human_can_reject_a_delegated_acceptance_after_the_fact(self):
        self.grant()
        self.accepted_by_policy()
        code, payload = self._feature_cli("digest", "--reject", "f-DP-1", "--by", HUMAN)
        self.assertEqual((1, "reason_required"), (code, payload["error"]))
        code, payload = self._feature_cli("digest", "--reject", "f-DP-9", "--by", HUMAN, "--reason", "it broke the greeting")
        self.assertEqual((1, "digest_unknown"), (code, payload["error"]))
        code, payload = self._feature_cli("digest", "--reject", "f-DP-1", "--by", HUMAN, "--reason", "it broke the greeting")
        self.assertEqual(0, code, payload)
        record = self.repo.record(self.pkg)
        self.assertEqual("accepted", record["delivery_status"])
        reviews = {item["kind"]: item for item in record["delegation"]["reviews"]}
        self.assertEqual(("rejected", HUMAN, "it broke the greeting"), (reviews["accept"]["decision"], reviews["accept"]["by"], reviews["accept"]["reason"]))
        self.assertNotIn("plan", reviews)
        self.assertEqual(0, self.repo.cli(self.pkg, "validate")[0])
        self.assertEqual("digest_unknown", self._feature_cli("digest", "--reject", "f-DP-1", "--by", HUMAN, "--reason", "again please")[1]["error"])
        listing = self._feature_cli("digest")[1]
        self.assertEqual(["plan"], [item["kind"] for item in listing["unreviewed"]])
        self.assertEqual(0, listing["unreviewed_acceptances"])


class ForgedDelegationTests(PolicyBase):
    def forge(self, **acceptance):
        self.crafted_awaiting()
        record = self.repo.record(self.pkg)
        record["delivery_status"] = "accepted"
        record["acceptance"] = {
            "decision": "accepted", "decided_by": "policy:fast-lane-test", "decided_at": instant(),
            "feedback": "forged", "granted_by": HUMAN, "policy_fingerprint": "a" * 64, **acceptance,
        }
        (self.repo.root / self.pkg / "DELIVERY-RUN.json").write_text(json.dumps(record))
        return record

    def validate(self):
        code, payload = self.repo.cli(self.pkg, "validate")
        return code, payload

    def test_a_delegated_acceptance_with_no_policy_is_invalid(self):
        self.grant()
        self.forge()
        self.policy_path().unlink()
        code, payload = self.validate()
        self.assertEqual((1, "invalid_record"), (code, payload["error"]))
        self.assertIn("approval policy", payload["message"])

    def test_a_delegated_acceptance_needs_the_matching_approved_policy(self):
        approved = self.grant()
        good = dict(policy_fingerprint=approved["fingerprint"])
        for label, change, needle in (
            ("wrong fingerprint", {}, "fingerprint does not match"),
            ("other policy id", {**good, "decided_by": "policy:another-policy"}, "names policy:another-policy"),
            ("other grantor", {**good, "granted_by": "Grace Hopper"}, "granted_by"),
            ("decided before approval", {**good, "decided_at": instant(datetime.timedelta(days=-1))}, "validity window"),
            ("decided after expiry", {**good, "decided_at": instant(datetime.timedelta(days=45))}, "validity window"),
            ("unparsable time", {**good, "decided_at": "yesterday"}, "validity window"),
        ):
            with self.subTest(label):
                self.forge(**change)
                code, payload = self.validate()
                self.assertEqual((1, "invalid_record"), (code, payload["error"]), payload)
                self.assertIn(needle, payload["message"])

    def test_the_forged_record_that_a_real_policy_would_accept_still_has_to_satisfy_the_assurance_rules(self):
        approved = self.grant()
        self.forge(policy_fingerprint=approved["fingerprint"])
        self.assertEqual(0, self.validate()[0])
        record = self.repo.record(self.pkg)
        record["stage_results"] = record["stage_results"][:1]
        (self.repo.root / self.pkg / "DELIVERY-RUN.json").write_text(json.dumps(record))
        code, payload = self.validate()
        self.assertEqual(1, code)
        self.assertIn("reviewer", payload["message"])

    def test_a_delegated_acceptance_that_breaks_the_policy_limits_is_invalid(self):
        approved = self.grant()
        for label, mutate, needle in (
            ("security", lambda r: r["stage_results"][0].update(detected_triggers=["security:auth"]), "security"),
            ("medium finding", lambda r: r["stage_results"][1].update(findings=["Medium - naming"]), "auto_accept_max_severity"),
            ("repair", lambda r: r.update(rejected_candidates=1), "auto_accept_max_repairs"),
            ("compliance", lambda r: r.update(profile="Compliance"), "Compliance"),
        ):
            with self.subTest(label):
                self.forge(policy_fingerprint=approved["fingerprint"])
                record = self.repo.record(self.pkg)
                mutate(record)
                (self.repo.root / self.pkg / "DELIVERY-RUN.json").write_text(json.dumps(record))
                code, payload = self.validate()
                self.assertEqual(1, code, label)
                self.assertIn(needle, payload["message"])

    def test_policy_identity_and_delegated_fields_must_appear_together(self):
        self.grant()
        self.crafted_awaiting()
        base = self.repo.record(self.pkg)
        base["delivery_status"] = "accepted"
        shapes = {
            "policy identity without fields": {"decision": "accepted", "decided_by": "policy:fast-lane-test", "decided_at": instant(), "feedback": None},
            "fields with a human": {"decision": "accepted", "decided_by": HUMAN, "decided_at": instant(), "feedback": None,
                                    "granted_by": HUMAN, "policy_fingerprint": "a" * 64},
            "agent grantor": {"decision": "accepted", "decided_by": "policy:fast-lane-test", "decided_at": instant(), "feedback": None,
                              "granted_by": "sdp.coordinator", "policy_fingerprint": "a" * 64},
            "bad fingerprint": {"decision": "accepted", "decided_by": "policy:fast-lane-test", "decided_at": instant(), "feedback": None,
                                "granted_by": HUMAN, "policy_fingerprint": "nothex"},
            "non-canonical identity": {"decision": "accepted", "decided_by": "Policy:fast-lane-test", "decided_at": instant(), "feedback": None,
                                       "granted_by": HUMAN, "policy_fingerprint": "a" * 64},
        }
        for label, acceptance in shapes.items():
            with self.subTest(label):
                record = copy.deepcopy(base)
                record["acceptance"] = acceptance
                self.assertTrue(sdp.validate_structure(record), label)

    def test_a_policy_never_records_a_rejection(self):
        approved = self.grant()
        self.crafted_awaiting()
        record = self.repo.record(self.pkg)
        record["delivery_status"] = "rejected"
        record["acceptance"] = {"decision": "rejected", "decided_by": "policy:fast-lane-test", "decided_at": instant(), "feedback": "no",
                                "granted_by": HUMAN, "policy_fingerprint": approved["fingerprint"]}
        self.assertTrue(any("never a rejection" in item for item in sdp.validate_record(record, None, None, lambda: sdp.read_policy(self.repo.root))))

    def test_the_human_paths_refuse_a_policy_identity(self):
        self.grant()
        self.crafted_awaiting()
        revision = str(self.repo.revision(self.pkg))
        before = (self.repo.root / self.pkg / "DELIVERY-RUN.json").read_bytes()
        for name in ("policy:fast-lane-test", "Policy:fast-lane-test", "policy : fast-lane-test"):
            with self.subTest(name=name):
                code, payload = self.repo.cli(self.pkg, "transition", "--to", "accepted", "--decided-by", name, "--expected-revision", revision)
                self.assertEqual((1, "human_required"), (code, payload["error"]))
                code, payload = self.repo.cli(self.pkg, "transition", "--to", "rejected", "--decided-by", name, "--expected-revision", revision)
                self.assertEqual((1, "human_required"), (code, payload["error"]))
                code, payload = self.repo.cli(self.pkg, "transition", "--to", "changes-requested", "--decided-by", name,
                                              "--reason", "please change", "--expected-revision", revision)
                self.assertEqual((1, "human_required"), (code, payload["error"]))
                code, payload = self.repo.cli(self.pkg, "disposition", "--trigger", "security:auth", "--disposition", "accepted_risk",
                                              "--by", name, "--reason", "we accept the risk", "--expected-revision", revision)
                self.assertEqual(1, code, payload)
        self.assertEqual(before, (self.repo.root / self.pkg / "DELIVERY-RUN.json").read_bytes())
        shutil_pkg = self.repo.package("f-DP-3", FAST_FRONT, FAST_BODY)
        for name in ("policy:fast-lane-test", "Policy:fast-lane-test"):
            code, payload = self.repo.cli(shutil_pkg, "approve", "--by", name)
            self.assertEqual((1, "human_required"), (code, payload["error"]))
            self.assertFalse((self.repo.root / shutil_pkg / "DELIVERY-RUN.json").exists())

    def test_a_voided_policy_invalidates_unreviewed_delegation_until_a_human_acknowledges(self):
        self.grant()
        self.accepted_by_policy()
        self.assertEqual(0, self.validate()[0])
        tv.write_lf(self.policy_path(), self.policy_path().read_text() + "edited\n")
        code, payload = self.validate()
        self.assertEqual((1, "invalid_record"), (code, payload["error"]))
        self.assertIn("voided", payload["message"])
        done = self.next()
        self.assertEqual("done", done["action"])
        self.assertTrue(done["delegation_errors"])
        self.assertEqual(0, self._feature_cli("digest", "--ack", "--by", HUMAN)[0])
        self.assertEqual(0, self.validate()[0])

    def test_a_voided_policy_returns_an_open_delegated_package_to_a_human(self):
        self.grant()
        self.commit_all()
        self.assertEqual(0, self.delegate_plan()[0])
        self.assertEqual("start-delivery", self.next()["action"])
        tv.write_lf(self.policy_path(), self.policy_path().read_text() + "edited\n")
        payload = self.next()
        self.assertEqual(("await-plan-approval", "human"), (payload["action"], payload["actor"]), payload)
        self.assertIn("no longer holds", payload["reason"])
        code, refused = self.move("delivering", caps=CAPS)
        self.assertEqual((1, "plan_stale"), (code, refused["error"]))
        code, payload = self.repo.cli(self.pkg, "approve", "--by", HUMAN, "--workflow", "feature", "--expected-revision",
                                      str(self.repo.revision(self.pkg)))
        self.assertEqual(0, code, payload)
        self.assertNotIn("policy_fingerprint", self.repo.record(self.pkg)["plan"]["approval"])
        self.assertEqual("start-delivery", self.next()["action"])

    def test_a_delegated_record_matches_the_published_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema is a development-only dependency")
        schema = json.loads(tv.SCHEMA.read_text())
        self.grant()
        record = self.accepted_by_policy()
        self._feature_cli("digest", "--ack", "--by", HUMAN)
        record = self.repo.record(self.pkg)
        jsonschema.validate(record, schema)
        for mutate in (
            lambda r: r["acceptance"].update(decided_by="Ada"),
            lambda r: r["acceptance"].pop("granted_by"),
            lambda r: r["acceptance"].update(policy_fingerprint="short"),
            lambda r: r["plan"]["approval"].pop("policy_fingerprint"),
            lambda r: r["delegation"].update(commit="notasha"),
            lambda r: r["delegation"]["reviews"][0].update(decision="maybe"),
        ):
            broken = copy.deepcopy(record)
            mutate(broken)
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(broken, schema)
            self.assertTrue(sdp.validate_structure(broken), "validator accepted what the schema rejects")


class LocalCommitTests(PolicyBase):
    def spy_git(self):
        calls = []
        original = sdp.git

        def tracked(repo, *args):
            calls.append(args)
            return original(repo, *args)

        return calls, unittest.mock.patch.object(sdp, "git", tracked)

    def test_the_default_makes_no_commit(self):
        self.grant()
        self.deliver_to_awaiting()
        head = git_out(self.repo.root, "rev-parse", "HEAD")
        code, payload = self.accept()
        self.assertEqual((0, None), (code, payload["commit"]), payload)
        self.assertEqual(head, git_out(self.repo.root, "rev-parse", "HEAD"))

    def test_on_accept_commit_commits_only_the_package_paths_locally(self):
        self.grant(on_accept="commit")
        (self.repo.root / ".gitignore").write_text("ignored.log\n")
        self.deliver_to_awaiting(extra=("src/extra.txt",))
        self.repo.edit("noise\n", "ignored.log")
        before = git_out(self.repo.root, "rev-list", "--count", "HEAD")
        calls, patched = self.spy_git()
        with patched:
            payload = self.next()
            code, accepted = self.accept()
        self.assertEqual("policy-accept", payload["action"], payload)
        self.assertEqual(0, code, accepted)
        self.assertEqual(str(int(before) + 1), git_out(self.repo.root, "rev-list", "--count", "HEAD"))
        self.assertEqual(accepted["commit"], git_out(self.repo.root, "rev-parse", "HEAD"))
        self.assertEqual(["src/app.txt", "src/extra.txt"], sorted(git_out(self.repo.root, "show", "--name-only", "--format=", "HEAD").split()))
        self.assertEqual("", git_out(self.repo.root, "remote"))
        self.assertEqual("", git_out(self.repo.root, "diff", "--cached", "--name-only"))
        status = git_out(self.repo.root, "status", "--porcelain")
        self.assertIn("M spec/f/deliveries/f-DP-1/PLAN.md", status.replace("\\", "/"))
        self.assertNotIn("src/", status)
        self.assertIn("Granted-By", git_out(self.repo.root, "log", "-1", "--format=%B"))
        used = {call[0] for call in calls if call}
        self.assertFalse(used & {"push", "fetch", "pull", "remote", "clone", "tag", "merge"}, used)
        record = self.repo.record(self.pkg)
        self.assertEqual(accepted["commit"], record["delegation"]["commit"])
        self.assertEqual(0, self.repo.cli(self.pkg, "validate")[0])
        entry = self._feature_cli("digest")[1]["unreviewed"]
        self.assertTrue(any(item.get("revert", "").startswith(f"git revert {accepted['commit']}") for item in entry))

    def test_staged_changes_stop_the_delegation_and_nothing_is_committed(self):
        self.grant(on_accept="commit")
        self.deliver_to_awaiting()
        self.repo.edit("staged\n", "other.txt")
        tv.run_git(self.repo.root, "add", "other.txt")
        head = git_out(self.repo.root, "rev-parse", "HEAD")
        payload = self.next()
        self.assertEqual("await-human-decision", payload["action"])
        self.assertIn("staged", payload["policy_reason"])
        code, refused = self.accept()
        self.assertEqual((1, "delegation_refused"), (code, refused["error"]))
        self.assertEqual(head, git_out(self.repo.root, "rev-parse", "HEAD"))
        self.assertEqual("awaiting-acceptance", self.repo.record(self.pkg)["delivery_status"])
        self.assertEqual("other.txt", git_out(self.repo.root, "diff", "--cached", "--name-only"))

    def test_a_failing_commit_leaves_the_acceptance_recorded_and_the_index_clean(self):
        self.grant(on_accept="commit")
        self.deliver_to_awaiting()
        hook = self.repo.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        code, accepted = self.accept()
        self.assertEqual(0, code, accepted)
        self.assertIsNone(accepted["commit"])
        self.assertIn("commit_error", accepted)
        self.assertEqual("", git_out(self.repo.root, "diff", "--cached", "--name-only"))
        self.assertEqual("accepted", self.repo.record(self.pkg)["delivery_status"])

    def test_the_commit_helper_refuses_paths_that_leave_the_repository(self):
        for path in ("../outside.txt", "/etc/passwd", ".git/config", "C:/x.txt"):
            with self.subTest(path=path):
                with self.assertRaises(sdp.ProtocolError) as caught:
                    sdp.commit_paths(self.repo.root, [path], "subject", "body")
                self.assertEqual("commit_refused", caught.exception.error)


if __name__ == "__main__":
    unittest.main()
