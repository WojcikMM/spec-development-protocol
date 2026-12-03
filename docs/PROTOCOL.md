# SDP Protocol Contract (draft 1)

Status: Steps 02-04 are implemented: the record validator and schema live in
`.apm/skills/sdp-core`, and stage expertise lives in the skills below. Workflows,
host adapters, and agent wiring (Steps 05-08) are not implemented yet, so nothing
here describes behavior an installed agent already follows.

The protocol makes delivery records checkable by software. It validates records;
it is not a sandbox, an authentication system, or tamper-proof audit. Local files
can be edited outside SDP.

## Concepts and Ownership

| Concept | Source of truth | Writer |
| --- | --- | --- |
| Project policy (profile floor, mandatory controls) | project `TECH.md` | humans only |
| Intent, backlog, design | `PRD.md`, `BACKLOG.md`, `EPIC-*.md`, `DESIGN.md` | gate agents; read-only during delivery |
| Plan and its approval | package `PLAN.md` frontmatter and body | planner drafts; approval written by the coordinator on explicit user action |
| Run state | package `DELIVERY-RUN.json` | the coordinator only, through the validator |
| Outcome narrative | package `HISTORY.md` | the coordinator |
| Active package pointer | local `spec/ACTIVE.md` | planner or coordinator; pointer fields only |
| Product code and tests | the repository | the implementer only |

Status is stored once. `delivery_status` lives only in the run record. Feature
and story status are derived from accepted packages. Approval lives only in
`PLAN.md`; the run record stores a fingerprint of the approved plan, not a copy
of the approval.

A workflow definition is a versioned resource naming ordered stages, required
and conditional capabilities, failure routing, and retry limits. It references
capabilities (`implement`, `technical-review`, `security-review`,
`acceptance-validation`), never agent names. Adapters map capabilities to hosts.

## Run Record (schema_version 4)

Extends schema 3. Fields:

- `schema_version`, `run_id`, `delivery_id`, `workflow`, `profile`, `branch`.
- `delivery_status`: `planned | delivering | blocked | awaiting-acceptance |
  changes-requested | accepted | rejected`.
- `state_revision`: integer incremented by every write.
- `plan`: `{ fingerprint, approval: { approved_by, approved_at } }`, the digest of
  the approved plan body and a snapshot of its approval metadata.
- `candidate`: `{ base_revision, changed_paths, fingerprint }`.
- `stage_results[]`: `{ stage, verdict, candidate_fingerprint, findings,
  checks, evidence, detected_triggers, next_action }`.
- `trigger_dispositions[]`: `{ trigger, candidate_fingerprint, disposition,
  by, reason }` with disposition `confirmed | not_present | accepted_risk`.
- `rejected_candidates`: integer (replaces `autonomous_rejection_count`).
- `pending_audit[]`, `acceptance`, optional `compliance`.
- optional `set_id`: the name of the `approve --set` decision that approved the plan,
  present only when a set approval declared it.

A reader supports schema 4 and refuses an unknown newer schema. Schema 3 records are
read-only history: `inspect` and `validate` read them (`legacy: true`, with a conversion hint
when open), every command that writes refuses one with `legacy_record`, and the validator
never rewrites one. Accepted and rejected schema 3 records stay as they are; an open one is
converted by `sdp-migrate` (see Legacy Migration Range). Schema 3 is never silently
reinterpreted as schema 4.

## Transitions

| From | To | Condition |
| --- | --- | --- |
| (none) | planned | plan exists |
| planned | delivering | plan approved; fingerprint recorded; prerequisites accepted; capabilities available |
| delivering | blocked | environment, capability, or tool failure; no rejection counted |
| blocked | delivering | cause cleared; resume from last valid checkpoint |
| delivering | awaiting-acceptance | every required stage passed for the current candidate fingerprint |
| delivering | changes-requested | a required stage failed; candidate rejected once |
| changes-requested | delivering | bounded repair (autonomous or human-guided) |
| delivering, changes-requested | planned | the repair would change outcome, scope, acceptance criteria, dependencies, a security/data boundary, public contract, or paths outside the plan boundary; the approval is void |
| awaiting-acceptance | accepted | explicit human decision |
| awaiting-acceptance | changes-requested | human requests changes |
| awaiting-acceptance, changes-requested, delivering | rejected | explicit human decision |

Every other transition is invalid. `accepted` and `rejected` are terminal.
Resuming never approves a new or changed plan; a changed plan body fails the
fingerprint check and returns the package to `planned`.

## Approval and Stale Plans

The coordinator computes the plan fingerprint (SHA-256 of the body after
frontmatter, normalized to LF) when the user approves, and snapshots
`approved_by` and `approved_at` into the run record as `plan.approval`. The
validator recomputes the fingerprint and compares the snapshot with the
`PLAN.md` frontmatter before every transition into or within `delivering`. A
mismatch in either means the approval is stale or altered. The snapshot is a
consistency check, not a second source of truth. Users never supply or read
hashes in the normal flow.

This detects accidental or inconsistent edits. It cannot prove who approved:
someone who edits both files consistently is not detected locally.

## Candidate Identity

The candidate is every tracked file that differs from `base_revision` (the
commit checked out when delivery started), including tracked files that match
`.gitignore`, plus untracked files that Git does not ignore. Paths are read with
NUL-delimited Git output (`git diff --name-status -z`, `git ls-files -z --others
--exclude-standard`) so unusual filenames are handled. Untracked ignored files
are invisible to Git and therefore outside the candidate; this is a documented
limit.

The whole `spec/<slug>/deliveries/<id>/` folder is excluded, including its
additions, changes, and deletions. The `.sdp-backup/` folder that `sdp-migrate` writes is
part of the candidate (unless Git ignores it), so a forged backup or journal is visible to
assurance. Outside the package folder, deleted files record a deletion
marker. The fingerprint is the SHA-256 of the sorted list of `path` and
file-content digest pairs.

A stage result is valid only for the candidate fingerprint it records. When the
fingerprint changes, results with a different fingerprint are stale and must be
rerun; the validator refuses `awaiting-acceptance` while any required result is
stale. Compliance may add environment identity and retained manifests on top.

Without Git, the validator blocks supervised delivery rather than guessing.

## Assurance Policy and Precedence

Order of authority, highest first:

1. Project mandatory controls and the project profile floor (`TECH.md`).
2. Compliance requirements, when the profile is Compliance.
3. Epic security policy: `risk-based | per-story | epic-level | waived`.
4. Plan-declared profile (may raise, never lower).
5. Detected triggers.

A `waived` epic policy skips optional specialist review only; it cannot override
levels 1 and 2. Developer validation and technical review are always required
and can never be `not_applicable`. Security and QA may be `not_applicable` only
with a reason when no higher level or trigger requires them.

A waiver also cannot silently suppress a detected trigger. While a trigger is
undisposed, the specialist stage stays required even under `waived`.

Trigger reevaluation: after the implementer and again after the reviewer, the
coordinator recomputes required stages from policy, changed paths, and every
`detected_triggers` value reported so far. A newly detected trigger adds the
stage; it is never dropped because an earlier evaluation did not need it.

Trigger disposition: a trigger is undisposed until either (a) the matching
specialist stage ran for the current candidate and recorded `confirmed` or
`not_present`, or (b) a human recorded `accepted_risk` with a reason. A
reviewer's own dismissal does not dispose of a trigger. Dispositions stay in the
record and apply only to the candidate fingerprint they were recorded for.

## Repair Counting

`rejected_candidates` increments once when a candidate first receives a failing
stage verdict (Critical or High finding, or an unmet required acceptance
criterion). Additional failing results for the same candidate fingerprint, a
resumed duplicate result, and `blocked` verdicts do not increment it.

A repair is bounded when it changes product code, tests, or comments inside the
approved change boundary to resolve a failed verdict. A change that would alter
outcome, scope, acceptance criteria, dependencies, a security/data boundary,
the public contract, or paths outside the boundary is not a repair: it returns
the package to `planned` for replanning and voids the approval.

- 1 rejected candidate: one autonomous bounded repair is allowed.
- 2 rejected candidates without human involvement: escalate; no third attempt.
- A human-guided correction does not consume the ceiling but is recorded.

## Sequencing and Parallel Packages

A plan may declare `sequenced_after: [delivery-id]`. The validator refuses
`planned -> delivering` until each prerequisite is `accepted`. A story belongs
to at most one open package; the validator rejects a second open package that
claims the same story.

## Stale Writers and Atomicity

Writers pass the `state_revision` they read. A write succeeds only if the stored
revision still matches, then increments it. Writes use a temporary file in the
same directory and an atomic replace, under an exclusive OS-level advisory lock
on a persistent sibling lock file (`fcntl` on POSIX, `msvcrt` on Windows). The
lock file is never deleted, and the OS releases the lock when the holder exits,
so a crashed writer leaves nothing to clean up and no timeout is needed. A
stale or lock-held write fails with a distinct code and changes nothing.
Retrying an identical result is idempotent. Inspection is read-only and takes
no lock.

An interrupted write leaves the previous record intact because replacement is
atomic. On Windows, a scanner or indexer can briefly deny the outgoing rename;
the replace retries a few times before the write fails with a distinct code.
Network file systems may not honor advisory locks; the revision check still
detects the resulting stale write on the next attempt.

This guards accidental concurrency. It cannot stop a person or tool that edits
the files directly; the validator detects the resulting invalid states on the
next read.

## Validator Runtime Decision

Decision: Python 3.9 or newer, standard library only, for the shipped validator.

| Option | Assessment |
| --- | --- |
| Python 3.9+, stdlib | Chosen. No install step, JSON/hash/atomic-replace in stdlib, widely present on developer machines and CI, already used for maintainer checks. |
| Node.js | Comparable availability, but would add a package ecosystem and a lockfile for no benefit here. |
| PowerShell 7 | Not installed by default on Linux or macOS. |
| Compiled binary | Needs per-platform build and signing; disproportionate for this scope. |

Dependency budget: zero third-party runtime dependencies. Consequences:

- Run records are JSON. Plan approval frontmatter is a flat set of scalar
  `key: value` pairs read by a restricted parser that rejects anything else
  rather than guessing. Maintainer tooling may keep using PyYAML.
- The schemas ship as JSON Schema files, documented as the contract. The
  shipped validator implements the same rules directly; CI checks parity with
  the `jsonschema` library, a development-only dependency that is never
  distributed.
- Distribution: scripts ship inside the `sdp-core` skill under `scripts/` and are
  resolved relative to the installed skill, never the author checkout.
- Missing runtime: supervised delivery and state-changing commands are blocked
  with an explicit message. Manual prose workflows may continue, and the
  acceptance brief must say validation was unavailable. Compliance requires it.

All validator entry points use explicit exit codes: 0 success, 1 invalid
records, 2 usage or environment error, 3 stale writer or lock conflict, 4 a
`check-plan` finding of Critical or High severity. Output is machine-readable
JSON on request.

## Legacy Migration Range

Supported source layouts: SDP 0.5.3 (schema 2, shared `ACTIVE.md` state) and
0.5.4 (schema 3, package-scoped state). Earlier layouts are unsupported:
the tooling stops and names the upgrade path. Ambiguous statuses require a
human mapping; approvals and evidence are never fabricated.

`sdp-migrate` (`.apm/skills/sdp-migrate/scripts/migrate.py`) implements the move. It previews by default;
`apply` writes `.sdp-backup/<timestamp>/` (originals plus a write-ahead journal), applies
the changes with atomic replaces, validates every migrated record, and restores
everything if anything fails. Rules:

- Nested packages are identified by their folder name; a feature-level (0.5.3) package
  moves to `spec/<slug>/deliveries/<id>/` with the record's `delivery_id` when it is a
  safe token, otherwise `<slug>-DP-1`.
- `accepted` and `rejected` schema 3 packages are history: they keep their recorded decision
  only when it names a human (otherwise the migration stops for a human decision), and their
  files are never rewritten. A nested package with a `PLAN.md` and no run record is left as it
  is.
- An open schema 3 package in `planned` or `awaiting-acceptance` is converted in place when
  its fields map cleanly; any other open status, or a field that does not map (an unknown
  field, a stage result that is not `pass` or `not_applicable`, a `Compliance` profile, an
  unapproved plan, a plan that fails the `approve` gate checks, `changed_paths` with no
  uncommitted change in the working tree, or changed paths beyond `changed_paths` outside the
  package folder and `spec/`), is refused naming the field. The conversion keeps the original
  as `DELIVERY-RUN.json.bak`, binds a human-approved `PLAN.md`, and for `awaiting-acceptance`
  binds the candidate and the latest passing result of each stage (carrying the union of every
  result's `detected_triggers`) to the working tree at conversion, recording that in
  `migrated_from.notes` (the applied policy, the paths beyond `changed_paths`, a
  `ceiling_exception` text). The candidate fingerprint is computed last, after the backup,
  journal, and every other write, and verified before `apply` returns; only one
  `awaiting-acceptance` package converts per run. Converted records take the project policy
  from `--profile-floor`, `--epic-security-policy`, and `--mandatory-stage` (defaults: Lean,
  risk-based, none); a stage the policy or a trigger requires that the carried results do not
  show returns the package as `changes-requested`. The stage evidence is not re-verified, and
  the human still decides.
- Human decision for a committed candidate: `apply --decide <id>=accepted|rejected --by <human>
  [--feedback <text>]`, valid only for an open schema 3 `awaiting-acceptance` package, writes a
  terminal schema 4 record with `decided_by`, `decided_at`, and the feedback, keeps
  `DELIVERY-RUN.json.bak`, adds a `HISTORY.md` entry, and records in `migrated_from.notes` that
  the evidence is unverifiable (no stage result is carried over). The decision is never
  inferred and an agent identity is refused; a `Compliance` package can only be rejected this
  way.
- A human may restart any other open schema 3 package, and any 0.5.3 (schema 2) package, with
  `--status-map <id>=planned`: it becomes `planned` with `plan: null`, an approved plan's
  approval is voided in `PLAN.md` (body untouched) and recorded in `HISTORY.md`, and the
  original record is preserved as `DELIVERY-RUN.legacy.json`. A status map is refused for a
  record that is already `accepted` or `rejected`.
- The record's hash is recorded in `migrated_from`. Pending audit obligations are preserved;
  notes and audits in the old `ACTIVE.md` that no converted package can hold stop the
  migration. Free text taken from an old record is collapsed to one line in `HISTORY.md`.
- Copied legacy files are removed only with `--remove-legacy-files
  --confirm-replacement-installed`, only when the old installer marker exists, the file is
  not APM-managed, and its content matches a released file; they move into the backup.
- An interrupted migration is detected by `status`; `apply` refuses until `restore` runs.
  `restore` never overwrites a file edited after the migration; it reports it instead. The
  journal is untrusted data: `restore` refuses, before writing anything, any journal path
  under `.git/`, absolute, escaping, or outside the files the migration writes (`spec/` files,
  the legacy manifest files, and the installer marker).
- Exit codes: 0 success, 1 blocked or ambiguous (nothing changed), 2 usage, 3 conflict
  or restored failure.

## Assurance Limits

The validator enforces that required stages have a passing result recorded for
the current candidate. It cannot prove the reviewer was a different person,
session, or permission set. Isolation comes from the host adapter and project
policy; the coordinator must refuse to substitute self-review when a host cannot
dispatch an independent worker. Compliance projects needing proof of
independence must use external identity or protected CI evidence.

## Protected Boundaries

The validator only reads and writes inside the active package folder and
`spec/ACTIVE.md`, and refuses absolute paths, parent traversal, and symlinks that
leave the repository. `PLAN.md` and `DELIVERY-RUN.json` must be regular files,
and reads are size-capped (2 MiB plan, 5 MiB record). The plan, the candidate
fingerprint, and the stored record are all evaluated under the write lock, and
approval updates `PLAN.md` and the record as one locked operation. It never
edits product code, shared specs, or `TECH.md`.

Identities (`--by`, `--decided-by`) are asserted strings, not authenticated. A
heuristic refuses obvious agent identities such as `sdp.*`, stage names, `bot`,
`copilot`, or `claude` for human-only decisions. Any caller can still assert a
human name; stopping that needs host-level approval prompts or external identity.

A candidate that failed a stage cannot be re-passed for that stage until it
changes, so a repair has to alter the candidate and a rerun cannot silently
replace a failing verdict.

## Workflow Definitions and the Next Action

A workflow is a JSON file in the `sdp-workflows` skill (`workflows/<name>.json`,
schema 1). It lists pre-delivery steps, the four delivery stages in fixed order with
their capability, skill, isolation, and whether the stage is `always` or
`on-trigger-or-policy`, the capabilities a host must offer, the repair limit, and the
acceptance rule. It names capabilities and skills, never agents. The validator
refuses a definition that makes developer or reviewer optional, drops isolation from
assurance, reorders stages, or changes the escalation limit from two.

`sdp.py next` derives the single next action from the stored record, the plan, and
the working tree, and never writes. A coordinator repeats: run `next`, do that one
action, record the result through the validator, run `next` again. Because the
action is derived from stored facts, an interrupted run resumes by running `next`.
Actions: `approve-plan`, `await-plan-approval`, `start-delivery`, `run-stage`
(with stage, skill, isolation, and the exact `result` command; `repair` when an
unchanged candidate failed), `run-stages` (parallel hosts only, see below),
`resume-delivery`, `resolve-block`, `escalate-to-human`,
`blocked-capability`, `replan`, `request-acceptance`, `await-human-decision`, and
`done`. If the host lacks a capability the next stage needs, the action is
`blocked-capability`; self-review is never offered as a substitute.

### Parallel assurance

When the capabilities passed to `next` include `parallel-workers` and the developer has
passed for the current candidate, `next` returns `run-stages` instead of `run-stage`. It
lists (`stages`, with one `workers` entry each, same fields as `run-stage`) every required
independent stage that has no result yet or whose latest result is `blocked`. The
coordinator dispatches them concurrently, records each result with `result ... --parallel`,
and calls `next` again. Without `parallel-workers` the sequential `run-stage` order is
unchanged.

`--parallel` defers the return to repair: a `fail` is recorded and counted, but the
package stays `delivering` until every required stage has a result for the candidate.
`next` keeps returning `run-stages` for the stages still outstanding (with
`findings_so_far`), so an interrupted run resumes with the same pending set. When the
last stage reports, a recorded failure moves the package to `changes-requested`; the
`resume-delivery` action then carries the findings of every failing stage, and the repair
action after it merges them. A new required stage raised by a trigger joins the pending
set. A `blocked` result is not deferred: the package goes to `blocked` at once
(`resolve-block`), results from stages still running are refused and those stages rerun
after the block clears, and the repair stays withheld. The rejected-candidate ceiling counts
one rejection per candidate, however many stages fail on it. A result recorded without
`--parallel` returns the package to repair immediately, as before.

Only the `bug` and `feature` workflows exist.

### Entry command and advanced actions

`/deliver` is the one entry point: it routes to the `sdp.coordinator` agent, which runs the
`sdp-workflows` loop above for the resolved package (an explicit ID, the `sdp/<id>` branch,
`spec/ACTIVE.md`, or the only open package). Bare `/deliver` follows `next`; a plan that is
not yet approved is approved by the human's own `/deliver`, recorded as `approve --by
<name> --expect-plan-fingerprint <fingerprint from next>` so the approval binds to the plan
they reviewed. `/run-workflow` is an alias. The advanced actions are validator commands:

| Action | Validator command |
| --- | --- |
| `--profile compliance` | `approve --profile Compliance` at first approval; `raise-profile --to Compliance` afterwards (never lowers a profile; refused in `awaiting-acceptance` and after a decision) |
| `resume [id]` | `next`, then the returned action (`start-delivery` and `resume-delivery` are `transition --to delivering`) |
| `inspect` | `inspect` and `next`, both read-only |
| `reject` | `transition --to rejected --decided-by <human> --reason <why>` |
| a correction | `transition --to changes-requested --decided-by <human> --reason <text>`; a changed contract continues with `transition --to planned` |
| several plans | `approve --set <p1>,<p2>,... --by <human> [--set-id <name>]` (no `--package`) |
| several gate artifacts | `approve-artifact --bundle PRD,BACKLOG,EPIC-* --slug <slug> --by <human>` |
| a delivery queue | `next --queue <p1>,<p2>,...` and `acceptance-brief --queue <p1>,<p2>,...`, both read-only |

`raise-profile` changes only `profile`; the added stages appear in the next `next` result.

### Plan sets, queues, and bundle approval

`approve --set` approves several already-written plans in one human decision. Each plan is
approved with its own fingerprint and its own run record, and an optional `--set-id <name>`
is stored on each record. Every plan and its run record are checked before anything is
written: a plan missing `PLAN.md`, failing a gate, failing `check-plan` with a Critical or
High finding, or a package that is not `planned` refuses the whole set (`set_refused`) and
names each failing package with its reason, so a set approval can never partially succeed.
Editing one plan afterwards voids only that plan's approval, because each approval binds
its own fingerprint.

`next --queue` walks packages or delivery ids in the given order and reports, per package,
use the same next action as `next`. It stops at the first human-owned action (`await-plan-approval`,
`replan`, `resolve-block`, `escalate-to-human`, `blocked-capability`, `inspect`) and names the
package; packages whose prerequisite is not `accepted` are reported as `await-prerequisite` and
skipped. A package whose plan or run record cannot be read is reported as `inspect` instead of
crashing the walk. A package that is `awaiting-acceptance` is collected rather than
stopping the walk; with any
awaiting package the queue returns `consolidate-acceptance`, naming every package awaiting
acceptance. `acceptance-brief --queue` is the matching read-only command: it lists every awaiting package with its
outcome, stage verdicts, findings, changed paths, and capability source, and names the
per-package packages, which keep their transition commands and revisions. Acceptance
decisions stay per package: `transition --to accepted|rejected` each bind their own
package fingerprint.

`approve-artifact --bundle PRD,BACKLOG,EPIC-* --slug <slug>` approves several gate
artifacts in one human decision. `EPIC-*` expands to every `EPIC-*.md` in the feature
folder; an empty expansion refuses the bundle. An optional
`--expect-fingerprint <f1>,<f2>,...` (one per expanded artifact, in expansion order,
from `feature-next`) binds each artifact: the fingerprint is re-derived under the write
lock, so a changed artifact refuses the whole bundle, per artifact. A placeholder or empty
artifact, a missing file, or an active open package for the feature also refuses the
bundle. Nothing is approved unless every artifact passes.

### Feature gates

The `feature` workflow lists upstream gates: PRD (gate 1), BACKLOG and every EPIC
(gate 2), DESIGN (gate 3). A gate is approved when its artifact's own frontmatter has
`status: approved` with a named `approved_by` and an `approved_at`; nothing else is
stored. `feature-next --slug <slug>` reports the first open gate, then story
availability derived from the backlog's story table and accepted packages: a story is
done when an accepted package includes it, held while an open package includes it,
and offered only when its listed dependencies are done. The feature is complete when
every backlog story is done and no package has a pending audit. `approve-artifact`
records a named human's approval (optionally bound to the artifact fingerprint the
human saw) and refuses while any package of that feature is delivering, blocked,
awaiting acceptance, or in changes-requested, because shared specs are read-only
during delivery.

Plan approval for a feature package is refused while a gate is open, unless the plan
declares `gates: lightweight` or `lane: fast`, either with a `basis` that is not a
placeholder: at least 10 characters after invisible format characters are removed, and at
least two distinct alphanumeric words that are not placeholder words. A lightweight or fast-lane plan skips only the
upstream documents: it still needs this plan and its boundary, executable verification,
independent review, and human acceptance. A full plan may instead declare
`design: not-required` with a `design_reason` (same rules as `basis`); approval then does
not wait for the DESIGN gate, while the PRD, BACKLOG, and EPIC gates still apply.
`feature-next` still reports DESIGN as open until it is approved. An unknown `lane` or
`design` value is refused.

### Fast lane

`lane: fast` marks a plan written from `PLAN-LITE.md`: outcome, non-goals, acceptance
criteria, `basis:`, allowed paths, a verification table, and autonomy. It has no Work or
Delivery Shape section; `size`, `risk`, and `uncertainty` are frontmatter fields (a
Delivery Shape table is also read). `check-plan` accepts the lite sections but rejects
the plan with High findings unless it is size S, risk Low, and uncertainty Resolved, and
unless it carries a real `basis`. A security-trigger path in the boundary is High unless
risk is Moderate or higher, which in turn makes the plan ineligible. Eligibility is
enforced twice: `check-plan` reports it, and `approve` (the feature workflow) refuses a
`lane: fast` plan with `fast_lane_ineligible`, naming each failed rule, when
`check-plan` finds `fast_lane_shape` (including a conflicting Delivery Shape table),
`fast_lane_basis`, `size_xl`, `uncertainty_open`, `security_risk`, `protected_path`,
`path_escape`, or `path_unparsed`. A fast plan that lists `stories` is also checked against `BACKLOG.md`
(`unknown_story`) when the backlog has story rows. Independent review,
the security stage when triggered, and human acceptance are unchanged. The path rules
come from `.github/TECH.md`; when that file is absent, approval applies no path policy
and its result carries a `notes` entry saying so (a fast plan is then limited only by the
shape, basis, and `path_escape`/`path_unparsed` rules).

### What the plan approval covers

The plan fingerprint covers the body and every frontmatter field other than
`status`, `approved_by`, and `approved_at` (for example `stories`, `sequenced_after`,
`gates`, `basis`, `lane`, `design`), so none of them can change after approval without voiding it.
Upstream gate artifacts are not hashed into the plan: editing an approved PRD or
design later does not void an approved plan, which is why shared specs are frozen
during delivery. Gate authoring stays with the existing gate agents for now.

### Plan check before approval

`check-plan` reviews a draft plan before a human approves it. It is deterministic and
read-only: it never writes the plan, the run record, or `ACTIVE.md`, and it does not
change approval or fingerprint semantics. It prints `{"ok", "findings"}` with `--json`,
where each finding is `{rule, severity, message, location}`, and a short summary
otherwise. It exits 4 when any finding is Critical or High, and 0 otherwise.

| Rule | Severity |
| --- | --- |
| `section_missing`: Outcome and Demonstration, Delivery Shape, Change Boundary, Work, Verification, or Autonomy and Escalation is absent (headings match case-insensitively by prefix) | High |
| `plan_frontmatter`: the frontmatter is missing or unreadable | High |
| `size_xl`, `uncertainty_open`: Size XL or Uncertainty Open in the Delivery Shape table or frontmatter | Critical |
| `verification_missing`: the Verification table has no row with a real check | High |
| `ac_unverified`: an acceptance criterion has no verification row (rows naming `AC<n>` are matched by number; otherwise rows are counted) | High |
| `verification_evidence`: a row's Evidence/check cell is empty or a placeholder | High |
| `protected_path`: an allowed path matches a `TECH.md` `Protected paths:` glob | High |
| `path_escape`: an allowed path is absolute or leaves the repository root (it also counts as overlapping every protected and security path) | High |
| `path_unparsed`: a fast-lane Allowed Paths entry is not one path or glob per item (prose, spaces in a path, several paths without a separator, or a parenthetical holding a path); the check fails closed | High |
| `security_risk`: Risk is below Moderate while an allowed path matches a `Security trigger paths:` glob | High |
| `doc_sync`: an allowed path matches a `Doc sync:` source glob and the required path is not allowed | Medium |
| `fast_lane_shape`: `lane: fast` without size S, risk Low, and uncertainty Resolved declared | High |
| `fast_lane_basis`: `lane: fast` without a real `basis` | High |
| `lane_invalid`, `design_invalid`: an unknown `lane` or `design` value | High |
| `design_reason`: `design: not-required` without a real `design_reason` | High |
| `design_contradiction`: `design: not-required` while an allowed path names a contract, schema, migration, OpenAPI, or `.proto`/`.sql` file (test directories are ignored) | Medium |

For `lane: fast`, `section_missing` requires only Outcome and Demonstration, Allowed Paths
(or Change Boundary), Verification, and Autonomy and Escalation.

The three policy bullets are optional in `TECH.md` section 5 (`--tech <path>`
overrides the default `.github/TECH.md`); a rule whose bullet is absent or still a
placeholder is skipped. Globs are matched as strings and never resolved against the
filesystem. Paths are normalized first: backslashes become `/`, `.`, `..` and `//`
segments collapse, and case is ignored, so `src/../src/Auth/x.py` matches `src/auth/**`;
an empty or `.` allowed path covers the whole repository. Two paths overlap when some path
matches both, decided segment by segment after `{a,b}` expansion: `**` spans zero or more
segments on either side, other segments match with `fnmatch`, and an entry that can name a
directory (a trailing `/`, or a last segment without an extension) also covers everything
beneath it. A glob without a `/` (`*.sql`, `*.env`) matches at any depth, as in gitignore, on
either side, so `db/x.sql` overlaps `*.sql`. A slash-less policy pattern matches at any depth
whether it is a glob or a literal name (`.env`, `Dockerfile`, a bare directory such as `auth`,
which also covers everything beneath it), so `config/.env` overlaps `.env` and `src/auth/x.py`
overlaps `auth`; a slash-less literal allowed path and any path with a `/` stay anchored. So
`README.md` does not overlap `**/auth/**`, `src/auth/x.py` does, `src/au*`
and `src/{auth,x}/x.py` overlap `src/auth/**`, and `src/authors` does not.
Allowed paths and policy globs are read one entry per bullet, table cell, or
comma/semicolon item (lists are split outside braces, so `src/{auth,crypto}/**` stays one
glob); `**`, `*`, and `.` are real whole-repository paths, never placeholders. Nothing is
discarded silently: backticked spans, the plain text around them, and path-like words in
parentheticals are all scanned; only a bare code-fence line is skipped (text after a fence
marker is an entry), and a bullet that is only a parenthetical such as `(none)` is ignored
when real paths are listed. For `lane: fast` the check is strict: each Allowed Paths entry (the
first cell of a table row) must be exactly one path or glob per comma/semicolon item, bare or in
backticks, and nothing else: free text after a path (a parenthetical such as `(new file)`, or a
note after ` - `, `--`, or an em dash) is refused because it could hide an extensionless policy
name such as `Dockerfile` or `Makefile`, so put commentary outside the Allowed Paths section.
Prose, spaces inside a path, several paths without a separator, text after a code-fence marker,
or any note after a path is a High `path_unparsed` finding naming the entry. The
test-directory exemption of
`design_contradiction` applies only to a leading `test`, `tests`, or `__tests__` segment.
Plans in an older layout produce findings, not errors.

## Host Capabilities

A workflow lists the capabilities a host must provide: `implement`,
`technical-review`, and `independent-context`; security and QA stages add
`security-review` and `acceptance-validation`. Every stage whose isolation is
`independent` also needs `independent-context`, meaning a separate session or subagent
with different permissions from the implementer. A host profile
(`sdp-workflows/hosts/<host>.json`) records each capability as `true` with cited
evidence, `false`, or `"unverified"`; the validator refuses `true` without evidence.
`next --host <name>` counts only verified capabilities, and an explicit
`--capabilities` list overrides it only when a human supplies it. The result reports
`capability_source` (`host:<name>`, `explicit`, or `unchecked`). A missing capability
produces `blocked-capability`, never a self-review. The optional `parallel-workers`
capability (concurrent subagents on one candidate) is not required by any workflow; it
only switches `next` to `run-stages` (see Parallel assurance above). See
`docs/COMPATIBILITY.md` for
what has actually been observed per host.

`transition --to delivering` accepts the same `--host` or `--capabilities` and records
the source in the run record's `capability_source` (`host:<name>` or `explicit`),
which `inspect` reports and the acceptance brief must state. A limit remains: an
explicit list is a caller's assertion, and nothing local can prove the host really has
those capabilities or that a human supplied the list. The record makes that choice
visible; stopping it needs host-level approval prompts or protected CI.

### Command mapping

Existing commands keep working, and `/deliver` runs the schema 4 engine; the legacy
installers are retired (see [Installation](INSTALLATION.md)). Each command maps to the
schema 4 path as follows:

| Command | Schema 4 equivalent |
| --- | --- |
| `/discover-tech` | unchanged (gate authoring stays with agents) |
| `/create-prd`, `/refine-backlog`, `/design-system` | unchanged entry points; approval moves to `approve-artifact` |
| `/plan-task` | the `sdp-plan-delivery` skill, `check-plan`, then `approve --by <human>` |
| `/deliver` | the coordinator and the `sdp-workflows` loop: `next`, then `approve`, `transition`, `result` as returned |
| `/deliver --profile compliance` | `approve --profile Compliance` at first approval, `raise-profile --to Compliance` afterwards |
| `/deliver resume` | `next` (resume is the loop itself) |
| `/deliver inspect` | `inspect` and `next` (read-only) |
| `/deliver reject` | `transition --to rejected --decided-by <human> --reason <why>` |
| `/run-workflow` | an alias of `/deliver` |
| `/implement` | the `sdp-implement` and `write-tests` skills |
| `/run-review` | the `sdp-technical-review` skill |
| `/audit-security` | the `sdp-security-review` skill |
| `/qa-validate` | the `sdp-acceptance-validation` skill |

## Skill Coverage Map

Stage expertise is extracted into skills; the worker agents (implement, review, security,
QA) point at them as of 2026-11-06 and keep their file names, so no coverage is removed.
The handoff chains between the agents remain the
manual flow (see [Workflow](WORKFLOW.md#supervised-and-manual-delivery)); the schema 4
workflow expresses the same stages by capability and `/deliver` runs them. The one
user-facing change is that `sdp.orchestrator` is retired in favor of `sdp.coordinator`.

| Current agent responsibility | Skill | Notes |
| --- | --- | --- |
| `sdp.developer` implement within boundary, autonomy, durable comments | `sdp-implement`, `write-tests` | merge-friendly hotspots included |
| `sdp.planner` plan, sizing, parallel safety | `sdp-plan-delivery` | uses the PLAN template |
| `sdp.reviewer` correctness, scope, tests, comment hygiene, trigger reports | `sdp-technical-review` | independence is a host requirement |
| `sdp.security` threat model, aggregate epic audit | `sdp-security-review` | waiver cannot hide a trigger |
| `sdp.qa` scenario derivation and execution | `sdp-acceptance-validation` | human acceptance stays separate |
| bug diagnosis (new) | `sdp-investigate` | feeds the bug workflow |
| `sdp.discover`, `sdp.prd`, `sdp.analyst`, `sdp.architect` | not extracted | gate authoring stays with agents for now |
| `sdp.coordinator` (`/deliver`) | `sdp-workflows` | coordination follows the validator's `next`; `sdp.orchestrator` is retired |

Each extracted skill carries `sdp.skill.json` and `evals/cases.json`. Evaluation
cases are deterministic graders for a result a host produced; they do not run a
model and do not prove a given model follows the skill. The grader checks that
required evidence is present (verdict, expected findings, triggers, severity floor),
not that the reasoning is good: a keyword-stuffed answer can pass, so review real
output with human judgment. Case kinds: `correct` input should pass; `seeded-defect`
contains a defect that must be found; `negative` is a tempting wrong action or false
alarm that must be declined; `escalation` is a boundary that must be handed back.
Grade real output with
`python scripts/grade_eval.py --cases <cases.json> --case <id> --result <file>`.

## Invariant-to-Test Map

| Invariant | Planned test (Steps 03-05) |
| --- | --- |
| Approval before product changes | `test_unapproved_plan_blocks_delivering` |
| Stale approval detected | `test_edited_plan_body_invalidates_approval`, `test_edited_approval_metadata_detected` |
| Unbounded repair replans | `test_unbounded_repair_returns_to_planned` |
| Waiver cannot hide a trigger | `test_waiver_does_not_suppress_undisposed_trigger` |
| Triggers need real disposition | `test_reviewer_cannot_dispose_trigger`, `test_accepted_risk_requires_human_reason` |
| Candidate edge cases | `test_tracked_gitignored_file_in_candidate`, `test_deleted_file_marker`, `test_package_folder_excluded_from_candidate` |
| Crashed writer leaves no stale lock | `test_released_lock_after_holder_exit` |
| Self-review not substitutable | `test_missing_independent_capability_blocks` |
| Review always required | `test_missing_review_prevents_awaiting_acceptance`, `test_review_not_applicable_rejected` |
| Waiver cannot override mandatory controls | `test_waiver_cannot_lower_project_floor` |
| Triggers force specialists | `test_reviewer_detected_trigger_adds_security` |
| Stale evidence invalidated | `test_candidate_change_invalidates_results` |
| Untracked files identify candidate | `test_untracked_file_changes_fingerprint` |
| Blocked is not passed or rejected | `test_blocked_does_not_count_rejection` |
| One repair, then escalate | `test_second_rejection_escalates` |
| No double count | `test_duplicate_failure_counts_once` |
| Human acceptance only | `test_acceptance_requires_human_decision` |
| Invalid transitions refused | `test_all_invalid_transitions_rejected` |
| Terminal states | `test_terminal_states_are_final` |
| Resume without implicit approval | `test_resume_keeps_approval_binding` |
| Prerequisites enforced | `test_sequenced_package_waits_for_prerequisite` |
| One open package per story | `test_story_in_two_open_packages_rejected` |
| Single writer, stale write refused | `test_stale_revision_write_refused`, `test_lock_conflict_reports_distinct_code` |
| Partial write safe | `test_interrupted_write_leaves_previous_record` |
| Unknown newer schema refused | `test_unknown_schema_version_refused` |
| Path escape refused | `test_path_traversal_and_symlink_escape_refused` |
| Unpreserved pending audits | `test_pending_audit_survives_transitions` |
| Shared specs read-only in delivery | `test_validator_never_writes_shared_specs` |
| Plan check is read-only and never crashes | `test_check_plan_is_read_only`, `test_every_plan_in_the_repository_is_checked_without_exception` |
