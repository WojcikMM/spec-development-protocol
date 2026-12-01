# Reference

Inventories of what the package contains. Everything here lives under `.apm/` in the source
repository and is checked against it by `tests/release/test_docs.py`.

## Agents

| Agent | Responsibility |
| --- | --- |
| `sdp.discover` | Discover legacy technology context |
| `sdp.prd` | Define product outcome and scope |
| `sdp.analyst` | Create coherent stories and acceptance criteria |
| `sdp.architect` | Record right-sized technical decisions |
| `sdp.planner` | Create an implementation-grade plan |
| `sdp.developer` | Implement product code and tests |
| `sdp.reviewer` | Review technical correctness and maintainability |
| `sdp.security` | Audit security-sensitive changes |
| `sdp.qa` | Validate independently observable acceptance |
| `sdp.coordinator` | Deliver one package by following the validator's next action, dispatching the independent workers; the agent behind `/deliver` |

## Prompts

| Prompt | Purpose |
| --- | --- |
| `/discover-tech` | Draft TECH from repository evidence |
| `/create-prd` | Draft product requirements |
| `/refine-backlog` | Draft stories and acceptance criteria |
| `/design-system` | Draft technical design |
| `/plan-task` | Plan the active delivery |
| `/deliver` | Deliver the active plan: approval, implementation, assurance, acceptance brief |
| `/implement` | Manual implementation |
| `/run-review` | Manual review |
| `/audit-security` | Manual security audit |
| `/qa-validate` | Manual acceptance validation |
| `/run-workflow` | Alias of `/deliver` |

## Skills

| Skill | Purpose |
| --- | --- |
| `create-api-endpoint` | Secure REST endpoint guidance |
| `create-ui-component` | Accessible UI component guidance |
| `database-migration` | Safe migration and recovery guidance |
| `error-handling` | Consistent observable failure handling |
| `write-tests` | Meaningful behavior-focused tests |
| `sdp-core` | The validator for delivery run records, schemas, and the stage-result grader |
| `sdp-workflows` | The `bug` and `feature` workflow definitions, host profiles, and the `/deliver` procedure |
| `sdp-init` | Create the project's `TECH.md` and `spec/` without overwriting anything |
| `sdp-migrate` | Move an SDP 0.5.3 or 0.5.4 project to the schema 4 layout, convert an open schema 3 package, with backup and restore |
| `sdp-investigate` | Diagnose a reported defect before a plan |
| `sdp-plan-delivery` | Produce an implementation-grade plan |
| `sdp-implement` | Implement inside an approved boundary |
| `sdp-technical-review` | Independent technical review |
| `sdp-security-review` | Independent security review |
| `sdp-acceptance-validation` | Independent acceptance validation |
| `sdp-templates` | Generated copies of the templates (APM cannot package `.apm/templates/` directly) |
| `sdp-delivery-process` | The full text of the delivery process (profiles, assurance triggers, state, parallel delivery, acceptance, feedback routing), loaded on demand instead of with every conversation |

## Validator commands

The `sdp-core` validator is `python <installed skills>/sdp-core/scripts/sdp.py`. Every
command takes `--repo <path>` and `--json`; package commands also take
`--package spec/<slug>/deliveries/<delivery-id>`. The full contract is in
[PROTOCOL.md](PROTOCOL.md).

| Command | Purpose |
| --- | --- |
| `check-plan` | Read-only plan check before approval: findings `{rule, severity, message, location}`; exit 4 on any Critical or High finding. `--tech <path>` overrides `.github/TECH.md` for the optional protected, security-trigger, and doc-sync bullets |
| `next`, `inspect`, `validate` | Read-only: the next required action, the record summary, the record check. `next --queue <p1>,...` walks several packages in order and stops at the first human-owned action |
| `stats` | Read-only: delivery statistics over `spec/` (or `--packages <p1>,...`), per package and in aggregate; a metric is `null` when the records cannot supply it |
| `acceptance-brief --queue <p1>,...` | Read-only: every queued package awaiting acceptance, with the per-package decision commands |
| `approve`, `transition`, `result`, `disposition`, `raise-profile` | Record a plan approval, a status change, a stage verdict, a trigger disposition, or a raised assurance profile. `approve --set <p1>,... --by <human> [--set-id <name>]` approves several plans in one decision |
| `feature-next`, `approve-artifact` | Feature gates: the next feature-level action and a human's artifact approval. `approve-artifact --bundle PRD,BACKLOG,EPIC-* --slug <slug> --by <human>` approves several gate artifacts in one decision |

`inspect` and `validate` also read a schema 3 record as read-only history (`legacy: true`);
every command that writes refuses one with `legacy_record`.

`inspect` and `validate` also emit non-blocking brevity `warnings` when a
`HISTORY.md` entry is longer than about 15 lines or a stage-result `checks`
item is longer than about 160 characters. Warnings never change `valid` or the
exit code; the Compliance profile is exempt because it keeps full evidence.

Exit codes: 0 success, 1 invalid record, 2 usage or environment error, 3 stale writer or
lock conflict, 4 `check-plan` found a Critical or High finding.

## Templates

| Template | Purpose |
| --- | --- |
| `TECH.md` | Stack, commands, conventions, delivery policy |
| `AGENTS.md` | Scoped context map |
| `ACTIVE.md` | Local pointer to the active feature and package |
| `PRD.md` | Product outcome |
| `BACKLOG.md`, `EPIC.md` | Stories, acceptance criteria, security policy |
| `DESIGN.md` | Contracts, boundaries, decisions |
| `PLAN.md` | Outcome, work, boundary, verification, autonomy |
| `PLAN-LITE.md` | Fast-lane plan for size S, risk Low, uncertainty Resolved changes (`lane: fast`, `basis:`) |
| `APPROVAL-POLICY.md` | Opt-in approval policy: a named human approves a scoped, expiring delegation once (default conservative, `on_accept: none`) |
| `DELIVERY-RUN.json` | Compact resume state |
| `HISTORY.md` | Final outcomes and unresolved blocks |
| `template.agent.md`, `template.prompt.md`, `template.skill.md` | Starters for custom agents, prompts, and skills |

## Customization

| Need | Location |
| --- | --- |
| Project coding standards | `.github/instructions/coding-standards.instructions.md` |
| Delivery, security, and QA policy | `.github/TECH.md` |
| Custom agents | `.github/agents/*.agent.md` |
| Custom prompts | `.github/prompts/*.prompt.md` |
| Custom skills | `.github/skills/<name>/SKILL.md` |
| Module context | repository or module `AGENTS.md` files |

The paths assume files installed into `.github/`. With APM or a native plugin the host places
the package's files itself; keep project-owned files (`TECH.md`, `AGENTS.md`, `spec/`) in the
repository and never edit installed package files in place.

## Repository structure

```text
.apm/
  agents/ instructions/ prompts/
  skills/
    sdp-templates/assets/   # generated mirror of .apm/templates
  templates/                # canonical authoring source
docs/                       # this documentation
scripts/                    # maintainer tooling (not shipped)
spec/                       # delivery records of this repository itself
tests/                      # contracts, skills, init, migrate, packaging, release
```

Edit distributable content only in `.apm/`; the repository's own `.github/` is for maintainer
automation. After changing `.apm/templates/` run `bash scripts/sync-templates.sh` (or
`apm run sync-templates`) and check with `--check` (`apm run check-templates`).
