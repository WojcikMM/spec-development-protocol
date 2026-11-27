---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-26T14:50:06+01:00
---

# Design: Faster Delivery With Retained Control

## Problem

A typical feature with 3 epics and 3 packages needs 12 blocking human stops:
PRD, BACKLOG, 3 epics, DESIGN, 3 plans, and 3 acceptances. Assurance stages
run one at a time, records are verbose prose, and two delivery engines exist.

To go faster, the owner has already used an informal "standing exception" in
chat: no wait for acceptance, plus self-commit. It appears in
`sdp-2-feature-DP-4`, `sdp-2-release-DP-5` and `sdp-2-release-DP-6`. That
exception has no scope, no expiry and no validator enforcement. This design
replaces it with checked mechanisms.

## Goals and Non-Goals

Goals:

- Fewer blocking human stops for low-risk work.
- Shorter wall-clock assurance.
- Fewer repair loops.
- Smaller records.
- One delivery engine.

Non-goals:

- No automatic push, merge, deploy, publish, or tag.
- No skipping of independent review.
- No delegation in the Compliance profile.
- No hosted service.
- No change to package-scoped state or worktree safety.

## Decisions

### D1 - Core approval rule (approved by the owner on 2026-11-26)

The rule "Only a named human approves" becomes:

> Only a named human approves, either directly or through an unexpired, scoped
> approval policy that the human approved. A record of a policy decision names
> the policy and its grantor. An agent never authors or approves its own
> policy.

### D2 - Approval policy artifact

The policy lives in `spec/APPROVAL-POLICY.md`. It is a gate-style artifact
with `status`, `approved_by` and `approved_at`, approved through
`approve-artifact`, and fingerprinted. Any edit voids it.

Its flat frontmatter holds only the fields the validator reads, as inline
lists:

```yaml
policy_id: fast-lane-2026-12
expires_at: <ISO>
max_auto_accepts: 10
auto_plan_sizes: [S]
auto_plan_risks: [Low]
auto_plan_uncertainty: [Resolved]
auto_profiles: [Lean, Balanced]
auto_accept_max_severity: Low
auto_accept_max_repairs: 0
never_delegate_paths: [.github/workflows/**, "**/migrations/**"]
never_delegate_changes: [public-contract, dependency, data-boundary, destructive, release]
on_accept: none            # none | commit (local commit only)
```

A package qualifies for auto plan approval only when all of these hold:

- every listed plan condition matches;
- no security trigger is set;
- `check-plan` reports no Critical or High finding;
- no allowed path matches `never_delegate_paths`.

A package qualifies for auto acceptance only when all of these hold:

- every required stage passed;
- no finding is above `auto_accept_max_severity`;
- repairs are within `auto_accept_max_repairs`;
- changed paths are within allowed paths;
- the auto-accept counter is below `max_auto_accepts`.

The Compliance profile disables both.

Delegated decisions are recorded as `decided_by: policy:<policy_id>`, together
with `granted_by` and `policy_fingerprint`.

### D3 - Review digest

`sdp.py digest` lists the policy decisions that have not been acknowledged.
For each one it shows the outcome line, changed paths, a diff command, and the
revert approach.

`digest --ack --by <human>` records the acknowledgement and resets the
counter. A human may mark a delegated acceptance `post_hoc: rejected` with a
reason. The package stays `accepted`, and the revert is new work. When the
counter is at `max_auto_accepts`, every further decision goes to a human.

### D4 - Parallel assurance

After the developer passes, `next` returns `run-stages`, which lists every
required independent stage still pending for the current candidate. A failing
verdict triggers repair only after every dispatched stage has reported a
result or `blocked`. The repair then receives the merged findings.

Hosts without the `parallel-workers` capability get the current sequential
`run-stage` order. Independence and the repair ceiling are unchanged.

### D5 - Plan check

`sdp.py check-plan` is read-only and deterministic. It reports findings with
`Critical | High | Medium | Low` severity:

- missing required plan sections;
- an acceptance criterion with no verification row;
- verification with no command or observable check;
- XL size or Open uncertainty;
- allowed paths that match the protected or `never_delegate` paths;
- Low risk declared while a security-trigger path is in the boundary;
- doc-sync rules declared in `TECH.md` §5 (`doc_sync`: when a changed path
  matches X, require Y in the boundary).

### D6 - Acceptance brief

The acceptance brief has a fixed shape of about 20 lines or fewer:

- outcome and demo command;
- an acceptance-criteria table (AC, evidence, result);
- one line per stage verdict;
- findings of Medium or above;
- deviations;
- changed paths;
- merge readiness.

It ends with the options `accept | reject | correct: <text>`.

### D7 - Fast lane

Plans for small changes use `PLAN-LITE.md` with `lane: fast`.
`check-plan` rejects a fast-lane plan unless it is S, Low and Resolved.

Upstream artifacts are replaced by `basis:`, which follows the existing
lightweight rules. Independent review stays, and a security trigger still
runs the security stage. With D2, a fast-lane package can run with no blocking
human stop. Otherwise it has one plan stop and one acceptance stop.

### D8 - Plan sets and queue

`approve --set <id,id,...> --by <human>` approves several plans in one
decision, binding each plan's own fingerprint. Editing one plan voids only
that plan.

`next --queue` walks the approved set in order. It stops at the first package
that needs a human, and it can produce one consolidated acceptance brief for
every package waiting for acceptance.

`approve-artifact --bundle PRD,BACKLOG,EPIC-*` approves upstream artifacts in
one decision, with a fingerprint per artifact.

### D9 - Design on demand

`DESIGN.md` is required only when a package introduces or changes a public
contract, boundary, or data model. Otherwise the plan's settled decisions are
enough, recorded with `design: not-required` and a reason. `check-plan` flags
a contradiction.

### D10 - One engine

The schema 4 validator-driven workflow becomes the only engine, and `/deliver`
routes to it. Schema 3 run records stay readable, and the migration converts
an open schema 3 package or refuses it with guidance. Accepted records are not
rewritten. D2-D8 are built only in schema 4.

### D11 - Lean records

- A `HISTORY.md` entry is at most about 15 lines.
- Run-record `checks` are short commands or identifiers.
- The validator warns, without blocking, above size thresholds.
- Compliance keeps full evidence.

### D12 - Bounded clarification

`sdp.prd` and `sdp.analyst` ask at most 5 questions, one at a time. Each
question is multiple choice with a recommended default, ranked by impact times
uncertainty. The answers are written into the artifact. A skip is allowed and
is recorded as increased rework risk.

### D13 - Stats

`sdp.py stats` is read-only. From the run records it derives:

- human stops per package;
- time from plan to acceptance;
- repair rate;
- auto-accept rate;
- post-hoc rejection rate;
- findings by stage.

## Package Order

| Package | Decisions | Sequenced after |
| --- | --- | --- |
| sdp-fast-delivery-DP-1 | D5, D6 | - |
| sdp-fast-delivery-DP-2 | D4 | - (additive-overlap with DP-1 in `sdp.py`) |
| sdp-fast-delivery-DP-3 | D7, D9 | DP-1 |
| sdp-fast-delivery-DP-4 | D10 | DP-2, DP-3 |
| sdp-fast-delivery-DP-5 | D1, D2, D3 | DP-4 |
| sdp-fast-delivery-DP-6 | D8 | DP-5 |
| sdp-fast-delivery-DP-7 | D11, D12, D13 | DP-5 |

## Risks

- **Delegation could be abused or drift.** Mitigations: expiry, a counter, the
  digest, `never_delegate`, no Compliance delegation, and a security review of
  DP-5.
- **Parallel workers on hosts that are not qualified.** Mitigation: a
  capability flag with sequential fallback.
- **Engine convergence while host delivery is unqualified.** The host profiles
  record `delivery_executed: false`. Mitigation: DP-4 acceptance requires one
  real end-to-end delivery on one host, with evidence.
