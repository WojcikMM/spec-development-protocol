---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-27T12:05:00+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D8 (approve DESIGN.md first)
sequenced_after: [sdp-fast-delivery-DP-5]
---

# Plan: Plan Sets, Queued Delivery, and Bundle Approval (sdp-fast-delivery-DP-6)

## Outcome and Demonstration

- **Outcome**: a human approves several package plans in one decision, and
  approves PRD, BACKLOG and EPICs in one decision. Packages are delivered as
  a queue that stops only where a human is needed. Waiting packages are
  accepted through one consolidated brief.
- **Demonstration**: in a scenario with 3 plans:
  1. `approve --set A,B,C --by <human>` approves all three.
  2. `next --queue` runs A, then B, then C.
  3. Editing B voids only B.
  4. `acceptance-brief --queue` covers A and C.
- **Acceptance criteria**:
  1. `approve --set` binds each plan's own fingerprint in one human decision.
     A plan that fails `check-plan` with Critical/High blocks the whole set
     and names the failing plan.
  2. Editing one plan after set approval voids only that plan.
  3. `next --queue` returns the next actionable package in set order.
     `sequenced_after` is respected. The queue stops at the first
     human-owned action and names the package.
  4. A consolidated brief lists every `awaiting-acceptance` package in the D6
     shape. The human can then accept all, accept some, or reject some, and
     each decision is recorded per package.
  5. `approve-artifact --bundle PRD,BACKLOG,EPIC-*` approves each artifact
     with its own fingerprint in one call. It refuses if any of them is a
     placeholder or was changed.
  6. Delegation (DP-5) still applies per package within a queue.
- **Non-goals**:
  - No automatic worktree creation.
  - No cross-package merge.

## Relevant Context and Decisions

- Read:
  - `approve_plan`, `approve_artifact`, `feature_next`, `package_statuses`
    and `prerequisite_statuses` in `sdp.py`;
  - `tests/contracts/test_feature.py`.

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | L |
| Risk | Moderate (approval scope) |
| Uncertainty | Resolved |
| Assurance profile | Balanced, plus security review |
| Security policy | risk-based (triggered: approval logic) |

## Change Boundary

- **Allowed paths**:
  - `sdp.py`;
  - `tests/contracts/`;
  - `.apm/skills/sdp-workflows/`;
  - `.apm/skills/sdp-plan-delivery/`;
  - `.apm/agents/` (planner and coordinator);
  - `.apm/prompts/plan-task.prompt.md` and `deliver.prompt.md`;
  - `.apm/skills/sdp-delivery-process/`;
  - `docs/`, `README.md` and `CHANGELOG.md`;
  - this folder.
- **Exclusions**: record schema changes beyond an optional `set_id` field.

## Work

1. Add `approve --set` with per-plan binding and set-level refusal. Verify
   with contract tests.
2. Add `next --queue` with sequencing and stop rules. Verify with a
   3-package scenario test.
3. Add the consolidated brief and per-package decisions. Verify with
   contract tests.
4. Add `approve-artifact --bundle`. Verify with feature tests.
5. Update the skills, prompts, docs and CHANGELOG. Verify with
   `bash scripts/check-all.sh`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Set approval binding | edit-one-plan test | only that plan is voided |
| Set refusal | one plan with a High finding | whole set refused, plan named |
| Queue order and stop | scenario | stops at the first human action |
| Consolidated decisions | test | per-package records |
| Bundle approval | feature test | per-artifact fingerprints |

## Autonomy and Escalation

- The standard rules apply.
- Replan if the queue needs parallel execution inside one tree.
