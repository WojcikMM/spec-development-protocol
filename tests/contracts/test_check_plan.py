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

    def test_path_spelling_cannot_hide_a_security_trigger_path(self):
        probes = ("src/../src/auth/x.py", "./src/auth/x.py", "src//auth//x.py", "SRC/Auth/x.py", "src\\auth\\x.py",
                  "src/auth/./x.py", "docs/../src/auth/x.py", ".", "./", "src", "src/auth/")
        for path in probes:
            with self.subTest(path=path):
                self.assertIn(("security_risk", "High"), rules(self.check(risk="Low", allowed=f"`{path}`")))

    def test_path_spelling_cannot_hide_a_protected_path(self):
        probes = ("src/../migrations/1.sql", "./migrations/1.sql", "MIGRATIONS/1.sql", ".github//workflows/../workflows/ci.yml",
                  ".", "./", "")
        for path in probes:
            with self.subTest(path=path):
                self.assertIn(("protected_path", "High"), rules(self.check(allowed=f"`{path or '.'}`")))
        self.assertTrue(sdp.paths_overlap("", "migrations/**"))

    def test_absolute_and_root_escaping_paths_fail_closed_and_are_flagged(self):
        for path in ("../x.py", "src/../../x.py", "/etc/passwd", "//server/share", "C:/x.py", "C:\\x.py"):
            with self.subTest(path=path):
                found = rules(self.check(allowed=f"`{path}`"))
                self.assertIn(("path_escape", "High"), found)
                self.assertIn(("protected_path", "High"), found)
                self.assertTrue(sdp.paths_overlap(path, "src/auth/**"))

    def test_normalizing_paths_does_not_create_false_overlaps(self):
        self.assertEqual([], self.check(risk="Low", allowed="`src/../docs/a.md`, `./src/app.txt`"))
        self.assertFalse(sdp.paths_overlap("src/../src2/a.py", "src/"))

    def test_test_segment_exemption_applies_only_to_a_leading_test_directory(self):
        def contradiction(path):
            text = "---\nstatus: draft\ndesign: not-required\ndesign_reason: no contract changes at all\n---\n" + plan_body(allowed=f"`{path}`")
            return ("design_contradiction", "Medium") in rules(sdp.check_plan(text, None))

        for path in ("db/migrations/x.sql", "tests/../db/migrations/x.sql", "db/migrations/test/x", "src/tests/migrations/x.sql",
                     "./db//migrations/x.sql", "DB/Migrations/x.sql"):
            with self.subTest(path=path):
                self.assertTrue(contradiction(path))
        for path in ("tests/migrations/x.sql", "./Tests/contracts/a.py", "test/schema/x.json"):
            with self.subTest(path=path):
                self.assertFalse(contradiction(path))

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

    def test_a_wildcard_inside_a_segment_compares_from_its_parent_directory(self):
        for allowed in ("src/au*", "src/a?th/login.py", "src/au[t]h/l.py", "src/{auth,x}/l.py", "src/*/l.py", "src/auth*"):
            with self.subTest(allowed):
                self.assertTrue(sdp.paths_overlap(allowed, "src/auth/**"))
        self.assertTrue(sdp.paths_overlap("src/auth", "src/a?th/login.py"))
        self.assertTrue(sdp.paths_overlap("src/auth/x.py", "src/{auth,x}/**"))
        self.assertTrue(sdp.paths_overlap("src/x/y.py", "src/{auth,x}/**"))
        self.assertFalse(sdp.paths_overlap("src/legacy/y.py", "src/{auth,x}/**"))

    def test_segment_boundaries_still_prevent_false_overlaps(self):
        self.assertFalse(sdp.paths_overlap("src/authors", "src/auth/**"))
        self.assertFalse(sdp.paths_overlap("src/authors/a.py", "src/auth/**"))
        self.assertFalse(sdp.paths_overlap("docs/au*", "src/auth/**"))
        self.assertFalse(sdp.paths_overlap("src/app.py", "src/legacy/**"))

    def test_glob_free_protected_pattern_is_a_directory_prefix(self):
        self.assertTrue(sdp.paths_overlap(".github/workflows/ci.yml", ".github/workflows/"))
        self.assertTrue(sdp.paths_overlap("migrations/1.sql", "migrations"))
        self.assertTrue(sdp.paths_overlap("src/a.py", "src/"))
        self.assertFalse(sdp.paths_overlap("src2/a.py", "src/"))
        self.assertFalse(sdp.paths_overlap("src2/a.py", "src"))

    def test_segment_wise_matcher_table(self):
        disjoint = (("src/app.py", "src/*/auth/**"), ("src/a.py", "src/**/secrets/**"),
                    ("src/api/user*.py", "src/api/auth/**"), ("src/b*/x.py", "src/auth/**"),
                    ("tests/test_*.py", "tests/auth/**"), ("src/authors", "src/auth/**"), ("src/v1.2", "src/v1.2/x.py"),
                    ("docs/**", "src/**"), ("a*/x.py", "b*/x.py"))
        for allowed, pattern in disjoint:
            with self.subTest(allowed=allowed, pattern=pattern):
                self.assertFalse(sdp.paths_overlap(allowed, pattern))
                self.assertFalse(sdp.paths_overlap(pattern, allowed))
        self.assertFalse(sdp.paths_overlap("README.md", "**/auth/**"))
        intersecting = (("src/auth/x.py", "**/auth/**"), ("src/au*", "src/auth/**"), ("src/a?th/login.py", "src/auth/**"),
                        ("src/au[t]h/l.py", "src/auth/**"), ("src/{auth,x}/l.py", "src/auth/**"), ("**", "src/a.py"),
                        ("*", "src/a.py"), (".", "src/a.py"), ("src/auth*", "src/auth/**"), ("src/auth", "src/auth/**"),
                        ("src/auth", "src/auth/x.py"), ("src/auth/", "src/auth/x.py"), ("src/**/x.py", "src/auth/**"),
                        ("**/auth/**", "src/**"), ("a*/x.py", "*b/x.py"), ("src/v1.2/", "src/v1.2/x.py"))
        for allowed, pattern in intersecting:
            with self.subTest(allowed=allowed, pattern=pattern):
                self.assertTrue(sdp.paths_overlap(allowed, pattern))
                self.assertTrue(sdp.paths_overlap(pattern, allowed))

    def test_slash_less_globs_match_at_any_depth_on_either_side(self):
        intersecting = (("db/x.sql", "*.sql"), ("config/prod.env", "*.env"), ("src/.env", "*.env"), ("docs/a.md", "*.md"),
                        ("x.sql", "*.sql"), ("a/b/c.pem", "*.pem"), ("*.sql", "migrations/**"), ("*", "src/a.py"),
                        ("**", "*.env"), ("db/*.sql", "*.sql"), ("*.sql", "*.sql"))
        for allowed, pattern in intersecting:
            with self.subTest(allowed=allowed, pattern=pattern):
                self.assertTrue(sdp.paths_overlap(allowed, pattern))
                self.assertTrue(sdp.paths_overlap(pattern, allowed))
        disjoint = (("src/a.py", "*.md"), ("docs/a.md", "*.sql"), ("src/a.py", "Makefile"))
        for allowed, pattern in disjoint:
            with self.subTest(allowed=allowed, pattern=pattern):
                self.assertFalse(sdp.paths_overlap(allowed, pattern))
                self.assertFalse(sdp.paths_overlap(pattern, allowed))
        self.assertFalse(sdp.paths_overlap("README.md", "**/auth/**"))

    def test_slash_less_policy_globs_still_flag_nested_allowed_paths(self):
        tech = "- Protected paths: `*.sql`, `*.env`\n- Security trigger paths: `*.pem`\n"
        for path in ("db/x.sql", "config/prod.env", "src/.env", "x.sql"):
            with self.subTest(path=path):
                self.assertIn(("protected_path", "High"), rules(self.check(tech=tech, allowed=f"`{path}`")))
        self.assertIn(("security_risk", "High"), rules(self.check(tech=tech, risk="Low", allowed="`certs/server.pem`")))
        self.assertEqual([], self.check(tech=tech, allowed="`docs/a.md`"))

    def test_slash_less_literal_policy_names_match_at_any_depth(self):
        intersecting = (("src/auth/x.py", "auth"), ("config/.env", ".env"), ("a/b/Dockerfile", "Dockerfile"), (".env", ".env"),
                        ("Dockerfile", "Dockerfile"), ("deploy/secrets.yml", "secrets.yml"), ("a/b/secrets", "secrets"),
                        ("auth", "auth"), ("src", "auth"))
        for allowed, pattern in intersecting:
            with self.subTest(allowed=allowed, pattern=pattern):
                self.assertTrue(sdp.paths_overlap(allowed, pattern))
        disjoint = (("Dockerfile.dev", "Dockerfile"), ("src/authors.py", "auth"), ("src/api/user*.py", "src/api/auth/**"),
                    ("src/env.py", ".env"), ("docs/x.md", "Dockerfile"), ("a/Dockerfiles/x.py", "Dockerfile"))
        for allowed, pattern in disjoint:
            with self.subTest(allowed=allowed, pattern=pattern):
                self.assertFalse(sdp.paths_overlap(allowed, pattern))
        self.assertFalse(sdp.paths_overlap("src/api/user*.py", "src/api/auth/**"))
        self.assertFalse(sdp.paths_overlap("src/authors", "src/auth/**"))

    def test_literal_allowed_files_with_slashes_stay_equality_based(self):
        self.assertFalse(sdp.paths_overlap("docs/a.md", "docs/b.md"))
        self.assertFalse(sdp.paths_overlap("docs/x/Dockerfile", "docs/y/Dockerfile"))
        self.assertTrue(sdp.paths_overlap("docs/a.md", "docs/a.md"))

    def test_slash_less_literal_policy_names_are_applied_to_allowed_paths(self):
        tech = "- Protected paths: `.env`, `Dockerfile`\n- Security trigger paths: `secrets.yml`, `auth`\n"
        for path in ("config/.env", "a/b/Dockerfile", ".env"):
            with self.subTest(path=path):
                self.assertIn(("protected_path", "High"), rules(self.check(tech=tech, allowed=f"`{path}`")))
        for path in ("deploy/secrets.yml", "src/auth/x.py"):
            with self.subTest(path=path):
                self.assertIn(("security_risk", "High"), rules(self.check(tech=tech, risk="Low", allowed=f"`{path}`")))
        self.assertEqual([], self.check(tech=tech, risk="Low", allowed="`docs/a.md`, `Dockerfile.dev`"))

    def test_matcher_table_is_unchanged_by_any_depth_globs(self):
        self.assertFalse(sdp.paths_overlap("README.md", "**/auth/**"))
        self.assertFalse(sdp.paths_overlap("src/app.py", "src/*/auth/**"))
        self.assertTrue(sdp.paths_overlap("*", "src/auth/x.py"))
        self.assertTrue(sdp.paths_overlap(".", "src/auth/x.py"))

    def test_matcher_stays_bounded_on_pathological_globs(self):
        deep = "/".join(["**", "a*"] * 200)
        self.assertIn(sdp.paths_overlap(deep, deep + "/x"), (True, False))
        self.assertTrue(sdp.paths_overlap("/".join(["a"] * 600) + "/**", "/".join(["**"] * 600) + "/b"))

    def test_brace_policy_reaches_expansion_in_tech_and_allowed_paths(self):
        for tech in ("- Security trigger paths: `src/{auth,crypto}/**`\n", "- Security trigger paths: src/{auth,crypto}/**\n",
                     "- Security trigger paths: `docs/x.md`, src/{auth,crypto}/**; `docs/y.md`\n"):
            with self.subTest(tech=tech):
                self.assertEqual(["src/{auth,crypto}/**"], [p for p in sdp.parse_tech_policy(tech)["security"] if "{" in p])
                for allowed in ("src/crypto/k.py", "src/auth/k.py", "src/{auth,crypto}/k.py", "src/{a,crypto}/k.py"):
                    self.assertIn(("security_risk", "High"), rules(self.check(tech=tech, risk="Low", allowed=f"`{allowed}`")))
                self.assertEqual([], self.check(tech=tech, risk="Low", allowed="`src/other/k.py`, `src/{a,b}/k.py`"))
        self.assertEqual(["src/{auth,crypto}/x.py", "docs/a.md"], sdp._entry_paths("src/{auth,crypto}/x.py, docs/a.md"))

    def test_whole_repository_spellings_are_paths_not_placeholders(self):
        for entry in ("`**`", "**", "`*`", "*", "`.`", ".", "`./`", "`**/*`"):
            with self.subTest(entry):
                self.assertNotEqual([], sdp._entry_paths(entry))
                found = rules(self.check(risk="Low", allowed=entry))
                self.assertIn(("security_risk", "High"), found)
                self.assertIn(("protected_path", "High"), found)
        self.assertEqual(["?"], sdp._entry_paths("`?`"))
        self.assertEqual([], sdp._entry_paths("-"))

    def test_text_around_a_path_is_never_discarded(self):
        flagged = ("the auth module (src/auth)", "`docs/x.md`; src/auth/login.py", "`docs/x.md` (see src/auth/login.py)",
                   "update middleware.ts today", "`src/auth/login.py (x) more`", "`docs/x.md`, and src/auth/login.py",
                   "(see src/auth/login.py)", "docs/x.md (src/auth/login.py)")
        tech = "- Protected paths: middleware.ts\n- Security trigger paths: `src/auth/**`\n"
        for allowed in flagged:
            with self.subTest(allowed):
                found = rules(self.check(tech=tech, risk="Low", allowed=allowed))
                self.assertTrue({("security_risk", "High"), ("protected_path", "High")} & set(found), found)
        for allowed in ("(none)", "(see below)", "`src/app.txt` (the greeting module)", "src/app.txt (new file)"):
            with self.subTest(allowed):
                self.assertEqual([], self.check(risk="Low", allowed=allowed))

    def test_parenthesised_directory_names_are_kept_verbatim(self):
        self.assertIn("src/(auth)/page.tsx", sdp._entry_paths("`src/(auth)/page.tsx`"))
        self.assertTrue(sdp.paths_overlap("src/(auth)/page.tsx", "src/(auth)/**"))

    def test_security_trigger_glob_over_the_repository_plans_does_not_flag_documentation(self):
        tech = "- Security trigger paths: **/auth/**\n"
        documentation = re.compile(r"allowed path '(?:readme\.md|changelog\.md|docs/[^']*)'", re.IGNORECASE)
        for path in sorted((REPO_ROOT / "spec").glob("**/PLAN.md")):
            with self.subTest(plan=str(path.relative_to(REPO_ROOT))):
                findings = sdp.check_plan(sdp.read_limited(path, sdp.MAX_PLAN_BYTES), tech)
                self.assertEqual([], [item for item in findings if item["rule"] == "security_risk"
                                      and documentation.search(item["message"])])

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


LITE_VERIFY = (
    "| Acceptance behavior | Evidence/check | Expected result |\n| --- | --- | --- |\n"
    "| Greeting works | `python -m unittest` | pass |\n"
)


def lite_plan(size="S", risk="Low", uncertainty="Resolved", basis="existing greeting contract and design",
              allowed="`src/app.txt`", drop=(), lane="fast"):
    front = ["status: draft", "approved_by: pending", "approved_at: pending"]
    if lane:
        front.append(f"lane: {lane}")
    for key, value in (("size", size), ("risk", risk), ("uncertainty", uncertainty), ("basis", basis)):
        if value is not None:
            front.append(f"{key}: {value}")
    sections = {
        "Outcome and Demonstration": "- **Outcome**: greet people.\n- **Acceptance criteria**:\n  1. Greets by name.\n- **Non-goals**: none.\n",
        "Allowed Paths": f"- {allowed}\n",
        "Verification": LITE_VERIFY,
        "Autonomy and Escalation": "- Standard rules.\n",
    }
    parts = ["---\n" + "\n".join(front) + "\n---\n", "# Plan: Greeting (f-DP-1)\n"]
    parts += [f"## {title}\n\n{text}" for title, text in sections.items() if title not in drop]
    return "\n".join(parts)


class FastLaneCheckTests(unittest.TestCase):
    def rules(self, text, tech=TECH):
        return rules(sdp.check_plan(text, tech))

    def test_lite_plan_passes(self):
        self.assertEqual([], self.rules(lite_plan()))

    def test_shipped_lite_template_needs_filling_in(self):
        template = (REPO_ROOT / ".apm/templates/PLAN-LITE.md").read_text(encoding="utf-8")
        self.assertIn("lane: fast", template)
        self.assertIn(("fast_lane_basis", "High"), self.rules(template))
        filled = (template.replace("<existing contract and design this change relies on>", "existing greeting contract and design")
                  .replace("<observable behavior>", "Greets by name")
                  .replace("<path or module>", "src/app.txt")
                  .replace("<AC 1 behavior>", "Greeting works").replace("<test or command that can fail>", "`python -m unittest`"))
        self.assertEqual([], self.rules(filled))

    def test_lite_template_is_short_and_ascii(self):
        template = (REPO_ROOT / ".apm/templates/PLAN-LITE.md").read_text(encoding="utf-8")
        template.encode("ascii")
        self.assertLessEqual(len(template.splitlines()), 45)

    def test_lite_sections_without_the_fast_lane_are_missing_sections(self):
        found = self.rules(lite_plan(lane=None))
        self.assertIn(("section_missing", "High"), found)

    def test_ineligible_shape_is_high(self):
        cases = {
            "size M": {"size": "M"}, "size L": {"size": "L"}, "risk Moderate": {"risk": "Moderate"},
            "risk High": {"risk": "High"}, "uncertainty Bounded": {"uncertainty": "Bounded"},
            "size missing": {"size": None}, "risk missing": {"risk": None}, "uncertainty missing": {"uncertainty": None},
        }
        for label, options in cases.items():
            with self.subTest(label):
                self.assertIn(("fast_lane_shape", "High"), self.rules(lite_plan(**options)))

    def test_open_uncertainty_and_xl_are_critical_and_ineligible(self):
        self.assertEqual([("fast_lane_shape", "High"), ("uncertainty_open", "Critical")],
                         self.rules(lite_plan(uncertainty="Open")))
        self.assertEqual([("fast_lane_shape", "High"), ("size_xl", "Critical")], self.rules(lite_plan(size="XL")))

    def test_a_conflicting_shape_table_cannot_override_the_frontmatter(self):
        text = lite_plan().replace("## Allowed Paths", "## Delivery Shape\n\n" + SHAPE.format(size="M", risk="Low", uncertainty="Resolved")
                                   + "\n## Allowed Paths")
        self.assertIn(("fast_lane_shape", "High"), self.rules(text))

    def test_junk_or_missing_basis_is_high(self):
        junk = ("x", "TBD", "n/a", "short", "<existing contract and design>", "pending", None,
                "TBD TBD TBD", "pending...", "tbd none", "\u200b" * 12, "existing\u200bcontract", "\u200bTBD\u200b TBD\u200b",
                "..........", "--- --- ---")
        for basis in junk:
            with self.subTest(basis=basis):
                self.assertEqual([("fast_lane_basis", "High")], self.rules(lite_plan(basis=basis)))
        self.assertTrue(sdp.weak_statement("\u00a0" * 12))

    def test_real_bases_pass(self):
        for basis in ("spec/foo/DESIGN.md D5, D6", "existing REST contract v2", "existing-greeting-contract",
                      "existing\u00a0greeting contract", "pagination per docs/API.md"):
            with self.subTest(basis=basis):
                self.assertEqual([], self.rules(lite_plan(basis=basis)))
                self.assertFalse(sdp.weak_statement(basis))

    def test_security_trigger_path_is_high_unless_risk_is_raised_and_then_it_is_ineligible(self):
        self.assertEqual([("security_risk", "High")], self.rules(lite_plan(allowed="`src/auth/login.py`")))
        raised = self.rules(lite_plan(risk="Moderate", allowed="`src/auth/login.py`"))
        self.assertEqual([("fast_lane_shape", "High")], raised)

    def test_undeclared_risk_with_a_security_path_is_flagged_for_security_too(self):
        found = self.rules(lite_plan(risk=None, allowed="`src/auth/login.py`"))
        self.assertIn(("security_risk", "High"), found)
        self.assertIn(("fast_lane_shape", "High"), found)

    def test_path_formatting_cannot_hide_a_security_trigger_path(self):
        spellings = {
            "plain bullet": "src/auth/login.py",
            "two plain bullets": "src/app.txt\n- src/auth/login.py",
            "plain annotated": "src/auth/login.py (handler only)",
            "plain with comma annotation": "src/auth/login.py (handler, only), src/app.txt",
            "backtick annotated": "`src/auth/login.py (handler only)`",
            "backtick with a space": "`src/auth/my file.py`",
            "plain with a space": "src/auth/my file.py",
            "numbered bullet": "src/app.txt\n1. src/auth/login.py",
            "trailing prose": "src/auth/login.py handler only",
        }
        for label, allowed in spellings.items():
            with self.subTest(label):
                self.assertIn(("security_risk", "High"), self.rules(lite_plan(allowed=allowed)))

    def test_path_formatting_cannot_hide_a_protected_path(self):
        for allowed in ("migrations/001.sql", "migrations/001.sql (new table)", "`migrations/001 init.sql`",
                        "src/app.txt\n- migrations/001.sql"):
            with self.subTest(allowed):
                self.assertIn(("protected_path", "High"), self.rules(lite_plan(allowed=allowed)))

    def test_table_rows_and_code_fences_in_allowed_paths_are_read(self):
        table = "| Path | Reason |\n| --- | --- |\n| `src/auth/login.py` | handler |\n"
        self.assertIn(("security_risk", "High"), self.rules(lite_plan().replace("- `src/app.txt`\n", table)))
        fenced = "```\nsrc/auth/login.py\n```\n"
        self.assertIn(("security_risk", "High"), self.rules(lite_plan().replace("- `src/app.txt`\n", fenced)))

    def test_an_unreadable_allowed_path_entry_fails_closed(self):
        for allowed in ("`(handler only)`", "(handler only)", "src/app.txt\n- `(see below)`"):
            with self.subTest(allowed):
                self.assertIn(("path_unparsed", "High"), self.rules(lite_plan(allowed=allowed)))
        self.assertIn("path_unparsed", sdp.FAST_LANE_BLOCKING_RULES)

    def test_fast_lane_refuses_entries_that_are_not_one_path_per_element(self):
        refused = (
            "the auth module (src/auth)", "`docs/x.md` (see src/auth/login.py)", "`src/auth/login.py (x) more`",
            "update middleware.ts today", "`src/my file.py`", "src/my file.py", "src/app.txt docs/a.md", "`src/a.py` `src/b.py`",
            "src/app.txt (see docs/a.md)", "src/app.txt (v1.2)", "src/app.txt (all of src/*)", "src/app.txt (a\\b)",
            "src/app.txt\n- docs/my notes.md", "(none)", "none", "<path or module>", "`-`",
            "Only the greeting module may change", "src/app.txt handler only",
            "`src/a.py` - see src/auth/login.py", "`src/a.py` - all of src/*", "`src/a.py` - uses v1.2", "`src/a.py` - a\\b",
            "`src/a.py` - login.py too", "`src/a.py` - `src/b.py`", "- note", "`src/a.py` - why?",
        )
        for allowed in refused:
            with self.subTest(allowed):
                found = sdp.check_plan(lite_plan(allowed=allowed), TECH)
                unparsed = [item for item in found if item["rule"] == "path_unparsed"]
                self.assertEqual(["High"], [item["severity"] for item in unparsed])
                with self.assertRaises(sdp.ProtocolError):
                    sdp.check_fast_lane_eligibility(lite_plan(allowed=allowed), TECH)
        named = [item for item in sdp.check_plan(lite_plan(allowed="src/my file.py"), TECH) if item["rule"] == "path_unparsed"]
        self.assertIn("src/my file.py", named[0]["message"])

    def test_text_after_a_fence_marker_is_an_entry_and_only_bare_fences_are_skipped(self):
        for opener in ("```src/auth/login.py", "~~~ src/auth/login.py", "```` src/auth/login.py", "  ```src/auth/login.py"):
            with self.subTest(opener):
                text = lite_plan().replace("- `src/app.txt`\n", opener + "\n```\n")
                found = self.rules(text)
                self.assertIn(("path_unparsed", "High"), found)
                self.assertIn(("security_risk", "High"), found)
                with self.assertRaises(sdp.ProtocolError):
                    sdp.check_fast_lane_eligibility(text, TECH)
        bare = lite_plan().replace("- `src/app.txt`\n", "```\n`src/app.txt`\n```\n")
        self.assertEqual([], self.rules(bare))
        self.assertEqual((["src/auth/x.py"], []), sdp._path_entries(["```", "src/auth/x.py", "~~~~"], strict=True))
        self.assertEqual((["src/auth/login.py"], []), sdp._path_entries(["```src/auth/login.py"]))

    def test_a_strict_line_is_never_dropped_silently(self):
        for line in ("--- src/auth/login.py", "---src/auth/login.py", "|--- src/auth/login.py"):
            with self.subTest(line):
                paths, unparsed = sdp._path_entries([line], strict=True)
                self.assertTrue(paths or unparsed)
        self.assertEqual(([], []), sdp._path_entries(["| --- | :---: |", "|---|---|", "", "   "], strict=True))

    def test_free_text_notes_after_a_path_are_refused_in_the_fast_lane(self):
        for allowed in ("`src/app.txt` - the greeting", "src/app.txt - the greeting", "`src/app.txt` -- the greeting, v2",
                        "`src/app.txt` \u2014 the greeting", "`src/app.txt` - the greeting.", "`src/a.py`, `src/b.py` - both greeters",
                        "src/app.txt (new file)", "`src/app.txt` (the greeting module)", "tests/test_app.py (greeting tests)",
                        "src/app.txt - new file\n- `docs/a.md` - docs only"):
            with self.subTest(allowed):
                self.assertIn(("path_unparsed", "High"), self.rules(lite_plan(allowed=allowed)))
                with self.assertRaises(sdp.ProtocolError):
                    sdp.check_fast_lane_eligibility(lite_plan(allowed=allowed), TECH)
        self.assertEqual((["src/app.txt"], ["`src/app.txt` - the greeting"]),
                         sdp._path_entries(["`src/app.txt` - the greeting"], strict=True))

    def test_a_note_cannot_hide_an_extensionless_policy_name(self):
        tech = ("- Protected paths: `Dockerfile`, `LICENSE`\n"
                "- Security trigger paths: `secrets`, `Makefile`, `auth/**`\n")
        probes = ("docs/x.md (Dockerfile)", "docs/x.md - Dockerfile", "docs/x.md -- Dockerfile", "docs/x.md \u2014 Dockerfile",
                  "docs/x.md (Makefile)", "`docs/x.md` (Makefile)", "docs/x.md (secrets and Makefile)",
                  "docs/x.md (also touches Dockerfile)", "docs/x.md - LICENSE", "docs/x.md (auth)")
        for allowed in probes:
            with self.subTest(allowed):
                found = sdp.check_plan(lite_plan(allowed=allowed), tech)
                self.assertIn("path_unparsed", [item["rule"] for item in found])
                with self.assertRaises(sdp.ProtocolError):
                    sdp.check_fast_lane_eligibility(lite_plan(allowed=allowed), tech)
        table = "| Path | Reason |\n| --- | --- |\n| docs/x.md (Makefile) | n |\n"
        text = lite_plan().replace("- `src/app.txt`\n", table)
        self.assertIn("path_unparsed", [item["rule"] for item in sdp.check_plan(text, tech)])
        for allowed in ("docs/x.md", "`docs/x.md`"):
            with self.subTest(allowed):
                self.assertEqual([], sdp.check_plan(lite_plan(allowed=allowed), tech))
                self.assertIsNone(sdp.check_fast_lane_eligibility(lite_plan(allowed=allowed), tech))
        lenient = "---\nstatus: draft\n---\n" + plan_body(allowed="docs/x.md (Makefile)", risk="Low")
        self.assertNotIn("path_unparsed", [item["rule"] for item in sdp.check_plan(lenient, tech)])

    def test_a_dash_annotation_cannot_hide_a_path(self):
        for allowed in ("src/app.txt - also src/auth/login.py", "src/app.txt - also login.py", "src/app.txt - also src\\auth\\x",
                        "src/app.txt - also src/*", "src/app.txt - see v1.2", "src/app.txt - `src/auth/login.py`"):
            with self.subTest(allowed):
                self.assertIn(("path_unparsed", "High"), self.rules(lite_plan(allowed=allowed)))
        self.assertIn(("security_risk", "High"), self.rules(lite_plan(allowed="src/app.txt - also src/auth/login.py")))

    def test_a_bare_parenthetical_bullet_is_ignored_next_to_real_paths(self):
        for allowed in ("src/app.txt\n- (none)", "src/app.txt\n- (see below)", "(none)\n- src/app.txt"):
            with self.subTest(allowed):
                self.assertEqual([], self.rules(lite_plan(allowed=allowed)))
        for allowed in ("(none)", "(handler only)", "src/app.txt\n- (see src/auth/login.py)", "src/app.txt\n- `(none)`"):
            with self.subTest(allowed):
                self.assertIn(("path_unparsed", "High"), self.rules(lite_plan(allowed=allowed)))

    def test_slash_less_policy_globs_apply_in_the_fast_lane(self):
        tech = "- Protected paths: `*.sql`, `*.env`\n"
        for allowed in ("`db/x.sql`", "`config/prod.env`", "`src/.env`"):
            with self.subTest(allowed):
                self.assertIn(("protected_path", "High"), rules(sdp.check_plan(lite_plan(allowed=allowed), tech)))

    def test_a_plain_fast_plan_without_notes_is_eligible(self):
        plan = lite_plan(allowed="`src/greeting.py`\n- `tests/test_greeting.py`\n- `docs/greeting.md`")
        self.assertEqual([], self.rules(plan))
        self.assertIsNone(sdp.check_fast_lane_eligibility(plan, TECH))

    def test_the_same_entries_are_not_unparsed_outside_the_fast_lane(self):
        for allowed in ("the auth module (src/auth)", "`src/my file.py`", "(none)", "src/app.txt docs/a.md"):
            with self.subTest(allowed):
                text = "---\nstatus: draft\n---\n" + plan_body(allowed=allowed)
                self.assertNotIn("path_unparsed", [item["rule"] for item in sdp.check_plan(text, None)])

    def test_a_strictly_valid_fast_plan_is_eligible(self):
        valid = lite_plan(allowed="`src/app.txt`, `docs/a.md`;\n- tests/test_app.py\n- `src/{a,b}/**`")
        self.assertEqual([], self.rules(valid))
        self.assertIsNone(sdp.check_fast_lane_eligibility(valid, TECH))

    def test_ordinary_path_spellings_gain_no_findings(self):
        for allowed in ("`src/app.txt`", "src/app.txt", "`src/app.txt`, `docs/a.md`;\n- `docs/b.md`", "src/authors/list.py",
                        "`src/app.txt`.", "`src/(auth)/page.tsx`", "`docs/**`, `docs/*.md`", "`src/{a,b}/**`", "src/app.txt;\n- docs/"):
            with self.subTest(allowed):
                self.assertEqual([], self.rules(lite_plan(allowed=allowed)))
        table = "| Path | Reason |\n| --- | --- |\n| `src/app.txt` | greeting only |\n"
        self.assertEqual([], self.rules(lite_plan().replace("- `src/app.txt`\n", table)))

    def test_protected_paths_and_missing_sections_still_apply(self):
        self.assertEqual([("protected_path", "High")], self.rules(lite_plan(allowed="`.github/workflows/ci.yml`")))
        for title in ("Allowed Paths", "Verification", "Outcome and Demonstration", "Autonomy and Escalation"):
            with self.subTest(title):
                self.assertIn(("section_missing", "High"), self.rules(lite_plan(drop=(title,))))

    def test_unverified_criterion_is_still_high(self):
        text = lite_plan().replace("  1. Greets by name.\n", "  1. Greets by name.\n  2. Blank names greet friend.\n")
        self.assertEqual([("ac_unverified", "High")], self.rules(text))

    def test_unknown_lane_is_high(self):
        self.assertIn(("lane_invalid", "High"), self.rules(lite_plan(lane="turbo")))
        self.assertNotIn("lane_invalid", [rule for rule, _ in self.rules(lite_plan(lane="full"))])


class DesignOnDemandCheckTests(unittest.TestCase):
    def check(self, front, allowed="`src/app.txt`"):
        return rules(sdp.check_plan("---\nstatus: draft\n" + front + "---\n" + plan_body(allowed=allowed), TECH))

    REASON = "design_reason: no contract boundary or data model changes\n"

    def test_not_required_with_a_reason_and_no_contract_path_is_clean(self):
        self.assertEqual([], self.check("design: not-required\n" + self.REASON))
        self.assertEqual([], self.check("design: required\n"))

    def test_not_required_without_a_real_reason_is_high(self):
        for reason in ("", "design_reason: x\n", "design_reason: TBD\n", "design_reason: <why>\n"):
            with self.subTest(reason=reason):
                self.assertEqual([("design_reason", "High")], self.check("design: not-required\n" + reason))

    def test_contract_schema_or_migration_paths_are_medium(self):
        for allowed in ("`db/migrations/001_add.sql`", "`api/openapi.yaml`", "`src/schema/user.json`",
                        "`src/contracts/greeting.py`", "`proto/greeting.proto`", "`src/app.txt`, `db/init.sql`"):
            with self.subTest(allowed=allowed):
                self.assertEqual([("design_contradiction", "Medium")],
                                 self.check("design: not-required\n" + self.REASON, allowed=allowed))

    def test_test_directories_and_unflagged_designs_are_ignored(self):
        self.assertEqual([], self.check("design: not-required\n" + self.REASON, allowed="`tests/contracts/`"))
        self.assertEqual([], self.check("", allowed="`db/migrations/001_add.sql`"))

    def test_unknown_design_value_is_high(self):
        self.assertEqual([("design_invalid", "High")], self.check("design: maybe\n"))


class FastLaneCommandTests(tv.Base):
    def check(self, text):
        package = self.repo.package()
        tv.write_lf(self.repo.root / package / "PLAN.md", text)
        return self.repo.cli(package, "check-plan")

    def test_lite_plan_exits_zero_and_size_m_exits_four(self):
        self.assertEqual((0, {"ok": True, "findings": []}), self.check(lite_plan()))
        code, payload = self.check(lite_plan(size="M"))
        self.assertEqual((sdp.EXIT_FINDINGS, False, [("fast_lane_shape", "High")]), (code, payload["ok"], rules(payload["findings"])))


class PlanningAndBriefGuidanceTests(unittest.TestCase):
    BRIEF_LINES = (
        "| AC | Evidence | Result |", "Developer: <verdict>", "Reviewer: <verdict>", "Findings (Medium and above):",
        "Deviations and remaining risks:", "Changed paths:", "Merge readiness:", "Decide: accept | reject | correct: <text>",
    )

    def test_every_brief_presenter_uses_the_fixed_shape(self):
        apm = REPO_ROOT / ".apm"
        presenters = [apm / "agents/sdp.coordinator.agent.md",
                      apm / "skills/sdp-workflows/SKILL.md", apm / "skills/sdp-delivery-process/references/process-detail.md"]
        for path in presenters:
            text = path.read_text(encoding="utf-8")
            for line in self.BRIEF_LINES:
                with self.subTest(file=path.name, line=line):
                    self.assertIn(line, text)

    def test_planning_runs_the_plan_check_before_reporting_ready(self):
        for path in (REPO_ROOT / ".apm/agents/sdp.planner.agent.md", REPO_ROOT / ".apm/skills/sdp-plan-delivery/SKILL.md"):
            self.assertIn("check-plan", path.read_text(encoding="utf-8"), path.name)


    def test_fast_lane_is_documented_where_plans_are_written_and_delivered(self):
        for relative in (".apm/agents/sdp.planner.agent.md", ".apm/skills/sdp-plan-delivery/SKILL.md",
                         ".apm/prompts/plan-task.prompt.md", ".apm/prompts/deliver.prompt.md"):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(file=relative):
                self.assertIn("fast", text)
                self.assertIn("fast-lane" if relative.endswith("deliver.prompt.md") else "lane: fast", text)
        lite = (REPO_ROOT / ".apm/templates/PLAN-LITE.md").read_bytes()
        mirror = (REPO_ROOT / ".apm/skills/sdp-templates/assets/PLAN-LITE.md").read_bytes()
        self.assertEqual(lite, mirror)


if __name__ == "__main__":
    unittest.main()
