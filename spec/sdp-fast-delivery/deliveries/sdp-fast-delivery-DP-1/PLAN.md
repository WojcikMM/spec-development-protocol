---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-26T14:50:06+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D5, D6 (approve DESIGN.md first)
---

# Plan: Pre-Approval Plan Check and Fixed Acceptance Brief (sdp-fast-delivery-DP-1)

## Outcome and Demonstration

- **Outcome**: `sdp.py check-plan` reports plan defects before approval as
  severity-ranked findings. Every acceptance brief uses one fixed, scannable
  shape.
- **Demonstration**: run
  `python .apm/skills/sdp-core/scripts/sdp.py --repo . --package <pkg> --json check-plan`
  on a plan seeded with defects. It lists a missing verification row as High
  and an XL size as Critical, and exits non-zero only on Critical or High.
- **Acceptance criteria**:
  1. `check-plan` is read-only. It never writes the plan, the run record, or
     `ACTIVE.md`.
  2. It detects each D5 rule:
     - missing sections;
     - an AC with no verification row;
     - a verification row without a command or observable check;
     - XL size or Open uncertainty;
     - an allowed path that matches a protected path;
     - Low risk with a security-trigger path;
     - a `doc_sync` rule from `TECH.md`.
  3. Output is a JSON list of `{rule, severity, message, location}`, with a
     human summary when `--json` is absent. Exit code: 0 for clean or
     Medium/Low only, 4 for any Critical/High.
  4. `sdp-plan-delivery` runs `check-plan` before it reports a plan as ready.
     `sdp.orchestrator`, `sdp.coordinator` and `sdp-workflows` present the D6
     brief shape.
  5. Existing plans in `spec/` still parse. `check-plan` treats missing
     optional sections as findings, not crashes.
- **Non-goals**:
  - No auto-approval.
  - No LLM-judged rules inside the validator.
  - No change to approval or fingerprint semantics.

## Relevant Context and Decisions

- Read:
  - `parse_plan`, `split_plan` and `parse_frontmatter`, plus the parser and
    `run` functions in `.apm/skills/sdp-core/scripts/sdp.py`;
  - `tests/contracts/test_validator.py`;
  - `.apm/templates/PLAN.md`;
  - `.apm/templates/TECH.md` §5.
- Settled:
  - The section names come from `.apm/templates/PLAN.md`.
  - Protected and doc-sync rules come from optional `TECH.md` §5 bullets.
  - Use exit code 4; codes 2 and 3 are taken (check `main`).
- Open to developer:
  - the rule-table structure;
  - the heading-matching tolerance.

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | M |
| Risk | Low |
| Uncertainty | Resolved |
| Assurance profile | Balanced |
| Security policy | risk-based (it parses untrusted Markdown, so reuse `read_limited` caps) |

## Change Boundary

- **Allowed paths**:
  - `.apm/skills/sdp-core/scripts/sdp.py`;
  - `tests/contracts/`;
  - `.apm/skills/sdp-plan-delivery/SKILL.md` and its `evals/cases.json`;
  - `.apm/skills/sdp-workflows/SKILL.md`;
  - `.apm/agents/sdp.orchestrator.agent.md`, `sdp.coordinator.agent.md` and
    `sdp.planner.agent.md`;
  - `.apm/templates/TECH.md` and its synced copy in
    `.apm/skills/sdp-templates/assets/`;
  - `.apm/skills/sdp-delivery-process/references/process-detail.md`;
  - `docs/PROTOCOL.md`, `docs/REFERENCE.md` and `docs/WORKFLOW.md`;
  - `README.md` and `CHANGELOG.md`;
  - this package folder.
- **Exclusions**:
  - workflow JSON;
  - record schema;
  - approval code paths.

## Parallel Delivery

- **Open packages compared**: sdp-fast-delivery-DP-2.
- **Verdict**: additive-overlap.
- **Shared hotspot**: `sdp.py`, in the `parser()` registration and the `run`
  dispatch. Add a self-contained subcommand block, without reordering.

## Work

1. Add the rule table and the `check_plan(plan_text, tech_text)` function.
   Verify with new unit tests per rule in `tests/contracts/test_validator.py`.
2. Add the `check-plan` subcommand with JSON and human output and exit codes.
   Verify with `python scripts/run-suites.py contracts`.
3. Add optional `protected_paths` and `doc_sync` bullets to TECH.md §5, then
   run `bash scripts/sync-templates.sh`.
   Verify with `bash scripts/sync-templates.sh --check`.
4. Update the planner skill, agents and workflow skill: run check-plan, and use
   the D6 brief. Verify with `python scripts/run-suites.py skills`.
5. Update the docs and the CHANGELOG Unreleased section.
   Verify with `python scripts/run-suites.py release`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Read-only | test snapshots the package dir before and after | unchanged |
| Each D5 rule | one failing-fixture test per rule | finding with the stated severity |
| Exit codes | tests for the clean, Medium-only and High cases | 0 / 0 / 4 |
| Existing plans tolerated | run over every `spec/**/PLAN.md` in a test | no exception |
| Brief shape in agents | `tests/skills` assertion on the brief headings | present |
| Full battery | `bash scripts/check-all.sh` | pass |

## Applicable Risk and Recovery

- Security: input size caps, and no path traversal from glob rules
  (match against strings only).
- Rollback: the change is additive. Remove the subcommand.

## Autonomy and Escalation

- The standard SDP autonomy rules apply.
- Replan if `check-plan` must alter approval, or if a rule needs a new plan
  field.
