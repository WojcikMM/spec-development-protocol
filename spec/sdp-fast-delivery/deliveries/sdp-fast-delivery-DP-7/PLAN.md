---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-27T12:05:00+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D11, D12, D13 (approve DESIGN.md first)
sequenced_after: [sdp-fast-delivery-DP-5]
---

# Plan: Bounded Clarification, Lean Records, and Delivery Stats (sdp-fast-delivery-DP-7)

## Outcome and Demonstration

- **Outcome**:
  - PRD and backlog authoring ask at most 5 targeted questions, each with a
    recommended default.
  - Delivery records stay compact.
  - `sdp.py stats` shows whether speed changes cost control.
- **Demonstration**: `python .apm/skills/sdp-core/scripts/sdp.py --repo . --json stats`
  over `spec/` reports these figures per package and in aggregate:
  - human stops;
  - plan-to-acceptance time;
  - repair rate;
  - auto-accept and post-hoc rejection rates;
  - findings by stage.
- **Acceptance criteria**:
  1. `sdp.prd`, `sdp.analyst` and their prompts follow D12:
     - at most 5 questions, asked one at a time;
     - multiple choice or short answers, each with a recommended default;
     - ranked by a coverage taxonomy;
     - answers written into the artifact;
     - a skip records the rework risk.
  2. The `HISTORY.md` and `DELIVERY-RUN.json` templates and agent guidance
     cap entry length. The validator emits a non-blocking `warnings` entry
     when a HISTORY entry exceeds about 15 lines or a `checks` item exceeds
     about 160 characters. Compliance is exempt.
  3. `stats` is read-only. It handles schema 3 and schema 4 records, and
     marks metrics as unavailable when fields are absent.
- **Non-goals**:
  - No rewriting of existing records.
  - No telemetry upload.

## Relevant Context and Decisions

- Read:
  - `.apm/agents/sdp.prd.agent.md` and `sdp.analyst.agent.md`;
  - `.apm/prompts/create-prd.prompt.md` and `refine-backlog.prompt.md`;
  - `.apm/templates/HISTORY.md` and `DELIVERY-RUN.json`;
  - `sdp.py` `validate`/`inspect`;
  - existing records under `spec/` (the stats fixtures).

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | M |
| Risk | Low |
| Uncertainty | Resolved |
| Assurance profile | Lean |
| Security policy | risk-based (not triggered) |

## Change Boundary

- **Allowed paths**:
  - the agents and prompts named above;
  - `.apm/templates/HISTORY.md` and `DELIVERY-RUN.json`, plus the synced
    assets;
  - `sdp.py`;
  - `tests/contracts/` and `tests/skills/`;
  - `.apm/skills/sdp-delivery-process/`;
  - `docs/REFERENCE.md` and `docs/WORKFLOW.md`;
  - `README.md` and `CHANGELOG.md`;
  - this folder.
- **Exclusions**: changes to existing `spec/` records.

## Work

1. Add the clarification rules to the agents and prompts. Verify with
   `python scripts/run-suites.py skills` (assert the question cap and default
   wording).
2. Add the template caps and validator warnings. Verify with contract tests:
   over the cap gives a warning, Compliance gives none, and the exit code is
   unchanged.
3. Add `stats`. Verify with contract tests over fixtures and a
   read-only snapshot test.
4. Update the docs and CHANGELOG. Verify with `bash scripts/check-all.sh`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Clarify rules present | skills test | cap and default wording asserted |
| Size warnings | contract tests | warning only, not an error |
| Stats correctness | fixture test | expected numbers |
| Stats read-only | snapshot test | unchanged tree |

## Autonomy and Escalation

- The standard rules apply.
- Replan if the warnings must block.
