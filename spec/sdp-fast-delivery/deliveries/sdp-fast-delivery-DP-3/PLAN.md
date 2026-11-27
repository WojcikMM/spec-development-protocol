---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-27T12:05:00+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D7, D9 (approve DESIGN.md first)
sequenced_after: [sdp-fast-delivery-DP-1]
---

# Plan: Fast Lane With PLAN-LITE and Design on Demand (sdp-fast-delivery-DP-3)

## Outcome and Demonstration

- **Outcome**: an S/Low/Resolved change can be planned in about 15 lines, with
  no upstream artifacts, and still keeps independent review and acceptance.
  `DESIGN.md` is required only when a contract, boundary or data model
  changes.
- **Demonstration**:
  - `/plan-task --fast "<change>"` writes a `PLAN-LITE.md`-shaped `PLAN.md`
    with `lane: fast` and `basis:`.
  - `check-plan` passes it.
  - Setting `size: M` makes `check-plan` report High.
- **Acceptance criteria**:
  1. A new `PLAN-LITE.md` template exists in `.apm/templates/` and in the
     synced assets. It contains outcome, non-goals, basis, allowed paths,
     ACs, verification and autonomy.
  2. `check-plan` accepts the lite sections when `lane: fast` is set. It
     reports High if the plan is not S/Low/Resolved, and High if a
     security-trigger path is in the boundary without `risk` of Moderate or
     higher.
  3. The feature workflow's gate check accepts `lane: fast` plans with a
     non-placeholder `basis`, using the same rules as `gates: lightweight`.
  4. A full plan may set `design: not-required` with a reason. `check-plan`
     reports Medium when the boundary names contract, schema or migration
     paths.
  5. The `/plan-task` and `/deliver` prompts and `sdp.planner` document the
     fast lane. Review and acceptance remain mandatory.
- **Non-goals**:
  - No auto-approval (DP-5).
  - No new stage skipping.

## Relevant Context and Decisions

- Read:
  - `check_plan_gates` and `plan_is_approved` in `sdp.py`;
  - `.apm/templates/PLAN.md`;
  - `.apm/prompts/plan-task.prompt.md`;
  - `.apm/prompts/deliver.prompt.md`;
  - `scripts/sync-templates.sh`;
  - the packaging tests that enumerate templates.

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | M |
| Risk | Moderate (gate relaxation) |
| Uncertainty | Resolved |
| Assurance profile | Balanced, with security review (it changes gate enforcement) |
| Security policy | risk-based (triggered: approval and gate logic) |

## Change Boundary

- **Allowed paths**:
  - `.apm/templates/PLAN-LITE.md` and its synced asset;
  - `.apm/skills/sdp-templates/SKILL.md`;
  - `sdp.py`;
  - `tests/contracts/`, `tests/packaging/` and `tests/skills/`;
  - `.apm/skills/sdp-plan-delivery/`;
  - `.apm/prompts/plan-task.prompt.md` and `deliver.prompt.md`;
  - `.apm/agents/sdp.planner.agent.md`;
  - `.apm/skills/sdp-delivery-process/`;
  - `.apm/instructions/sdlc-process.instructions.md`, then regenerate
    `AGENTS.md` with `apm compile` if the check requires it;
  - the migrate manifest, only if new template paths must be known;
  - `docs/WORKFLOW.md`, `docs/PROTOCOL.md`, `docs/REFERENCE.md` and
    `docs/INSTALLATION.md` (template list);
  - `README.md` and `CHANGELOG.md`;
  - this folder.
- **Exclusions**: the stage list and the acceptance logic.

## Work

1. Add the template and sync it. Verify with
   `bash scripts/sync-templates.sh --check` and
   `python scripts/run-suites.py packaging`.
2. Extend `check-plan` and `check_plan_gates` for `lane: fast` and
   `design: not-required`. Verify with new contract tests, including the
   rejection cases.
3. Update the planner skill, prompts and agent. Verify with
   `python scripts/run-suites.py skills`.
4. Update the docs and CHANGELOG. Verify with `bash scripts/check-all.sh`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Template shipped | packaging tests | present in the bundles |
| Eligibility enforced | contract tests: M, Moderate, Open, auth path | High findings |
| Gate accepts a fast plan with basis | feature workflow test | approve succeeds |
| Junk basis refused | test with `basis: x` | refused |
| design: not-required flag | contract test with a migration path | Medium |

## Autonomy and Escalation

- The standard rules apply.
- Replan if the fast lane would need to skip any stage.
