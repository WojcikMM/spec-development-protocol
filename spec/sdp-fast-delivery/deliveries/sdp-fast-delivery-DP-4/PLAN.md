---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-27T12:05:00+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D10 (approve DESIGN.md first)
sequenced_after: [sdp-fast-delivery-DP-2, sdp-fast-delivery-DP-3]
---

# Plan: Converge on One Delivery Engine (sdp-fast-delivery-DP-4)

## Outcome and Demonstration

- **Outcome**: `/deliver` runs the schema 4 validator-driven workflow. The
  schema 3 orchestrator path is retired. Open schema 3 packages are converted,
  or refused with guidance. Accepted history stays readable.
- **Demonstration**: on one host (Copilot CLI or Claude Code), bare `/deliver`
  takes a real S package through these steps, with evidence in this package's
  `HISTORY.md`:
  1. approval;
  2. developer;
  3. independent reviewer;
  4. acceptance brief.

  The host profile then records `delivery_executed: true`.
- **Acceptance criteria**:
  1. `deliver.prompt.md` routes to the coordinator and the `sdp-workflows`
     loop. `run-workflow.prompt.md` becomes an alias or is removed, and the
     command mapping in `docs/PROTOCOL.md` is updated.
  2. `sdp.orchestrator` is removed, or reduced to a redirect, with the
     breaking change named in CHANGELOG and `docs/UPGRADING.md`.
  3. The migration handles an open schema 3 `DELIVERY-RUN.json` in one of two
     ways:
     - it converts it to schema 4 when the status is `planned` or
       `awaiting-acceptance` and the fields map cleanly;
     - otherwise it refuses, naming the field.

     Terminal schema 3 records are never rewritten, and `inspect` reads them.
  4. The advanced actions (`--profile compliance`, `resume`, `inspect`,
     `reject`) work through the validator.
  5. One real host delivery is executed and recorded. If no host can execute
     it, the package is `blocked`, not accepted on tests alone.
- **Non-goals**:
  - No change to stage semantics.
  - No new features (DP-5/DP-6 build on this).

## Relevant Context and Decisions

- Read:
  - `.apm/agents/sdp.orchestrator.agent.md`;
  - `sdp.coordinator.agent.md`;
  - `.apm/prompts/deliver.prompt.md` and `run-workflow.prompt.md`;
  - `.apm/skills/sdp-migrate/`;
  - `.apm/skills/sdp-core/schemas/run-record.schema.json`;
  - `tests/migrate/`;
  - `docs/PROTOCOL.md#command-mapping`;
  - `hosts/*.json`.
- Settled:
  - This repository's own `spec/sdp-2-*` records are schema 3 and accepted.
    They must stay valid as history.

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | L |
| Risk | High (breaking user-facing command behavior, migration) |
| Uncertainty | Bounded (host execution not yet observed) |
| Assurance profile | Balanced, plus mandatory security and QA |
| Security policy | per-story (migration and file ownership) |

## Change Boundary

- **Allowed paths**:
  - `.apm/agents/`;
  - `.apm/prompts/deliver.prompt.md` and `run-workflow.prompt.md`;
  - `.apm/skills/sdp-workflows/`, `sdp-core/` and `sdp-migrate/`;
  - `.apm/instructions/sdlc-process.instructions.md`, then `AGENTS.md` via
    `apm compile`;
  - `tests/`;
  - `docs/`, `README.md` and `CHANGELOG.md`;
  - `plugin.json` manifests, only if the agent lists change;
  - this folder.
- **Exclusions**:
  - accepted `spec/sdp-2-*` records;
  - release workflows.

## Work

1. Add the schema 3 to 4 conversion and refusal to `sdp-migrate`, with tests.
   Verify with `python scripts/run-suites.py migrate`.
2. Route `/deliver` to the coordinator, and map the advanced actions to
   validator commands. Verify with skills and contracts tests.
3. Retire or redirect `sdp.orchestrator`, and update the manifests and
   packaging tests. Verify with `python scripts/run-suites.py packaging`.
4. Update `docs/PROTOCOL.md`, `WORKFLOW.md`, `UPGRADING.md`,
   `COMPATIBILITY.md` and `README.md`, plus the CHANGELOG breaking note.
   Verify with `python scripts/run-suites.py release`.
5. Run one real host delivery and record the evidence. Update the host
   profile. Verify against the `HISTORY.md` evidence.
6. Verify with `bash scripts/check-all.sh`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Conversion and refusal | migrate tests | converts cleanly, refusal names the field |
| History untouched | test over `spec/sdp-2-*` | inspect works, files unchanged |
| /deliver routing | skills tests on the prompt and agent | coordinator path |
| Advanced actions | contract tests | validator commands |
| Real host run | HISTORY evidence + host profile | `delivery_executed: true` |

## Applicable Risk and Recovery

- Compatibility: this is a breaking change for users of `sdp.orchestrator`.
  Document it in UPGRADING.
- Rollback: revert the package. Converted schema 4 records keep a `.bak` of
  the schema 3 original.

## Autonomy and Escalation

- Replan if the conversion would need to rewrite accepted records.
- Stop and ask if no host can execute the delivery.
