# Changelog

All notable changes to the Spec Development Protocol (SDP) are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [Unreleased]

### Added

- Bounded clarification for PRD and backlog authoring. `/create-prd` and
  `/refine-backlog` ask at most 5 questions, one at a time, each multiple choice or
  short answer with a recommended default, ranked by impact times uncertainty over a
  coverage taxonomy; each answer is written into the artifact before the next question,
  and a skip is recorded as increased rework risk.

- Non-blocking brevity warnings in `sdp.py validate` and `inspect`: a `warnings` entry
  names a `HISTORY.md` delivery entry longer than about 15 lines or a stage-result
  `checks` item longer than about 160 characters. Warnings never change `valid` or the
  exit code; the Compliance profile is exempt.

- `sdp.py stats`: read-only delivery statistics over `spec/` (or `--packages
  <p1>,<p2>,...`), per package and in aggregate: human stops, plan-to-acceptance time,
  repair rate, auto-accept rate, post-hoc rejection rate, and findings by stage. Schema
  3 and schema 4 records are both covered, and a metric is `null` when the records
  cannot supply it.

- Plan sets, queued delivery, and bundle approval. `sdp.py approve --set
  <p1>,<p2>,... --by <human>` approves several already-written plans in one human
  decision, each with its own plan fingerprint and run record, and an optional
  `--set-id <name>` stored on each record. Every plan is checked before anything is
  written: a plan missing `PLAN.md`, failing a gate, or failing `check-plan` with a
  Critical or High finding refuses the whole set (`set_refused`) and names each failing
  plan, so a set approval never partially succeeds; editing one plan afterwards voids
  only that plan.

- `sdp.py next --queue <p1>,<p2>,...`: read-only walk over several packages in the
  given order, respecting `sequenced_after` (`await-prerequisite` while a prerequisite
  is not accepted). It stops at the first human-owned action and names the package;
  packages that are `awaiting-acceptance` are collected and reported through
  `consolidate-acceptance` instead of stopping the walk.

- `sdp.py acceptance-brief --queue <p1>,<p2>,...`: read-only consolidated brief listing
  every queued package that is `awaiting-acceptance` with its outcome, stage verdicts,
  findings, changed paths, and capability source, plus the per-package transition
  commands; decisions stay per package.

- `sdp.py approve-artifact --bundle PRD,BACKLOG,EPIC-* --slug <slug> --by <human>`:
  approves several gate artifacts in one human decision, each bound to its own
  fingerprint (`--expect-fingerprint <f1>,<f2>,...` from `feature-next`, one per
  expanded artifact). A placeholder or empty artifact, a changed artifact, a missing
  file, or an active open package refuses the whole bundle (`bundle_refused`) and names
  the artifact, so a bundle approval never partially succeeds.

- Parallel assurance for schema 4 deliveries. On a host whose capabilities include the
  new `parallel-workers` capability, `sdp.py next` returns a `run-stages` action listing
  every required independent stage still pending, and `sdp.py result --parallel` defers
  the return to repair until every listed stage has reported, so a failure yields one
  repair carrying all findings. The rejected-candidate ceiling counts one rejection per
  candidate. Hosts without the capability keep the sequential `run-stage` order. The
  `copilot-cli` and `claude-code` profiles list `parallel-workers` as `unverified`.
  Custom host profiles must now declare `parallel-workers` (host profile validation
  requires the exact capability set).

- `sdp.py check-plan`: a deterministic, read-only plan check to run before approval.
  It reports `{rule, severity, message, location}` findings for missing plan sections,
  acceptance criteria without verification rows, verification rows without a check,
  XL size or Open uncertainty, protected paths in the boundary, Low risk on a
  security-trigger path, and `TECH.md` doc-sync rules. It exits 4 on any Critical or
  High finding. `TECH.md` section 5 gains optional `Protected paths:`,
  `Security trigger paths:`, and `Doc sync:` bullets; `sdp-plan-delivery` and
  `sdp.planner` run the check before reporting a plan ready.

- Fast lane. A new `PLAN-LITE.md` template (about 15 lines: outcome, non-goals, acceptance
  criteria, `basis:`, allowed paths, verification, autonomy) and `lane: fast` plans for
  size S, risk Low, uncertainty Resolved changes with no upstream artifacts.
  `check-plan` accepts the lite sections but reports High for any other size, risk, or
  uncertainty, a missing or placeholder `basis`, and a security-trigger path without
  Moderate or higher risk. Plan approval in the feature workflow accepts a fast-lane
  plan with a real `basis` under the same rules as `gates: lightweight`, and refuses a
  fast-lane plan that is not size S, risk Low, uncertainty Resolved, or that touches a
  protected or security-trigger path (`fast_lane_ineligible`), so eligibility is enforced
  at approval and in `check-plan`; independent
  review and human acceptance are unchanged. `/plan-task --fast`, `/deliver`,
  `sdp.planner`, and `sdp-plan-delivery` document it.

- Design on demand. A full plan may set `design: not-required` with a `design_reason`;
  feature plan approval then does not wait for the DESIGN gate, and `check-plan`
  reports Medium when the boundary names contract, schema, or migration paths and High
  for a missing reason. An unknown `lane` or `design` value is refused.

### Changed

- A `basis` or `design_reason` must now hold at least two distinct alphanumeric words
  that are not placeholder words, after invisible format characters (such as zero-width
  spaces) are removed; `TBD TBD TBD` and `pending...` are refused. `check-plan` and plan
  approval normalize allowed and policy paths (`..`, `.`, `//`, backslashes, case) before
  matching, treat an empty or `.` allowed path as the whole repository, report absolute or
  root-escaping allowed paths as `path_escape`, and limit the `design_contradiction` test
  exemption to a leading test directory. Allowed paths are parsed one entry per bullet or
  table cell (annotations, parentheticals, and text around backticked paths are scanned,
  never discarded; `**`, `*`, and `.` are whole-repository paths), policy and allowed lists
  split outside braces so `{a,b}` expands, overlap is decided segment by segment (`**`
  spans segments; `README.md` does not overlap `**/auth/**`), a fast-lane entry that is
  not one path or glob per item is a High `path_unparsed` finding that blocks fast lane,
  and fast-lane approval without `.github/TECH.md` reports in `notes`
  that no path policy was applied. A glob without a `/` (`*.sql`, `*.env`) matches at any
  depth on either side, and a slash-less policy pattern matches at any depth even when it is
  a literal name (`.env`, `Dockerfile`, a bare directory such as `auth`), only bare
  code-fence lines are skipped (text after a fence marker is an entry, and is
  `path_unparsed` in the fast lane), a fast-lane entry is exactly one path or glob with no
  note after it (a parenthetical or a note after ` - ` could hide an extensionless policy
  name), and a bare parenthetical bullet such as `(none)` is ignored next to real paths.

- The acceptance brief has one fixed shape of about 20 lines (outcome and demo, an
  AC/evidence/result table, one line per stage verdict, findings of Medium or above,
  deviations, changed paths, merge readiness) ending with
  `accept | reject | correct: <text>`, in `sdp.coordinator`,
  `sdp-workflows`, and the `sdp-delivery-process` reference.

  ### Removed

  - **Breaking: the `sdp.orchestrator` agent is removed.** `/deliver` now routes to the
    `sdp.coordinator` agent, which follows the schema 4 validator (the `sdp-workflows` skill),
    so there is one delivery engine. Anything that invoked `sdp.orchestrator` by name (a custom
    prompt, an agent handoff) must point at `sdp.coordinator` or `/deliver`; the planner handoff
    and every shipped reference already do. The orchestrator wrote schema 3 run records; the
    coordinator writes schema 4 and refuses to write a schema 3 record. The advanced actions keep
    their commands: `/deliver --profile compliance`, `resume`, `inspect`, and `reject` map to
    `approve --profile Compliance` or `raise-profile`, `next`, `inspect`, and `transition --to
    rejected` (`docs/PROTOCOL.md#command-mapping`). `/run-workflow` stays as an alias of
    `/deliver`. See `docs/UPGRADING.md`.

  ### Added (delivery engine)

  - `sdp.py raise-profile --to <profile> --expected-revision <n>` raises the assurance profile
    of an open package (never lowers it; refused while awaiting acceptance and after a
    decision). It backs `/deliver --profile compliance` after the first approval.
  - `sdp.py inspect` and `validate` read a schema 3 record as read-only history (`legacy: true`,
    stage verdicts, a conversion hint when open); feature progress and `sequenced_after` count an
    accepted schema 3 package; every command that writes refuses a schema 3 record with
    `legacy_record`. Candidate identity includes the `.sdp-backup/` folder that `sdp-migrate`
    writes (unless Git ignores it), so a forged backup or journal is visible to assurance.
  - `sdp-migrate` converts an open schema 3 package in `planned` or `awaiting-acceptance` to
    schema 4 in place when its fields map cleanly (keeping `DELIVERY-RUN.json.bak`, binding a
    human-approved plan that passes the `approve` gate checks, and for `awaiting-acceptance`
    binding the candidate and the latest passing stage results, with the union of detected
    triggers, to the working tree, with the details in `migrated_from.notes`), and refuses any
    other open package naming the field. The candidate fingerprint is computed after every
    other write and verified. `--profile-floor`, `--epic-security-policy`, and
    `--mandatory-stage` set the project policy of converted records; a stage they require that
    the carried results do not show returns the package as `changes-requested`. A
    `ceiling_exception` text is preserved in the notes, collapsed to one line.
  - `sdp-migrate apply --decide <id>=accepted|rejected --by <human> [--feedback <text>]` closes
    an open schema 3 `awaiting-acceptance` package whose candidate was already committed, with an
    explicit human decision recorded in a terminal schema 4 record whose evidence is marked
    unverifiable.
  - `sdp-migrate restore` treats the journal as untrusted: it refuses paths under `.git/`,
    absolute or escaping paths, and any file the migration does not write, before changing
    anything. `--status-map` is refused for an accepted or rejected schema 3 record.

  ### Changed (delivery engine)

  - **Breaking for migration: accepted and rejected schema 3 records are no longer rewritten.**
    `sdp-migrate` previously converted them to schema 4; it now leaves them byte for byte
    unchanged as history. Open packages in `delivering`, `blocked`, or `changes-requested` are no
    longer restarted silently; they are refused unless a human maps them with
    `--status-map <id>=planned` (the restart still voids the plan approval). A nested package
    with a `PLAN.md` and no run record is left untouched instead of having its approval voided.
  - Bare `/deliver` approves the plan the human reviewed, recorded against that exact plan
    fingerprint; the coordinator may now write the package `HISTORY.md`.

## [0.6.0] - 2026-11-10

First stable release of the schema-4 line, numbered with the 0.x line the released tags
use. It carries the content rehearsed by the published prerelease of 2026-11-09, which
exercised the tagged release path end to end (release run 42648216366), plus the release
preparation itself.

- Delivery records move to schema 4. Existing 0.5.3 and 0.5.4 projects migrate with the
  `sdp-migrate` skill (preview, backup, restore); open packages restart as `planned` and
  their plan approval must be given again. See `docs/UPGRADING.md`.
- Superseded agents and prompts are candidates for replacement in 2.0; their procedures
  already point at the stage skills. The legacy install scripts were removed in this
  release (see Removed below), and the existing commands map to schema 4 equivalents in
  `docs/PROTOCOL.md`.
- The rehearsal evidence is recorded: `docs/RELEASING.md` documents the verified release
  rehearsal (the release workflow succeeded on its first run, the published ZIP matched a
  locally built archive byte for byte, and the hosted APM channel installed the
  prerelease with initialization run twice from the installed location), and the README
  and the installation guide state the observed evidence per channel.
- The release version is `0.6.0` in `apm.yml` and the plugin manifests (root,
  `.github/plugin/`, `.claude-plugin/`), with marketplace range `^0.6.0`.
- No host has executed a full delivery, and Claude Code is untested; paid AI host trials
  require a separately agreed spending limit. Host qualification continues as a separate
  obligation.
- Distribution qualification: the hosted APM channel and the release ZIP were exercised
  by the prerelease rehearsal; the Copilot CLI marketplace and Claude-hosted channels and
  catalog updates remain unverified.

### Removed

- The legacy installers `install.sh` and `install.ps1` (the 0.5.x install channel) and their
  options documentation, on the owner's explicit approval (2026-11-09). The released 0.5.x
  tags still contain the scripts; the moving-`main` install URLs are retired and no
  download-and-execute wrapper replaces them. New projects initialize with `sdp-init`,
  0.5.3/0.5.4 projects migrate with `sdp-migrate`, and leftover script copies are detected
  from the `.github/sdp-version` marker.

### Documentation

- README rewritten around choosing a workflow, installation channel, initialization, scope,
  evidence, and acceptance. Long material moved to `docs/INSTALLATION.md`, `docs/WORKFLOW.md`,
  `docs/REFERENCE.md`, and `docs/UPGRADING.md`. Statuses are stated as observed: which
  channels were verified, what each host was seen to do, and what is untested.
- The README and installation guide no longer present the legacy install scripts as a
  channel; the scripts themselves are removed (see Removed above) and the channel tables keep
  only APM, native plugin, and release-ZIP guidance.
- `tests/release/test_docs.py` checks links and anchors, named paths, slash commands,
  documented flags, that the retired installers are absent from the channel documentation,
  the state list against the validator, the agent, prompt, skill, and template inventories,
  pinned tags, and that host claims do not exceed the compatibility matrix. It does not
  prove that prose is correct.
- `tests/release/test_docs.py` also asserts the recorded rehearsal evidence and accepts
  prerelease tag suffixes in pinned-version checks, and `tests/release/test_changelog.py`
  binds the extractable-history check to `v0.6.0` and the released tags.

### Changed

- Implementation, planning, and review skills now aim at better code. `sdp-implement` adds
  convention discovery, a test-first loop, a root-cause rule for failing checks, a self-review
  of the diff, and routing to the domain skills. `sdp-plan-delivery` requires plans grounded
  in real files, commands, and named tests. `sdp-technical-review` adds a defect-probe list,
  acceptance-criterion-to-test tracing, and honest handling of unverifiable checks. The four
  domain skills (API, UI, migration, error handling) are tightened and made less
  framework-specific.

- The always-loaded `sdlc-process.instructions.md` shrank from 457 to 133 lines, and the
  generated root `AGENTS.md` from about 640 to 255 lines. The detail it held (profiles,
  assurance triggers, plan contract, supervised delivery, candidate identity, state
  resolution, parallel delivery, run state, worker verdicts, acceptance, feedback routing)
  moved verbatim into the new on-demand `sdp-delivery-process` skill. The rules that must never
  be forgotten stay always-on, the orchestrator and planner now point at the skill, and
  `tests/skills/test_process_instructions.py` keeps the file small and checks that every moved
  section and every always-on rule is still present. Whether a host reliably loads the skill
  when needed has not been observed.
- The worker agents (`sdp.developer`, `sdp.reviewer`, `sdp.security`, `sdp.qa`) point at the
  on-demand `sdp-implement`, `sdp-technical-review`, `sdp-security-review`, and
  `sdp-acceptance-validation` skills for their full stage procedures and keep only routing,
  record duties, verdict scales, and hard constraints inline. Frontmatter, tools, handoffs,
  entry and run conditions, and modes are unchanged; `tests/skills/test_worker_agents.py`
  asserts the pointers, the preserved constraints, and that the referenced skills ship.

### Fixed

- The validator's writer lock lived in a shared temp folder (`sdp-locks`) that another local
  user could create first or fill with symbolic links to hold or divert our lock files. On
  POSIX the folder is now per user, owner-only, checked on every use, and lock files are
  opened without following links; problems are reported as `lock_dir_unsafe` or
  `lock_unusable`. The ownership check itself is untested (it needs a second user).
- The validator's writer lock was keyed on the literal path string, so the same record
  spelled differently (a `..` segment, a symbolic link, different letter case on Windows, an
  8.3 short name such as `RUNNER~1`) got a different lock and two writers did not exclude
  each other. The lock now uses the canonical path. Found by reproducing the first Windows CI
  failure locally under a short temp path; a regression test covers the spellings.
- `sdp-migrate` failed on Python 3.9 (`Path.write_text(newline=)` needs 3.10). Found by the
  first GitHub CI run; the migration tool now uses a 3.9-compatible write, the contract tests
  no longer use the 3.10 call, and `tests/contracts/test_python39.py` rejects such calls in
  shipped scripts. CI annotates each failing test (`scripts/run-suites.py`) because job logs
  need a sign-in to read.
- Added the required name field and folder-matching guidance to the canonical
  skill starter and synchronized its packaged template mirror.
- Clarified that developer validation and independent technical review cannot
  return `not_applicable`; optional security/QA disposition cannot override
  mandatory project controls.
- Synchronized native Copilot and Claude plugin manifests with the current
  0.5.4 package version, without a release-version bump.
- Regenerated root context from canonical instructions to remove the obsolete
  shared ACTIVE delivery-state model and reflect package-scoped state.

### Added

- CI and tag-release workflows (`.github/workflows/`). CI passes on the fork: every job
  is green (Linux `check-all.sh`, Windows suites, Python 3.9 shipped scripts with no
  third-party packages); the release workflow had its first exercise on GitHub during
  the prerelease rehearsal.
  A `v*` tag builds in a read-only job
  (changelog section for exactly that version, all checks, a build that refuses a dirty or
  different tree) and publishes in a separate job: `scripts/publish-release.py` creates or
  resumes a draft, uploads only missing or differing assets, verifies every asset and the
  tag's commit, then publishes; prereleases are never marked latest and a published release
  is never modified. `scripts/changelog.py` extracts the section (no `Unreleased` fallback;
  missing, duplicate, empty, or unterminated sections are errors). All actions are pinned by
  commit. `tests/release/` covers the changelog parser, the publisher (against an in-memory
  store and a local fake GitHub server), and static workflow safety rules. The publisher's
  first GitHub run happened during the prerelease rehearsal.
- `scripts/build-release.py` builds the release ZIP from `apm pack --archive`: bytecode
  caches dropped, text normalized to LF, `LICENSE` and `SETUP.md` added, deterministic
  entry order and timestamps, `SHA256SUMS` and `release-metadata.json`, strict version and
  manifest-name consistency, and an exact APM version pin in `scripts/release-tools.json`.
  The bundle is verified for completeness, byte identity with the source, and unsafe,
  unexpected, or colliding entries before anything is written. `tests/packaging/` covers
  each rule, reproducibility across line endings, and a clean-extraction smoke run.
  `docs/RELEASING.md` documents the build, the tag convention (`v<semver>`), the catalog
  decision, and what remains unverified. The reproducibility evidence covers one commit
  and tool version on two operating systems, not the release runner.
- `sdp-migrate` skill: previews, then migrates SDP 0.5.3 and 0.5.4 projects to schema 4
  with a backup and write-ahead journal, validates the result, and restores everything on
  failure (`restore`, `status` for interrupted runs). Open packages restart as `planned`
  with their approval voided and recorded; accepted and rejected packages are carried
  over only with a recorded human decision; original records are preserved as
  `DELIVERY-RUN.legacy.json`. Copied legacy files are removed only on explicit request,
  by content hash, and move into the backup. Nothing is deleted.
- `feature` workflow: upstream gates derived from each artifact's own approval fields
  (`feature-next`), human-only `approve-artifact` (optionally bound to the fingerprint
  the human saw, refused while a package is in delivery), story availability from the
  backlog's dependencies and accepted packages, plan approval refused while a gate is
  open, and a lightweight path (`gates: lightweight` plus a stated `basis`) that still
  requires a plan, independent review, and human acceptance.
- Plan approval now covers the machine-read frontmatter (`stories`, `sequenced_after`,
  `gates`, `basis`) as well as the body; changing any of them after approval voids it.
- `sdp-init` skill: a non-destructive project initializer that is separate from
  installing the package. It previews first, then with `--apply` creates only a
  missing `.github/TECH.md` (from the installed package's template) and `spec/`,
  never overwrites or deletes, refuses symbolic links, junctions, and path conflicts,
  rolls back anything it created if a step fails, is idempotent, and reports copied
  files from earlier installers without touching them. Templates are never taken from
  the repository being initialized. This replaces the project-setup part of the
  installers, which are removed in this line (see Removed above).
- Host profiles (`sdp-workflows/hosts/*.json`) and `sdp.py next --host <name>`: only
  capabilities a profile verified with cited evidence count, and isolated stages now
  also require an `independent-context` capability, so an unverified host blocks
  instead of allowing self-review. Profiles ship for GitHub Copilot CLI (install and
  skill discovery verified on 1.0.85; delivery not yet executed) and Claude Code (not
  tested; Claude Code was unavailable). `docs/COMPATIBILITY.md` states what was
  observed per host.
- Preview entry points: the `sdp.coordinator` agent and `/run-workflow` prompt run the
  schema 4 bug workflow. `/deliver` and `sdp.orchestrator` are unchanged.
- `sdp-workflows` skill with a validated `bug` workflow definition, and `sdp.py
  next`, a read-only command that derives the next action (dispatch a stage, escalate,
  replan, block for a missing capability, request acceptance) from the stored record,
  plan, and working tree. Resume after interruption is `next`. Plan approval can be
  bound to the plan the human reviewed with `--expect-plan-fingerprint`. Not yet
  wired into agents or prompts; the existing orchestrator is unchanged and still uses
  schema 3 records, so do not mix the two on one package.
- Extracted stage skills: `sdp-investigate`, `sdp-plan-delivery`, `sdp-implement`,
  `sdp-technical-review`, `sdp-security-review`, and `sdp-acceptance-validation`,
  each with an `sdp.skill.json` descriptor and `evals/cases.json` (correct,
  seeded-defect, negative, and escalation cases). `sdp-core` gained the shared
  stage-result and trigger contract and `grade_eval.py`, a deterministic grader for
  results a host produced. Grading checks required evidence, not reasoning quality,
  and no model is run. Existing agents and prompts are unchanged for now.
- `write-tests` rewritten with discovery triggers, failure routing, and the correct
  distinction between isolated unit tests and intended boundary I/O. The four older
  skills gained "Use when" triggers in their descriptions only.
- `scripts/check-skills.py` checks skill names, descriptions, links, descriptors, and
  evaluation cases.
- `sdp-core` skill (not yet wired into agents or workflows): a standard-library
  Python validator for delivery run records (schema 4) that enforces plan
  approval binding, mandatory review, trigger-driven specialist stages,
  candidate fingerprints, repair counting, legal status transitions, and locked
  atomic updates. Contract tests run with `python -m unittest discover -s
  tests/contracts`. See `docs/PROTOCOL.md`; it validates records and is not a
  sandbox.


### Maintenance

- A Python/PyYAML maintainer baseline check with in-memory regression cases for
  metadata drift, missing skill names, generic review-skip wording, and stale
  generated instructions. It checks textual consistency, not runtime delivery
  enforcement. Installer behavior and dependencies are unchanged.

## [v0.5.4]

### Added

- **Parallel delivery with git worktrees** — independent packages can be delivered concurrently on `sdp/<delivery-id>` branches/worktrees. `/plan-task` records a parallel-safety verdict (`independent`, `additive-overlap`, `sequenced`) when other packages are open, the developer edits shared hotspots additively, and the acceptance brief reports read-only merge readiness. Single-package flow is unchanged.

### Changed

- **Package-scoped state** — plans, run records, and history live in `spec/<slug>/deliveries/<delivery-id>/`. Shared specs are read-only during delivery and feature/story status is derived, so parallel packages do not conflict in spec files.
- **`ACTIVE.md` is a local pointer** (`slug`, `title`, `current_gate`, `current_delivery`) with no body; agents must not append notes, summaries, or history to it and move any legacy body content to the package `HISTORY.md`, run record, or gate artifacts. `delivery_status` and `pending_audit` moved to `DELIVERY-RUN.json` schema version 3; `feature_status` is derived. Package resolution order: explicit ID, `sdp/<delivery-id>` branch, `ACTIVE.md`, only open package.
- **`TECH.md` delivery policy** — added integration branch, parallel delivery, and merge hotspot lines.

### Migration

- Move existing `PLAN.md`, run record, and history entries into the package folder and move delivery state out of `ACTIVE.md`; see README "Upgrading to package-scoped state". Installer behavior is unchanged.

## [v0.5.3]

### Added

- **`scripts/sync-templates.sh`** — regenerates the APM `sdp-templates` skill-asset mirror from the canonical `.apm/templates/` directory (`apm run sync-templates`) and checks for drift without modifying files (`apm run check-templates`), replacing the manual byte-for-byte copy obligation.
- **Proportional assurance profiles** — added Lean, Balanced (default), and Compliance delivery profiles. Review remains independent, while specialist security and QA stages run when policy, risk, or independently observable behavior requires them. Compliance retains strict hashes, manifests, environment identity, and evidence retention when a project needs them.
- **Natural-language correction flow** — after the acceptance brief, users can accept, reject, or describe what is wrong without supplying delivery/candidate identifiers. Bounded corrections are repaired and rechecked; changed contracts return to planning.
- **Durable comment policy** — production comments must not contain story/task/epic/AC identifiers, implementation narration, change history, completed planning notes, or obvious code restatements. Developer and reviewer agents now enforce this policy.
- **Implementation autonomy** — plans explicitly preserve developer ownership of naming, idiomatic local design, helper reuse/extraction, and adjacent tests inside the approved outcome and change boundary.

### Changed

- **Simplified `/deliver` workflow** — bare `/deliver` now resolves `spec/ACTIVE.md`, approves the current visible `PLAN.md`, executes it, runs proportionate assurance, and stops at human acceptance. Delivery IDs, plan revisions, digests, and candidate hashes are no longer required when active state is unambiguous. Advanced Compliance, resume, inspect, and reject actions remain available.
- **Risk-based security is now the default** — epic policy is `risk-based | per-story | epic-level | waived`. Specialist security review is triggered by authentication, authorization, secrets, untrusted input, sensitive data, cryptography, trust boundaries, dependency/infrastructure security, regulated controls, or explicit policy.
- **Reviewer and QA responsibilities are separated** — reviewer owns technical correctness, maintainability, scope, and test quality. QA runs when independently exercising observable behavior adds evidence beyond review and focused tests.
- **`PLAN.md` is implementation-focused** — removed normal-mode orchestration bookkeeping such as upstream hashes, model references, resource counters, file manifests, and immutable revision metadata. Plans retain outcome, non-goals, decisions, boundary, ordered work, verification, applicable recovery, and autonomy limits.
- **Delivery evidence is compact by default** — `DELIVERY-RUN.json` schema version 2 is a small resume checkpoint, and `HISTORY.md` stores one final delivery summary plus unresolved blocks/escalations instead of duplicating successful stage narratives and command logs.
- **State model consolidated** — `ACTIVE.md` now uses `current_delivery`, `feature_status`, and `delivery_status`, replacing overlapping `current_story`, `status`, and `final_status` fields.
- **Earlier gates can be right-sized** — small resolved changes may explicitly reference existing product/design contracts instead of generating redundant artifacts, while still requiring an outcome, plan, verification, independent review, and human acceptance.
- **Global standards made proportional** — softened universal requirements around assertions, health endpoints, metrics, branching, ADRs, test placement, and migration rollback so project-specific policy can live in `TECH.md`.
- **All agents and prompts aligned** — role files now contain role-specific behavior rather than repeating the entire run-state and compliance contract. Bare `/deliver`, profile routing, conversational correction, and compact evidence are consistent across agents, prompts, instructions, templates, and README.
- **Skills refined** — API/UI/error-handling skills reinforce durable comments, migration guidance supports safe forward recovery for approved irreversible operations, and test guidance permits multiple assertions that verify one behavioral outcome.
- **Documentation and installer guidance updated** — README now documents the simplified workflow, delivery profiles, security/QA triggers, state migration, and Compliance fallback. Installer behavior is unchanged; output now points users to the SDP Delivery Policy in `TECH.md`.
- **Generated context refreshed** — root `AGENTS.md` and the APM template-asset mirror were regenerated from canonical `.apm/` sources.

### Breaking Changes

- Existing clients must migrate `current_story` to `current_delivery`, `status` to `feature_status`, and `final_status` to the closest `delivery_status`.
- Existing active plans should be regenerated with the simplified `PLAN.md` template.
- New delivery checkpoints use `DELIVERY-RUN.json` schema version 2; unresolved `pending_audit` obligations must be preserved during migration.
- Old agents, prompts, instructions, and templates must not be mixed with the redesigned workflow. Upgrade SDP-managed files together and preserve project `TECH.md` with `SDP_TECH_MODE=skip` when appropriate.

### Removed

- Mandatory plan digests, upstream artifact hashes, full working-tree manifests, environment fingerprints, exact candidate IDs, and immutable plan archives from Lean/Balanced delivery. These remain available through project-configured Compliance policy.
- Required `approve-and-run <delivery-id> <revision>` and `accept <delivery-id> <candidate-id>` syntax from the normal user workflow.

## [v0.5.2]

Customization-layer refactor addressing `SDP-REVIEW.md`, with synchronized documentation and installer notices. No version bump in `apm.yml`/`plugin.json`.

### Added

- **APM-compatible template assets** — canonical `.apm/templates/` files are mirrored into the `sdp-templates` skill because APM 0.29 rejects unknown primitive directories during `apm pack`; process instructions now resolve either direct-installer or APM asset paths.
- **`sdp.orchestrator` agent and `/deliver` prompt** — a supervised-delivery entry point that dispatches `sdp.developer`, `sdp.reviewer`, `sdp.security`, and `sdp.qa` in sequence within one session, ends at a human acceptance checkpoint, and never writes product code itself. Manual mode (`/implement`, `/run-review`, `/audit-security`, `/qa-validate`) remains fully valid and is the required fallback.
- **Final Human Acceptance checkpoint** — a `sdp.qa` Pass now sets `final_status: awaiting-acceptance` and produces an acceptance brief instead of marking the story/feature `done` automatically. Only an explicit human accept/reject/request-changes decision closes a delivery package; acceptance never itself authorizes commit/merge/deploy/next-package.
- **`spec/ACTIVE.md` fields** — added `final_status` (`not-started | in-delivery | awaiting-acceptance | accepted | rejected`) and `pending_audit` (list of outstanding epic audit IDs).
- **Plan digest** — `PLAN.md` approval now records a content fingerprint of the plan body; any later edit to the body invalidates the approval regardless of the `status` field, binding approval to a specific revision instead of a filename.
- **Symmetric upstream-approval enforcement** — every gate agent (`sdp.analyst`, `sdp.architect`, `sdp.planner`, `sdp.developer`/`sdp.orchestrator`) now explicitly refuses to proceed unless its upstream artifact is `status: approved` with `approved_by`/`approved_at` filled in, not just the developer/PLAN.md pair.
- **Capability Sizing** — replaced the fixed Gate 4 Scope Budget (8 files / 300 lines / S-M-L) with an independent Size (S/M/L/XL) x Risk (Low/Moderate/High) x Uncertainty (Resolved/Bounded/Open) rating and outcome-based split criteria, carried from `DESIGN.md` through `EPIC.md`/`BACKLOG.md`/`PLAN.md`.
- **Delivery Contract** — `PLAN.md` restructured into a Human Decision Brief plus an Execution Contract (Delivery Identity, Change Boundary, Work Graph, Verification Matrix, Autonomy Policy, Operational Limits, Recovery).
- **Delivery Run Record**: new `DELIVERY-RUN.json` template for baseline/candidate manifests, steps, results, obligations, resource use and acceptance. HISTORY defines the worker envelope and validation contract. Both manual and supervised runs use the same data format; no runtime engine or dependency is added.
- **Model Policy** — `TECH.md` gained a section mapping each gate role to a model profile label, with an explicit instruction not to invent unavailable model IDs.
- **Deferred-audit closure tracking**: the final package dispatches an aggregate audit against the original epic baseline, then final QA before closure. Intermediate acceptance retains obligations; multi-story/multi-epic packages preserve all policies.

### Changed

- **Central rejected-candidate counter** replaces "same story fails the same hardening step twice" — escalation to the user now triggers after the delivery package's **2nd** rejected candidate, counting rejections from review, security, or QA in any combination, not per-stage.
- **Delivery package** replaces "one story at a time" as the Gate 4-6 unit of work — a package may bundle tightly related stories sharing one coherent, demonstrable outcome; unrelated work is never bundled.
- `sdp.developer`, `sdp.reviewer`, `sdp.security`, `sdp.qa` now describe dual-mode operation: standalone manual handoffs are unchanged, and each also returns a structured result to `sdp.orchestrator` instead of self-chaining when invoked under `/deliver`.
- `write-tests` skill's test-deletion guidance ("fix or delete failing tests") replaced with a requirement for a root-cause explanation and confirmation that equivalent required coverage remains.
- `README.md` — added a "Manual vs. Supervised Delivery" section, updated the Quick Start walkthrough, 6-gate diagram, feedback loop table, feature folder structure, and agents/prompts/templates reference tables.
- Added documented tool allowlists and worker subagent restrictions. The read-only reviewer returns records for the next role/coordinator to persist; terminal permissions are not represented as a sandbox.
- Added explicit approve-and-run/run/resume/accept/reject/request-changes routing with fresh candidate checks and no automatic next-package selection.
- Both installers now report mixed-version upgrade risks and Model Policy setup; copy/force/TECH handling is unchanged. Normalized the touched Bash installer to LF so the raw syntax gate passes. Corrected Bash README examples to apply environment variables to `bash`, not `curl`.
- Regenerated root `AGENTS.md` using the installed APM CLI; no manual edits or archived build changes.

### Not Changed

- Installer copy behavior: both already recursively copy `.apm/` to `.github/`, including the new agent, prompt and run template. Default preservation and explicit force behavior remain intact.
- `apm.yml` / `plugin.json` — no version bump; these point at the `.apm/` directories generically and needed no path changes.
- No durable execution service, authenticated approval system, automatic model selector, or live cross-harness compatibility guarantee is introduced.

## [v0.5.1]

Technical release only — bumps the APM package version and GitHub Copilot plugin release version. No code, agents, prompts, instructions, or skills were changed.

### Changed

- Bumped version to `0.5.1` in `apm.yml` and `plugin.json`.

## [v0.5.0]

### Fixed

- **Plan → Implement infinite loop** — `sdp.developer` previously combined `plan-task` and `implement` modes behind a self-referencing handoff, which in `auto` mode caused agents to repeatedly re-trigger implementation instead of proceeding to review. Split into two agents:
  - `sdp.planner` (Gate 4) — plans only, never writes code, never self-invokes.
  - `sdp.developer` (Gate 5) — implements only, never plans, hands off exactly once to `sdp.reviewer`.
- `coding-standards.instructions.md` and `sdlc-process.instructions.md` both declared `applyTo: "**/*"` and duplicated the same orchestration/routing content, which was concatenated twice into the generated root `AGENTS.md`. `coding-standards.instructions.md` now covers coding standards only; `sdlc-process.instructions.md` is the single source of truth for process/routing.
- `sdp.reviewer`, `sdp.security`, and `sdp.qa` used inconsistent severity scales (Critical/Major/Minor/Suggestion vs. Critical/High/Medium/Low), making hardening findings hard to aggregate. Unified to a single **Critical/High/Medium/Low** scale across all three.

### Added

- **Configurable security review policy** — epics now declare `security_review: per-story | epic-level | waived` (with a mandatory reason for the latter two). Reviewer/security/QA respect this without complaining when explicitly deferred or waived, and still block if the policy is missing on stories touching auth, secrets, external input, or data boundaries.
- **Plan Scope Budget** — `PLAN.md` now requires a mandatory budget (max 8 files, ~300 changed lines, complexity tier S/M/L, stated exploration scope) to keep implementation time and token usage predictable. Oversized stories must be split and returned to Gate 2 instead of being planned/executed as-is.
- **Missing gate artifact templates** — added `.apm/templates/PRD.md`, `BACKLOG.md`, `EPIC.md`, `DESIGN.md`, `PLAN.md`, `HISTORY.md`, each with a `status: draft | approved | rejected` header so gate approval is a checked field rather than inferred from conversation.
- **Hardening loop breaker** — after 2 failed hardening cycles on the same story, the responsible agent stops auto-retrying and escalates to the user (descope, split, or accept documented risk) instead of looping through Gate 5/6 a third time.
- **Resumable session state** — `ACTIVE.md` extended with `current_gate`, `current_story`, and `status` fields so interrupted sessions resume at the correct point.
- **Story sizing / effort feedback** — `sdp.analyst` applies INVEST sizing (~1 day/1 PR per story); `sdp.architect` rates story complexity (S/M/L) in `DESIGN.md` so oversized stories are caught before planning rather than during it.

### Changed

- `README.md` — updated Quick Start walkthrough, 6-gate diagram, feedback loop table, agents/prompts/templates reference tables, and source/installed file-tree diagrams to reflect the `sdp.planner`/`sdp.developer` split, security review policy, and new templates.
- `AGENTS.md` (generated) — regenerated via `apm compile`; no longer contains duplicated routing/orchestration content.
- Bumped version to `0.5.0`; expanded default `targets` in `apm.yml` to include `claude`, `cursor`, `codex`, and `gemini` alongside `copilot`.

### Added

- `apm.json` — Agent Package Manager manifest defining package metadata, components (agents, skills, prompts, templates), and installers
- `package.json` — npm ecosystem compatibility manifest with scoped package name `@wojcikmm/spec-development-protocol`
- APM installation method documented in `README.md` (Method 2)
- APM Package Structure section in `README.md` explaining manifest structure and distribution model
- `sdp.developer.agent.md` — new `Approve plan and proceed to implementation` handoff entry in frontmatter, providing a one-click option to approve the plan produced by `/plan-task` and immediately move to implement mode (alternative to manually invoking `/implement`)
- `install.ps1` — PowerShell installer for Windows users (PowerShell 5.1+/7+), feature-parity with `install.sh`: same environment variables (`SDP_BRANCH`, `SDP_FORCE`, `SDP_TECH_MODE`, `SDP_TARGET`), TECH.md modes, commit-SHA versioning for branch installs, and `spec/` directory creation
- `README.md` — Windows Quick Install section with PowerShell one-liner (`iwr … | iex`), execution-policy note, and PowerShell examples for all install scenarios

### Changed

- `install.sh` — versioning now appends the short commit SHA when installing from a branch (e.g., `main@a1b2c3d`), making branch-based installs comparable and traceable; tag-based installs continue to use the tag name unchanged
- `src/skills/` restructured to comply with the [Agent Skills open standard](https://agentskills.io): each skill is now a subfolder (`<skill-name>/`) containing a `SKILL.md` file instead of a flat `sdp.skill.<name>.md` file
  - `sdp.skill.write-tests.md` → `write-tests/SKILL.md`
  - `sdp.skill.create-api-endpoint.md` → `create-api-endpoint/SKILL.md`
  - `sdp.skill.create-ui-component.md` → `create-ui-component/SKILL.md`
  - `sdp.skill.database-migration.md` → `database-migration/SKILL.md`
  - `sdp.skill.error-handling.md` → `error-handling/SKILL.md`
- All skill frontmatter updated to include both `name` and `description` fields (required by the Agent Skills standard)
- `README.md` — Skills section updated: table now lists skill folders instead of flat files; Customization and Project Structure sections updated to reflect the new layout

### Added

- `src/skills/` directory with 5 web-focused skill files:
  - `write-tests/SKILL.md` — unit and integration test guidance (AAA, TDD, behavior-based testing)
  - `create-api-endpoint/SKILL.md` — REST API endpoint design, validation, auth, error handling
  - `create-ui-component/SKILL.md` — frontend component structure, accessibility, state, testing
  - `database-migration/SKILL.md` — safe schema migrations, rollback patterns, zero-downtime techniques
  - `error-handling/SKILL.md` — error classification, structured logging, safe API responses, retries
- `src/templates/template.skill.md` — starter template for writing custom skills
- `src/prompts/qa-validate.prompt.md` — missing prompt for triggering the QA agent (Gate 6)
- `.github/sdp-version` file written by installer to track installed SDP version
- Feedback loops table in `sdlc-process.instructions.md` documenting return paths for each failure type
- Handoff sequence documentation in `sdp.reviewer.agent.md` and `sdp.qa.agent.md`

### Fixed

- `src/prompts/create-prd.prompt.md` was incorrectly set to `agent: sdp.analyst`; corrected to `agent: sdp.prd`
- `sdp.reviewer.agent.md` had duplicate content between `Responsibilities` and `Review Focus` sections; duplicate removed
- `sdp.developer.agent.md` had three concurrent Gate 6 handoffs (reviewer + security + QA simultaneously); now hands off only to `sdp.reviewer` to enforce the sequential Gate 6 flow

### Changed

- `src/templates/TECH.md` — replaced Azure-specific sections (Azure DevOps, Bicep, Azure Key Vault) with platform-agnostic equivalents covering any CI/CD system, hosting provider, and secrets manager; kept web-application focus
- All agent `Mandatory Context` sections updated: removed "Azure environment constraints" wording; now references "project-specific constraints" from `TECH.md`
- `src/agents/sdp.security.agent.md` — replaced Azure security baselines with OWASP Web Top 10 and generic web security checks (CSP, CORS, cookies, secrets manager agnostic)
- `src/agents/sdp.architect.agent.md` — added explicit output path `docs/architecture/DESIGN-<slug>.md`
- All prompts enriched with prerequisite checklists, descriptions of what will happen, and next-gate guidance
- `README.md` — added Skills section, end-to-end Quick Start example table, feedback loops description, `sdp-version` mention; corrected "Agents hand off automatically" to "Agents suggest handoffs"

---

## [v0.1.0] — Initial release

### Added

- 6-gate SDLC process (`sdlc-process.instructions.md`)
- 8 agents: `sdp.prd`, `sdp.discover`, `sdp.analyst`, `sdp.architect`, `sdp.developer`, `sdp.reviewer`, `sdp.security`, `sdp.qa`
- 8 prompts covering all gates
- `copilot-instructions.md` with global coding standards
- `TECH.md` template
- `install.sh` with `SDP_BRANCH`, `SDP_FORCE`, `SDP_TECH_MODE`, `SDP_TARGET` options
- `template.agent.md` and `template.prompt.md`
