---
description: Create an implementation-grade plan for the active delivery package.
argument-hint: "[--fast \"<change>\" | optional story or coherent package selection]"
agent: sdp.planner
---

The planner resolves `spec/ACTIVE.md` and asks for a package choice only when
selection is ambiguous. It writes a concise
`spec/<slug>/deliveries/<delivery-id>/PLAN.md` containing outcome,
non-goals, decisions, change boundary, ordered work, verification, risk,
assurance profile, and implementation autonomy.

`--fast "<change>"` writes the plan from `PLAN-LITE.md` instead (about 15 lines,
`lane: fast` and a real `basis:`), with no upstream artifacts. It is only for a
size S, risk Low, uncertainty Resolved change; `check-plan` rejects anything
else, and the planner then writes a full plan. Independent review and human
acceptance still apply.

When other packages are open, the plan also records whether this package is
`independent`, `additive-overlap`, or `sequenced` relative to them, so packages
can be delivered in parallel git worktrees and merged cleanly. A human can
approve several already-written plans in one decision (`approve --set`) and
deliver them as a queue that stops only where a human is needed.

XL scope or Open uncertainty returns to refinement/design.

Review the resulting plan, then run bare `/deliver` to approve and execute it.
