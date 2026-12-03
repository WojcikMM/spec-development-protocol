"""Bounded clarification: PRD and backlog authoring ask few, well-formed questions."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

RULE_FILES = (
    ".apm/agents/sdp.prd.agent.md",
    ".apm/agents/sdp.analyst.agent.md",
    ".apm/prompts/create-prd.prompt.md",
    ".apm/prompts/refine-backlog.prompt.md",
)

QUESTION_CAP_PHRASE = "at most 5 questions"
DEFAULT_PHRASE = "recommended default"
RANK_PHRASE = "ranked by impact times uncertainty"
ONE_AT_A_TIME = "one at a time"
INTO_ARTIFACT = "into the artifact"
SKIP_PHRASE = "increased rework risk"


def text(name):
    return (ROOT / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def prose(name):
    """Sentences wrap; check wording against whitespace-normalized prose."""
    return " ".join(text(name).split())


class BoundedClarificationTests(unittest.TestCase):
    def test_every_rules_file_states_the_question_cap(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                self.assertIn(QUESTION_CAP_PHRASE, prose(name), name)

    def test_every_rules_file_states_one_question_at_a_time(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                self.assertIn(ONE_AT_A_TIME, prose(name), name)

    def test_every_rules_file_states_the_recommended_default_shape(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                body = prose(name)
                self.assertIn(DEFAULT_PHRASE, body, name)
                self.assertIn("multiple choice or short answer", body, name)

    def test_every_rules_file_ranks_by_impact_times_uncertainty(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                self.assertIn(RANK_PHRASE, prose(name), name)

    def test_answers_are_written_into_the_artifact(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                self.assertIn(INTO_ARTIFACT, prose(name), name)

    def test_a_skip_is_recorded_as_increased_rework_risk(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                self.assertIn(SKIP_PHRASE, prose(name), name)

    def test_rules_files_stay_ascii_and_small(self):
        for name in RULE_FILES:
            with self.subTest(file=name):
                body = text(name)
                self.assertTrue(body.isascii(), name)
                self.assertLessEqual(len(body.splitlines()), 60, name)


if __name__ == "__main__":
    unittest.main()
