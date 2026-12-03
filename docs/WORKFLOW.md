# Workflow Guide

How an SDP delivery runs, what each gate produces, and who decides what. `/deliver` runs
the schema 4 validator-driven workflow: the `sdp.coordinator` agent follows the validator's
next action. Its contract is in [PROTOCOL.md](PROTOCOL.md).

## The six gates

```text
Gate 1: Discovery     -> PRD.md
Gate 2: Refinement    -> BACKLOG.md + EPIC-*.md
Gate 3: Architecture  -> DESIGN.md
Gate 4: Planning      -> PLAN.md
Gate 5: Implementation
Gate 6: Assurance -> human acceptance
```

Gate artifacts start as draft and carry:

```yaml
status: draft | approved | rejected
approved_by: pending | <identity>
approved_at: pending | <ISO timestamp>
```

Manual downstream gates require approval metadata. Bare `/deliver` is the convenience action
that records approval of the current plan, bound to its fingerprint, before execution.
Approval always names a human; an agent never approves its own work.

### Right-sized earlier gates

Use the full chain for new capabilities and material behavior. For a small fix with an
established product contract and design, the user may explicitly approve a lightweight path
that references existing artifacts.

The lightweight path still requires a clear outcome and non-goals, a plan and change
boundary, executable verification, proportionate independent review, and human acceptance.

### Fast lane and design on demand

A change that is size S, risk Low, and uncertainty Resolved can use the fast lane: ask
`/plan-task` for a fast-lane plan and the planner writes a
`PLAN-LITE.md`-shaped plan (about 15 lines) with
`lane: fast` and a `basis:` naming the existing contract and design it relies on. No
upstream artifact is required. `check-plan` reports High for anything larger, for a
security-trigger path in the boundary without Moderate or higher risk, and for a missing
or placeholder basis. Approval enforces the same eligibility: `approve` refuses a
`lane: fast` plan that `check-plan` would reject on shape, basis, security-trigger or
protected paths. Independent review, the triggered security stage, and human
acceptance still apply, and the fast lane skips no stage.

`DESIGN.md` is needed only when a package introduces or changes a public contract,
boundary, or data model. Otherwise a full plan may set `design: not-required` with a
`design_reason`; `check-plan` reports Medium when its boundary names contract, schema, or
migration paths.

### Capability sizing

Every delivery declares size (`S`, `M`, `L`, `XL`), risk (`Low`, `Moderate`, `High`), and
uncertainty (`Resolved`, `Bounded`, `Open`). XL work is split. Open uncertainty about
behavior, data, security, or architecture returns to refinement or design.

### Implementation autonomy

The plan locks outcome, contracts, safety constraints, non-goals, and verification. The
developer owns naming, idiomatic local design, helper reuse or extraction, and adjacent tests
inside the boundary. A simpler in-boundary solution may proceed when outcome, risk, and
verification are unchanged. Public-contract, dependency, security or data-boundary, or
destructive changes require replanning.

### Durable comments

Production comments must not contain story, task, epic, delivery, ticket, or acceptance
criterion identifiers, implementation-step narration, change history, obvious restatements,
or completed planning notes. Keep comments for durable non-obvious invariants, compatibility
constraints, security rationale, protocol quirks, or deliberate trade-offs. Traceability
belongs in specs, meaningful tests, commit or pull request descriptions, and delivery history.

## Delivery profiles

| Profile | Use | Assurance | Evidence |
| --- | --- | --- | --- |
| Lean | Small, low-risk, resolved work | Developer validation and reviewer; specialists only on trigger | Final summary |
| Balanced | Normal product work | Reviewer always; security and QA when they add evidence | Compact run checkpoint and final summary |
| Compliance | Regulated or high-risk work, or when requested | Full policy-required sequence | Configured hashes, manifests, environment, retained evidence |

Balanced is the default. A plan may raise but not silently lower a mandatory project profile.
Developer validation and independent technical review are mandatory in every profile. Only
optional security or QA stages may be `not_applicable`, with a policy reason that cannot
override mandatory project controls. Compliance does not claim to be a tamper-proof audit
system.

## Security and QA routing

Each epic selects `risk-based` (default), `per-story`, `epic-level`, or `waived` with a
reason. Risk-based security runs when a change affects authentication or authorization,
secrets, untrusted input, sensitive data, cryptography, network trust, dependency or
infrastructure security, or regulated controls. Secure coding applies in every profile.

QA runs when independently exercising behavior adds confidence: user journeys, integrations,
accessibility, compatibility, migrations, performance, or critical workflows. If QA could
only repeat the review and focused tests, Lean and Balanced may record it as not applicable.

The reviewer answers "is the code technically correct and maintainable?" QA answers "does
independently observable behavior satisfy acceptance?"

## Supervised and manual delivery

Supervised:

```text
/deliver
/deliver --profile compliance
/deliver resume
/deliver inspect
/deliver reject
```

IDs are requested only when several active or resumable runs are ambiguous. The coordinator
dispatches the independent workers and never writes product code. One autonomous repair is
allowed after the first rejected candidate; a second autonomous rejection escalates. A
human-guided correction does not consume that ceiling merely because feedback was given.

Each action is a validator command (the table is in the `sdp-workflows` skill, and the
mapping is in [PROTOCOL.md](PROTOCOL.md#command-mapping)): bare `/deliver` follows `next`
and approves the exact plan you reviewed; `--profile compliance` is `approve --profile` before
approval and `raise-profile` afterwards; `resume` continues from `next`; `inspect` is read
only; `reject` is `transition --to rejected` by a named human.

Manual: `/implement`, `/run-review`, `/audit-security`, `/qa-validate`. Manual mode suits
expert control, troubleshooting, or runtimes without specialist dispatch.

Several plans and gate artifacts are approved in one decision when every plan is written:
`approve --set <p1>,<p2>,... --by <human>` binds each plan's own fingerprint; a plan that
fails `check-plan` with a Critical or High finding refuses the whole set and names the
failing plan, so a set approval never partially succeeds. `approve-artifact --bundle
PRD,BACKLOG,EPIC-* --slug <slug> --by <human>` approves each gate artifact with its own
fingerprint and refuses a placeholder, changed, or missing artifact by name.
`next --queue <p1>,<p2>,...` walks several packages in that order, respects
`sequenced_after`, stops at the first human-owned action, and names the package;
`acceptance-brief --queue` lists every package awaiting acceptance so one consolidated
brief can cover them, and each accept or reject decision is still recorded per package.

The stages are expressed by capability instead of fixed agent names; `/run-workflow` is an
alias of `/deliver`. On a host that verifies the `parallel-workers` capability, the
coordinator runs the reviewer and any triggered security and QA stages concurrently on the
same candidate; a failure produces one repair carrying every finding. Otherwise it
dispatches one worker at a time.

The previous `sdp.orchestrator` agent and its schema 3 run records are retired. Schema 3
records from earlier releases stay readable history (`sdp.py inspect` reads them) and are
never rewritten when accepted or rejected; an open schema 3 package is converted with
`sdp-migrate` (see [UPGRADING.md](UPGRADING.md)).

Both modes stop at an acceptance brief. Acceptance never commits, merges, deploys, or selects
the next package.

## Evidence and acceptance

The acceptance brief has one fixed shape of about 20 lines or fewer: the outcome and its demo
command; an acceptance-criteria table (AC, evidence, result); one line per stage verdict
(developer, reviewer, security, QA); findings of Medium severity or above; deviations and
remaining risks; changed paths; and merge readiness. It ends with the options
`accept | reject | correct: <text>`. A passing
assurance sequence never accepts anything: only a named human accepts, rejects, or describes
a correction. A correction inside the approved outcome and boundary is repaired and rechecked;
a changed requirement returns to planning.

Before a plan is approved, the planner runs the read-only `sdp.py check-plan` on it and fixes
every Critical or High finding (missing sections, an acceptance criterion without a
verification row, a verification row without a check, XL size or Open uncertainty, a
protected path in the boundary, Low risk on a security-trigger path). Medium findings, such as
a `TECH.md` doc-sync rule, are reported with the plan. See
[PROTOCOL.md](PROTOCOL.md#plan-check-before-approval).

## Parallel delivery with Git worktrees

Independent packages can be delivered at the same time on separate branches, typically in
separate worktrees. Single-package work is unchanged. SDP stays merge-friendly by
construction:

- every package writes only its own `spec/<slug>/deliveries/<delivery-id>/` folder;
- shared specs (`PRD.md`, `BACKLOG.md`, `EPIC-*.md`, `DESIGN.md`, `TECH.md`) are read-only
  during delivery, and feature and story status are derived from accepted packages;
- a story belongs to at most one open package;
- when other packages are open, `/plan-task` marks the plan `independent`,
  `additive-overlap` (shared hotspots with a named merge-friendly technique), or `sequenced`;
- the developer edits shared hotspots additively: new files where possible, self-contained
  blocks, unique migration IDs, no lockfile churn or mass reformatting;
- the acceptance brief reports merge readiness; it is informational and never blocks.

```text
# primary worktree
/plan-task US-3          -> spec/<slug>/deliveries/<slug>-DP-1/PLAN.md
/plan-task US-5 US-6     -> spec/<slug>/deliveries/<slug>-DP-2/PLAN.md (independent)
git add spec && git commit -m "Plan DP-1 and DP-2"
git worktree add ../app-<slug>-DP-1 -b sdp/<slug>-DP-1
git worktree add ../app-<slug>-DP-2 -b sdp/<slug>-DP-2

# each worktree, in its own VS Code window or agent session
/deliver                 -> the sdp/<delivery-id> branch selects the package
```

Merge accepted packages in any order; the later package updates from the integration branch
and reruns the affected verification. Agents propose Git commands but create worktrees,
commit, or merge only on explicit request. The active package resolves from an explicit ID,
the `sdp/<delivery-id>` branch, `spec/ACTIVE.md`, or the only open package. Teams using
parallel delivery should add `spec/ACTIVE.md` to `.gitignore`; it is only a local pointer.

## Artifacts and state

```text
spec/
  ACTIVE.md                  # local pointer
  <feature-slug>/
    PRD.md
    BACKLOG.md
    EPIC-*.md
    DESIGN.md
    deliveries/
      <delivery-id>/
        PLAN.md
        DELIVERY-RUN.json
        HISTORY.md
```

`ACTIVE.md` is a marker with front-matter pointer fields only (`slug`, `title`,
`current_gate`, `current_delivery`) and no body. Progress notes, summaries, and findings go to
the package `HISTORY.md` or `DELIVERY-RUN.json`; product and design notes go to their gate
artifacts. `delivery_status` lives in the package `DELIVERY-RUN.json`; a package with a plan
and no run record is `planned`. Feature and story status are derived from accepted packages.

```text
planned -> delivering -> awaiting-acceptance -> accepted
               |                 |
               -> blocked        -> changes-requested -> delivering
                                 -> rejected
```

`DELIVERY-RUN.json` is a compact resume checkpoint: status, branch, profile, current stage,
completed stages, changed paths, compact verdicts, material findings, audit obligations, and
the acceptance decision. `HISTORY.md` holds one concise final entry per delivery plus
unresolved blocking or escalation entries; detailed logs stay in test or CI output and are
referenced. Keep a delivery entry at most about 15 lines long and each checks item a short
command or identifier of at most about 160 characters; `inspect` and `validate` warn,
without blocking, when these are exceeded (Compliance is exempt).

`sdp.py stats` is a read-only summary of run records under `spec/`: human stops,
plan-to-acceptance time, repair rate, auto-accept and post-hoc rejection rates, and
findings by stage, per package and in aggregate. A metric is `null` when the records
cannot supply it.
