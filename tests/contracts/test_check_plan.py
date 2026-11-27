"""check-plan: deterministic, read-only plan findings before approval (docs/PROTOCOL.md)."""

import re
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.dont_write_bytecode = True
import test_validator as tv  # noqa: E402

sdp = tv.sdp
REPO_ROOT = Path(__file__).resolve().parents[2]

SHAPE = "| Field | Value |\n| --- | --- |\n| Size | {size} |\n| Risk | {risk} |\n| Uncertainty | {uncertainty} |\n"
VERIFY = (
    "| Acceptance behavior | Evidence/check | Expected result |\n| --- | --- | --- |\n"
    "| Greeting works | `python -m unittest` | pass |\n"
    "| Blank name | `python -m unittest -k blank` | pass |\n"
)


def plan_body(size="M", risk="Moderate", uncertainty="Resolved", allowed="`src/app.txt`", verification=VERIFY,
              drop=()):
    sections = {
        "Outcome and Demonstration": (
            "- **Outcome**: greet people.\n- **Demonstration**: run the app.\n"
            "- **Acceptance criteria**:\n  1. Greets by name.\n  2. Blank names greet friend.\n"
        ),
        "Delivery Shape": SHAPE.format(size=size, risk=risk, uncertainty=uncertainty),
        "Change Boundary": f"- **Allowed paths**: {allowed}\n- **Exclusions**: none\n",
        "Work": "1. Change the greeting - Verify: `python -m unittest`\n",
        "Verification": verification,
        "Autonomy and Escalation": "- Standard rules.\n",
    }
    parts = ["# Plan: Greeting (f-DP-1)\n"]
    parts += [f"## {title}\n\n{text}" for title, text in sections.items() if title not in drop]
    return "\n".join(parts)


TECH = (
    "# TECH\n\n## 5. SDP Delivery Policy\n\n"
    "- Protected paths: `.github/workflows/**`, `migrations/**`\n"
    "- Security trigger paths: `src/auth/**`\n"
    "- Doc sync: `src/api/** -> docs/API.md`\n"
)


def rules(findings):
    return sorted((item["rule"], item["severity"]) for item in findings)


class CheckPlanRuleTests(unittest.TestCase):
    def check(self, tech=TECH, **options):
        return sdp.check_plan("---\nstatus: draft\n---\n" + plan_body(**options), tech)

    def test_clean_plan_has_no_findings(self):
        self.assertEqual([], self.check())

    def test_missing_section_is_high(self):
        self.assertEqual([("section_missing", "High")], rules(self.check(drop=("Autonomy and Escalation",))))

    def test_heading_variations_are_tolerated(self):
        text = "---\nstatus: draft\n---\n" + plan_body().replace("## Delivery Shape", "### delivery shape (size and risk)")
        self.assertEqual([], sdp.check_plan(text, TECH))

    def test_xl_size_is_critical(self):
        self.assertEqual([("size_xl", "Critical")], rules(self.check(size="XL")))

    def test_open_uncertainty_is_critical(self):
        self.assertEqual([("uncertainty_open", "Critical")], rules(self.check(uncertainty="Open")))

    def test_xl_in_frontmatter_is_critical(self):
        text = "---\nstatus: draft\nsize: XL\n---\n" + plan_body()
        self.assertEqual([("size_xl", "Critical")], rules(sdp.check_plan(text, TECH)))

    def test_criterion_without_verification_row_is_high(self):
        one_row = VERIFY.rsplit("| Blank name", 1)[0]
        self.assertEqual([("ac_unverified", "High")], rules(self.check(verification=one_row)))

    def test_referenced_criterion_without_row_is_high(self):
        table = "| Behavior | Check | Result |\n| --- | --- | --- |\n| AC1 greets | `pytest` | pass |\n| AC1 trims | `pytest -k t` | pass |\n"
        findings = self.check(verification=table)
        self.assertEqual([("ac_unverified", "High")], rules(findings))
        self.assertIn("criterion 2", findings[0]["message"])

    def test_placeholder_only_verification_table_is_high(self):
        table = "| Acceptance behavior | Evidence/check | Expected result |\n| --- | --- | --- |\n| <behavior> | <test> | <result> |\n"
        self.assertEqual([("verification_missing", "High")], rules(self.check(verification=table)))

    def test_row_without_check_is_high(self):
        for evidence in ("", "<command>", "TBD", "pending"):
            with self.subTest(evidence=evidence):
                table = VERIFY.replace("`python -m unittest -k blank`", evidence)
                self.assertEqual([("verification_evidence", "High")], rules(self.check(verification=table)))

    def test_protected_path_is_high(self):
        found = self.check(allowed="`src/app.txt`, `.github/workflows/ci.yml`")
        self.assertEqual([("protected_path", "High")], rules(found))

    def test_directory_covering_a_protected_path_is_high(self):
        self.assertEqual([("protected_path", "High")], rules(self.check(allowed="`.github/`")))

    def test_low_risk_with_security_trigger_path_is_high(self):
        self.assertEqual([("security_risk", "High")], rules(self.check(risk="Low", allowed="`src/auth/login.py`")))
        self.assertEqual([], self.check(risk="High", allowed="`src/auth/login.py`"))

    def test_doc_sync_rule_is_medium(self):
        self.assertEqual([("doc_sync", "Medium")], rules(self.check(allowed="`src/api/routes.py`")))
        self.assertEqual([], self.check(allowed="`src/api/routes.py`, `docs/`"))

    def test_nested_allowed_paths_are_read(self):
        found = self.check(allowed="\n  - `src/app.txt`;\n  - `migrations/001.sql`.")
        self.assertEqual([("protected_path", "High")], rules(found))

    def test_tech_rules_are_skipped_without_bullets(self):
        allowed = "`.github/workflows/ci.yml`, `src/api/x.py`"
        self.assertEqual([], self.check(tech=None, allowed=allowed))
        self.assertEqual([], self.check(tech="# TECH\n\n- Protected paths: <globs>\n", allowed=allowed))

    def test_shipped_tech_template_placeholders_define_no_rules(self):
        template = (REPO_ROOT / ".apm/templates/TECH.md").read_text(encoding="utf-8")
        self.assertEqual({"protected": [], "security": [], "doc_sync": []}, sdp.parse_tech_policy(template))
        filled = re.sub(r"- Protected paths: .*", "- Protected paths: `migrations/**`", template)
        self.assertEqual(["migrations/**"], sdp.parse_tech_policy(filled)["protected"])

    def test_glob_matching_never_touches_the_filesystem(self):
        with unittest.mock.patch.object(Path, "exists", side_effect=AssertionError("filesystem")), \
                unittest.mock.patch.object(Path, "is_dir", side_effect=AssertionError("filesystem")):
            self.assertTrue(sdp.paths_overlap("../../etc/passwd", "../**"))
            self.assertFalse(sdp.paths_overlap("src/app.py", "src/legacy/**"))

    def test_glob_free_protected_pattern_is_a_directory_prefix(self):
        self.assertTrue(sdp.paths_overlap(".github/workflows/ci.yml", ".github/workflows/"))
        self.assertTrue(sdp.paths_overlap("migrations/1.sql", "migrations"))
        self.assertTrue(sdp.paths_overlap("src/a.py", "src/"))
        self.assertFalse(sdp.paths_overlap("src2/a.py", "src/"))
        self.assertFalse(sdp.paths_overlap("src2/a.py", "src"))

    def test_malformed_plans_yield_findings(self):
        for text in ("", "no frontmatter", "---\nkey: {bad}\n---\n", "---\n", "```\n## Work\n"):
            with self.subTest(text=text):
                self.assertTrue(any(item["severity"] == "High" for item in sdp.check_plan(text)))

    def test_every_plan_in_the_repository_is_checked_without_exception(self):
        plans = sorted((REPO_ROOT / "spec").glob("**/PLAN.md"))
        for path in plans:
            with self.subTest(plan=str(path.relative_to(REPO_ROOT))):
                findings = sdp.check_plan(sdp.read_limited(path, sdp.MAX_PLAN_BYTES))
                for item in findings:
                    self.assertEqual({"rule", "severity", "message", "location"}, set(item))
                    self.assertIn(item["severity"], sdp.SEVERITIES)


class CheckPlanCommandTests(tv.Base):
    def setUp(self):
        super().setUp()
        (self.repo.root / ".github").mkdir(exist_ok=True)
        tv.write_lf(self.repo.root / ".github/TECH.md", TECH)

    def test_clean_plan_exits_zero(self):
        package = self.repo.package(body=plan_body())
        self.assertEqual((0, {"ok": True, "findings": []}), self.repo.cli(package, "check-plan"))

    def test_medium_only_exits_zero(self):
        package = self.repo.package(body=plan_body(allowed="`src/api/routes.py`"))
        code, payload = self.repo.cli(package, "check-plan")
        self.assertEqual((0, True, [("doc_sync", "Medium")]), (code, payload["ok"], rules(payload["findings"])))

    def test_high_exits_four(self):
        package = self.repo.package(body=plan_body(drop=("Verification",)))
        code, payload = self.repo.cli(package, "check-plan")
        self.assertEqual((sdp.EXIT_FINDINGS, False), (code, payload["ok"]))
        self.assertEqual(4, sdp.EXIT_FINDINGS)

    def test_tech_override(self):
        tv.write_lf(self.repo.root / "OTHER.md", "- Protected paths: `src/**`\n")
        package = self.repo.package(body=plan_body())
        code, payload = self.repo.cli(package, "check-plan", "--tech", "OTHER.md")
        self.assertEqual((4, [("protected_path", "High")]), (code, rules(payload["findings"])))
        self.assertEqual(2, self.repo.cli(package, "check-plan", "--tech", "MISSING.md")[0])

    def test_human_summary_without_json(self):
        package = self.repo.package(body=plan_body(size="XL"))
        out = tv.io.StringIO()
        with tv.contextlib.redirect_stdout(out):
            code = sdp.main(["--repo", str(self.repo.root), "--package", package, "check-plan"])
        self.assertEqual(4, code)
        self.assertTrue(out.getvalue().startswith("FAIL check-plan: 1 Critical"))
        self.assertIn("[size_xl]", out.getvalue())

    def test_check_plan_is_read_only(self):
        package = self.repo.package(body=plan_body(size="XL"))
        root = self.repo.root

        def snapshot():
            return {path.relative_to(root).as_posix(): path.read_bytes()
                    for path in root.rglob("*") if path.is_file() and ".git" not in path.relative_to(root).parts}

        before = snapshot()
        self.assertEqual(4, self.repo.cli(package, "check-plan")[0])
        self.assertEqual(4, self.repo.cli(package, "--json", "check-plan")[0])
        self.assertEqual(before, snapshot())
        self.assertFalse((root / package / "DELIVERY-RUN.json").exists())
        self.assertFalse((root / "spec/ACTIVE.md").exists())


class PlanningAndBriefGuidanceTests(unittest.TestCase):
    BRIEF_LINES = (
        "| AC | Evidence | Result |", "Developer: <verdict>", "Reviewer: <verdict>", "Findings (Medium and above):",
        "Deviations and remaining risks:", "Changed paths:", "Merge readiness:", "Decide: accept | reject | correct: <text>",
    )

    def test_every_brief_presenter_uses_the_fixed_shape(self):
        apm = REPO_ROOT / ".apm"
        presenters = [apm / "agents/sdp.orchestrator.agent.md", apm / "agents/sdp.coordinator.agent.md",
                      apm / "skills/sdp-workflows/SKILL.md", apm / "skills/sdp-delivery-process/references/process-detail.md"]
        for path in presenters:
            text = path.read_text(encoding="utf-8")
            for line in self.BRIEF_LINES:
                with self.subTest(file=path.name, line=line):
                    self.assertIn(line, text)

    def test_planning_runs_the_plan_check_before_reporting_ready(self):
        for path in (REPO_ROOT / ".apm/agents/sdp.planner.agent.md", REPO_ROOT / ".apm/skills/sdp-plan-delivery/SKILL.md"):
            self.assertIn("check-plan", path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
