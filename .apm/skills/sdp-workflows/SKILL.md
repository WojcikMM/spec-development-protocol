---
name: sdp-workflows
description: Runs an SDP delivery workflow for one package by following the validator's next-action output; the engine behind /deliver. Use when coordinating a delivery from approved plan through implementation, independent review, specialist stages, and human acceptance, including resuming an interrupted run, inspecting or rejecting a package, raising the profile to Compliance, handling a failed review, or reporting status.
---

# Run a Delivery Workflow

## Purpose

Coordinate one delivery package without carrying state in your head. The validator
decides what happens next; you dispatch the work and record what came back.

## Prerequisites

- `sdp-core` is installed beside this skill (the validator finds workflow
  definitions in the sibling `sdp-workflows/workflows` folder; set
  `SDP_WORKFLOW_DIR` to override). Python 3.9+ and Git are available.
- A package folder `spec/<slug>/deliveries/<id>/` with a `PLAN.md`.
- A host that can run workers in separate contexts for review and specialists. If it
  cannot, stop at the block the validator reports; do not review your own work.

## Workflows

| Workflow | Definition | Use for |
| --- | --- | --- |
| `bug` | `workflows/bug.json` | fixing a reported defect |
| `feature` | `workflows/feature.json` | a new capability or material behavior change |

The feature workflow adds three upstream gates (PRD, backlog and epics, design) before any
package is planned. Gate state is derived from each artifact's own approval fields, not
stored anywhere else.

## Feature loop

Set `F` to `python <sdp-core>/scripts/sdp.py --repo <repo> --json` (no `--package`).

1. Run `F feature-next --slug <slug>`. Actions:
   - `complete-gate` or `fix-artifact`: a worker authors or repairs the named artifact
     as a draft through its `entry_point` (for example `/create-prd`). Never approve it.
   - `await-gate-approval`: show the human the exact artifact at `path`. When they
     approve, run `F approve-artifact --path <path> --by <their name>
     --expect-fingerprint <artifact_fingerprint>`. On `artifact_changed`, show it again.
   - `plan-package`: run the `sdp-plan-delivery` skill for one coherent package from
     `available_stories`, then continue with the package loop below.
   - `continue-packages`: run the package loop for each open package.
   - `blocked-stories`, `close-audits`: stop and report. `feature-complete`: report it.
2. Shared specs cannot be approved or edited while a package is being delivered; finish
   or reject the package first.
3. A plan may set `gates: lightweight` or `lane: fast`, with `basis: <the existing
   contract and design it relies on>`, when the human has approved a lightweight path or
   the change fits the fast lane (size S, risk Low, uncertainty Resolved). It still needs
   this plan, independent review, and human acceptance. A full plan may set
   `design: not-required` with a `design_reason` to skip only the DESIGN gate. Approve
   plans with `--workflow feature`.

## Entry command: `/deliver`

`/deliver` runs this skill for one package; `/run-workflow` is an alias for it. Resolve
the package in this order and stop at the first unambiguous match: an explicit delivery
ID; the current branch `sdp/<delivery-id>`; `current_delivery` in `spec/ACTIVE.md`; the
only open package under `spec/*/deliveries/`; otherwise ask once and record the choice in
`spec/ACTIVE.md` (pointer fields only). A package is open unless `V inspect` reports
`accepted` or `rejected`; a package with a `PLAN.md` and no run record is planned. Use the
workflow named in the record; before a record exists use `feature` for a package of a
feature slug and `bug` otherwise (`--workflow <name>` on `next` and `approve`).

A record that `V inspect` reports with `legacy: true` is schema 3 history. The validator
only reads it. Accepted and rejected ones stay as they are. An open one is converted with
`sdp-migrate preview` and `apply`, never edited by hand or driven with the commands below.

| `/deliver` | Validator commands |
| --- | --- |
| bare `/deliver` | `V next`, then the loop below. A plan that is not yet approved (`await-plan-approval`) is approved by the human's own `/deliver` on the plan they reviewed: state the plan title, size, risk, and the fingerprint, then run `V approve --by <their name> --expect-plan-fingerprint <plan_fingerprint>` (ask once for the name if it is unknown). An approved `PLAN.md` (`approve-plan`) is recorded with its own approver. |
| several packages | `SV = python <sdp-core>/scripts/sdp.py --repo <repo> --json` (no `--package`). `SV approve --set <p1>,<p2>,... --by <human> [--set-id <name>]` binds each plan to the human's decision and tags each run record with the optional set id; a plan that fails `check-plan` with a Critical or High finding refuses the whole set and names the failing plan. `SV next --queue <p1>,<p2>,...` returns the next actionable package in that order, stops at the first human-owned action, and names the package; packages that are `awaiting-acceptance` are collected for `SV acceptance-brief --queue <p1>,<p2>,...`, which lists every awaiting package with its recorded stage results and the per-package decision commands (`--package <p> transition --to ...`; the flag precedes the subcommand). With an approved policy, a queue package that qualifies can still be delegated (`V delegate --decision plan`); every other human-owned action stops the walk. |
| gate artifacts together | `SV approve-artifact --bundle PRD,BACKLOG,EPIC-* --slug <slug> --by <human>` approves each named artifact with its own fingerprint (`--expect-fingerprint <f1>,<f2>,...` from `F feature-next`, optional but binds each); any placeholder, changed, or missing artifact refuses the whole bundle and names it. |
| `--profile compliance` | Before the first approval, add `--profile Compliance` to `V approve`. Afterwards run `V raise-profile --to Compliance --expected-revision <n>`; it refuses a lower profile and, in `awaiting-acceptance`, tells you to request changes first. Then `V next` dispatches the added stages. |
| `resume [delivery-id]` | `V next` for the only interrupted package; ask for the ID only when several open packages are ambiguous. `start-delivery` and `resume-delivery` run `V transition --to delivering`; a `run-stages` action returns only the stages still outstanding. |
| `inspect` | Read only: `V inspect` and `V next`. Without a resolvable package, run `V inspect` in each open package folder and list status, branch (`sdp/<id>`), and worktree from `git worktree list`. |
| `reject` | `V transition --to rejected --decided-by <human> --reason <why> --expected-revision <n>` on the awaiting package. |
| a correction after the brief | Bounded (inside the outcome and boundary): `V transition --to changes-requested --decided-by <human> --reason <text>`, then the loop repairs and reruns the invalidated stages; use `--human-guided` on the next `--to delivering` after the autonomous ceiling. A changed contract, scope, or risk: `V transition --to changes-requested ...` then `V transition --to planned --reason <why>`, and replan. A rejection: the `reject` row. |

## Package loop (both workflows)

## Procedure

Set `V` to `python <sdp-core>/scripts/sdp.py --repo <repo> --package <package> --json`,
where `<sdp-core>` is the sibling folder `../sdp-core` next to this skill's folder (do
not search the disk for it).

Capabilities: run `V next --host <name>` when a profile exists in this skill's `hosts/`
folder (`copilot-cli`, `claude-code`). Only capabilities a profile has verified with
evidence count; an unverified host blocks the workflow. Use `--capabilities` only with a
list the human told you the host can really provide, and never to get past a block
yourself.

1. Run `V next`. It returns one action and who owns it. Do exactly that action.
2. Act on the result:
   - `await-plan-approval` or `await-human-decision`: stop and ask the human. Name
     the options. Never decide for them. For plan approval, show the human the exact
     plan (a human's own bare `/deliver` on a reviewed plan counts, see above); when they approve, run `V approve --by <their name>
     --expect-plan-fingerprint <plan_fingerprint from next>` so the approval binds to
     what they saw. If it reports `plan_changed`, show the new plan and ask again.
   - `approve-plan`: PLAN.md is already marked approved by a human but no run record
     exists. Record it with `V approve --by <approved_by from next>
     --expect-plan-fingerprint <plan_fingerprint from next>`. Do not substitute your
     own name or ask the human to repeat themselves.
   - `start-delivery` or `resume-delivery`: run `V transition --to delivering
     --expected-revision <n> --host <name>` (or the same human-supplied
     `--capabilities` list you used with `next`). The run record stores where the
     capabilities came from (`host:<name>` or `explicit`).
   - `run-stage`: dispatch the named skill in a worker context with the stated
     isolation, give it only the plan outcome, criteria, boundary, changed paths,
     prior findings, and checks, then record its verdict with the `record_with`
     command. A developer repair must change the candidate first.
   - `run-stages` (only when the host profile verifies `parallel-workers`): dispatch every
     stage in `workers` at the same time, each in its own worker context with the stated
     isolation and the same candidate, then record each verdict with that worker's
     `record_with` command (it ends in `--parallel`; re-read the revision after each
     record). Do not start the repair yourself: a failing stage keeps the package
     `delivering` until every listed stage has reported, then `next` moves on. If the
     run is interrupted, `next` returns the stages still outstanding. If recording a
     verdict is refused with `invalid_transition` because another stage blocked the
     package, do not retry it: resolve the block, then `next` re-dispatches the stages
     that must rerun.
   - `request-acceptance`: run `V transition --to awaiting-acceptance` and present
     one acceptance brief of about 20 lines or fewer, built only from recorded
     results, in this fixed shape:

     ```text
     Outcome: <one line>
     Demo: <command or observable check>
     | AC | Evidence | Result |
     | --- | --- | --- |
     | <criterion> | <test, check, or evidence reference> | pass / fail / not run |
     Developer: <verdict>
     Reviewer: <verdict>
     Security: <verdict, or not_applicable: reason>
     QA: <verdict, or not_applicable: reason>
     Findings (Medium and above): <severity - finding - disposition, or none>
     Deviations and remaining risks: <none or list>
     Changed paths: <paths>
     Merge readiness: <from the read-only overlap check, or not applicable>
     Capability source: <from `V inspect`>
     Decide: accept | reject | correct: <text>
     ```

     Say plainly when the capability source was `explicit`, because that means a
     human asserted isolation rather than a host profile verifying it.
   - `replan`, `resolve-block`, `escalate-to-human`, `blocked-capability`: stop and
     report the reason and options. For `blocked-capability`, list every missing
     capability the action names.
   - `await-human-decision` may carry a `warning` that the working tree changed after
     assurance. Tell the human in plain words that earlier review no longer covers the
     current code, so accepting is refused until changes are requested and review
     reruns.
   - `done`: report the outcome.
3. After every command, run `V next` again. Never assume the result of a command.

## Rules

- Dispatch one worker at a time, except for the stages a `run-stages` action lists,
  which run concurrently. You never edit product code or tests.
- Record only what workers returned. Never invent a verdict, evidence, or a check.
- Use the revision you last read. On exit code 3, re-read with `V inspect` and retry
  once; do not force.
- Interrupted or resumed runs start from `V next`, which reads the stored record and
  the working tree; resuming never approves a changed plan.
- Acceptance needs a named human and never commits, merges, deploys, or picks the
  next package. Human corrections go through `transition --to changes-requested
  --decided-by <human>` with a reason, then `--human-guided` for the repair.
- Human feedback that changes scope, contract, or risk is a replan, not a repair.

## Status

`V inspect` reports the status, required and unsatisfied stages, and the number of
rejected candidates. Use it for "where are we" questions; it never changes state.
To reject a delivery on a human's instruction, run `V transition --to rejected
--decided-by <human> --reason <why> --expected-revision <n>`.

## Quality Bar

- Every state change in the run went through the validator.
- Each dispatched stage matches the `next` output at that moment.
- The acceptance brief cites recorded results, not recollection.
