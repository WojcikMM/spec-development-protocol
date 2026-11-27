---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-27T12:05:00+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D4 (approve DESIGN.md first)
---

# Plan: Parallel Assurance With Merged Repair (sdp-fast-delivery-DP-2)

## Outcome and Demonstration

- **Outcome**: once the developer passes, a host with parallel workers runs
  the reviewer and any triggered security and QA stages concurrently on the
  same candidate. A failure produces one repair that carries every finding.
- **Demonstration**: in a scenario test with the `parallel-workers`
  capability, `next` returns `run-stages: [reviewer, security]`. Then:
  1. Record reviewer `fail`. `next` still waits for security.
  2. Record security `fail`. `next` returns one developer repair carrying both
     findings.
- **Acceptance criteria**:
  1. `next` returns a `run-stages` action listing all required, pending,
     independent stages, but only when the capabilities include
     `parallel-workers`.
  2. Without that capability, the behavior is identical to the current
     sequential `run-stage` output. Existing tests pass unchanged.
  3. The repair is withheld until every listed stage has a result or `blocked`
     for the current candidate. The repair action merges all findings.
  4. A `blocked` stage among the parallel results still yields a
     `resolve-block` path. Nothing is silently skipped.
  5. The rejected-candidate ceiling counts one rejection per candidate, not
     one per failing stage.
  6. `copilot-cli.json` and `claude-code.json` declare `parallel-workers` as
     `unverified` until it is observed.
- **Non-goals**:
  - No concurrent developer work.
  - No change to isolation.
  - No orchestrator (schema 3) change beyond a doc note.

## Relevant Context and Decisions

- Read:
  - `next_action`, `_stage_action`, `record_result`, `CAPABILITY_NAMES` and
    `validate_host_profile` in `.apm/skills/sdp-core/scripts/sdp.py`;
  - `tests/contracts/test_workflow.py`;
  - the `hosts/*.json` files.
- Settled:
  - Today a single failing result triggers repair immediately (`failing`
    branch in `next_action`). This package defers that branch until the
    parallel set has reported.

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | M |
| Risk | Moderate (state machine) |
| Uncertainty | Resolved |
| Assurance profile | Balanced; QA required (resume/interrupt behavior) |
| Security policy | risk-based |

## Change Boundary

- **Allowed paths**:
  - `.apm/skills/sdp-core/scripts/sdp.py`;
  - `.apm/skills/sdp-core/references/stage-result.md`;
  - `.apm/skills/sdp-workflows/SKILL.md` and `hosts/*.json`;
  - `.apm/agents/sdp.coordinator.agent.md`;
  - `tests/contracts/`;
  - `docs/PROTOCOL.md`, `docs/COMPATIBILITY.md` and `docs/WORKFLOW.md`;
  - `README.md` and `CHANGELOG.md`;
  - this folder.
- **Exclusions**:
  - the record schema fields (reuse `stage_results`);
  - the workflow JSON stage list.

## Parallel Delivery

- **Open packages compared**: sdp-fast-delivery-DP-1.
- **Verdict**: additive-overlap.
- **Shared hotspot**: `sdp.py`. Edit `next_action` and add a capability name.
  DP-1 adds a separate subcommand, so keep the blocks separate.

## Work

1. Add `parallel-workers` to `CAPABILITY_NAMES` and the host profiles
   (`unverified`). Verify with `python scripts/run-suites.py contracts`.
2. Implement the `run-stages` action and deferred, merged repair in
   `next_action`. Verify with new scenario tests: all pass, one fails, both
   fail, blocked, and an interrupted resume mid-parallel.
3. Confirm the ceiling counts per candidate. Verify with a test where two
   candidates each have 2 failing stages, which escalates after the second
   candidate.
4. Update the workflow skill and coordinator: dispatch the listed stages
   concurrently, record each one, then call `next`.
   Verify with `python scripts/run-suites.py skills`.
5. Update the docs and CHANGELOG. Verify with `bash scripts/check-all.sh`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Parallel action | scenario test with the capability | `run-stages` lists the pending stages |
| Sequential fallback | existing workflow tests | unchanged pass |
| Deferred merged repair | two-fail scenario | one repair, both findings |
| Blocked handling | blocked + fail scenario | resolve-block before repair |
| Ceiling per candidate | two-candidate scenario | escalate after the 2nd |
| Resume | interrupted scenario | the same pending set is returned |

## Applicable Risk and Recovery

- Rollback: remove the capability. The behavior then reverts to sequential.

## Autonomy and Escalation

- The standard rules apply.
- Replan if a record schema change is needed.
