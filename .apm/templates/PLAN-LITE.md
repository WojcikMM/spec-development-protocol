---
status: draft
approved_by: pending
approved_at: pending
lane: fast
size: S
risk: Low
uncertainty: Resolved
basis: <existing contract and design this change relies on>
---

# Plan: <Change Title> (<delivery-id>)

## Outcome and Demonstration

- **Outcome**: <what will work when this is accepted>
- **Demonstration**: <short reproducible way to observe it>
- **Acceptance criteria**:
  1. <observable behavior>
- **Non-goals**: <explicit exclusions>

<!-- Allowed Paths: exactly one backticked path or glob per bullet, no notes after it; put commentary outside this section. -->

## Allowed Paths

- `<path or module>`

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| <AC 1 behavior> | <test or command that can fail> | <result> |

## Autonomy and Escalation

- Developer owns naming, local design, and adjacent tests inside the allowed
  paths.
- Replan for: changed public behavior, new dependency, wider security or data
  boundary, destructive operation, weakened criterion, or paths outside the list.
- Fast lane is only for size S, risk Low, uncertainty Resolved. Anything else
  uses the full `PLAN.md`.
