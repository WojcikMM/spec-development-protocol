---
description: Deliver the active plan through implementation, proportionate assurance, and human acceptance.
argument-hint: "[--profile compliance | resume [delivery-id] | inspect | reject | natural-language correction]"
agent: sdp.coordinator
---

Bare `/deliver` is the normal action. It runs the `sdp-workflows` skill, which follows the
validator's `next` action for one package:

1. Resolve the active package: an explicit ID, the `sdp/<delivery-id>` branch,
   `spec/ACTIVE.md`, or the only open package.
2. Treat this command as your approval of the current plan when it is not approved yet, and
   record it bound to that exact plan. An already approved plan is recorded as it is.
3. Select the required Lean, Balanced, or Compliance assurance profile.
4. Implement, review, and run only security/QA stages that policy and risk
   require, each in its own worker context.
5. Stop with a concise acceptance brief.

A fast-lane plan (`lane: fast`, written by `/plan-task --fast`) is delivered the same
way: the steps above all apply, and independent review and human acceptance stay
mandatory.

No delivery ID, revision, digest, or candidate hash is required when active
state is unambiguous. In a package worktree, the branch name selects the
package, so bare `/deliver` works in each worktree independently.

After the brief, accept it or describe what is wrong in normal language. A
bounded correction is repaired and rechecked; a changed contract returns to
planning.

Advanced actions, each a validator command in the `sdp-workflows` skill:

- `--profile compliance` raises the assurance profile (`approve --profile Compliance`
  before approval, `raise-profile` after);
- `resume [delivery-id]` continues from `next`;
- `inspect` reports status without changing anything;
- `reject` records the human's rejection (`transition --to rejected`).

Several plans are approved in one decision with `approve --set <p1>,<p2>,... --by
<human>`, and gate artifacts with `approve-artifact --bundle PRD,BACKLOG,EPIC-*
--slug <slug> --by <human>`; each approval is recorded and fingerprinted per
plan or artifact. `next --queue <p1>,<p2>,...` walks several packages in order,
stops only where a human is needed, and `acceptance-brief --queue` lists every
package awaiting acceptance.

A schema 3 record is read-only history. An open schema 3 package is converted with
`sdp-migrate`; accepted and rejected ones are never rewritten. The command mapping is in
`docs/PROTOCOL.md`.
