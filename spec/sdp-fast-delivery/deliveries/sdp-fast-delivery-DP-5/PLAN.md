---
status: approved
approved_by: wojcikmm-dnv
approved_at: 2026-11-27T12:05:00+01:00
gates: lightweight
basis: spec/sdp-fast-delivery/DESIGN.md D1, D2, D3 (approve DESIGN.md first)
sequenced_after: [sdp-fast-delivery-DP-4]
---

# Plan: Delegated Approval Policy and Review Digest (sdp-fast-delivery-DP-5)

## Outcome and Demonstration

- **Outcome**: a human approves a scoped, expiring
  `spec/APPROVAL-POLICY.md` once. After that, eligible S/Low packages are
  plan-approved and accepted by the validator in the policy's name.
  Everything else still stops for a human.
  Every delegated decision appears in a digest that a human acknowledges or
  rejects post hoc. This replaces the informal chat "standing exception".
- **Demonstration**: in a scenario test, an approved policy auto-approves and
  auto-accepts a fast-lane package. The same package with a Medium finding
  stops for a human. `digest` lists the first package, and
  `digest --ack --by <human>` resets the counter.
- **Acceptance criteria**:
  1. `APPROVAL-POLICY.md` is an artifact that only a named human can approve,
     through `approve-artifact`. Agent identities are refused, using the
     existing `not_a_human` check. Any edit voids it, through its
     fingerprint.
  2. `next` returns `policy-approve-plan` or `policy-accept` only when every
     D2 condition holds. These include no Critical/High finding from
     `check-plan` and the counter being below `max_auto_accepts`. In every
     other case it returns the existing human action, with a `policy_reason`
     explaining why it did not qualify.
  3. Expired, unapproved, voided or Compliance-profile cases never delegate.
  4. Delegated records store `decided_by: policy:<id>`, `granted_by` and
     `policy_fingerprint`. The `DELIVERY-RUN` schema and `validate_record`
     accept them only with a matching approved policy.
  5. `digest` lists unacknowledged delegated decisions.
     `digest --ack --by <human>` and
     `digest --reject <delivery-id> --by <human> --reason` record
     acknowledgement or a post-hoc rejection without changing terminal
     status.
  6. `on_accept: commit` creates at most one local commit of the package's
     changed paths. It never pushes. The default is `none`.
  7. The core rule is reworded per D1 in
     `sdlc-process.instructions.md`, `process-detail.md`, the agents, the
     docs, and the regenerated `AGENTS.md`.
  8. A template `APPROVAL-POLICY.md` ships with conservative defaults. Init
     does not create it, so it is opt-in.
- **Non-goals**:
  - No push, merge, deploy or tag.
  - No delegation of security-triggered or `never_delegate` work.
  - No policy authoring by agents.

## Relevant Context and Decisions

- Read:
  - `approve_artifact`, `artifact_state`, `not_a_human`, `is_agent_identity`,
    `transition`, `ALLOWED`, `validate_record` and `next_action` in `sdp.py`;
  - `run-record.schema.json`;
  - `tests/contracts/test_feature.py` (the artifact approval patterns).
- Settled: D1-D3. The owner approved the D1 rule change on 2026-11-26. This
  plan's approval still has to confirm it.

## Delivery Shape

| Field | Value |
| --- | --- |
| Size | L |
| Risk | High (approval authority) |
| Uncertainty | Resolved |
| Assurance profile | Balanced, with mandatory security and QA |
| Security policy | per-story |

## Change Boundary

- **Allowed paths**:
  - `sdp.py` and `run-record.schema.json`;
  - `.apm/templates/APPROVAL-POLICY.md` and its synced asset;
  - `.apm/skills/sdp-workflows/`, `sdp-delivery-process/` and
    `sdp-templates/`;
  - `.apm/agents/` (coordinator and planner);
  - `.apm/instructions/sdlc-process.instructions.md`, then `AGENTS.md`;
  - `.apm/prompts/deliver.prompt.md`;
  - `tests/`;
  - `docs/`, `README.md` and `CHANGELOG.md`;
  - this folder.
- **Exclusions**:
  - init defaults;
  - release automation;
  - any network or git push.

## Work

1. Add policy parsing, validation, the fingerprint and approval via
   `approve-artifact`. Verify with contract tests for an agent identity,
   placeholders, expiry and an edit after approval.
2. Add the eligibility evaluator and the `next` actions, plus the
   `policy_reason`. Verify with a scenario matrix: each D2 condition failing
   alone.
3. Add the record fields, schema and `validate_record` binding. Verify with a
   forged `decided_by: policy:x` that has no matching approved policy, which
   must be refused.
4. Add `digest`, `--ack`, `--reject` and the counter. Verify with contract
   tests.
5. Add the optional local commit for `on_accept: commit`. Verify with a test
   in a temp repo: only the changed paths are committed, and there is no
   remote.
6. Reword the rule, add the template, the docs and the CHANGELOG. Verify with
   `bash scripts/check-all.sh`.

## Verification

| Acceptance behavior | Evidence/check | Expected result |
| --- | --- | --- |
| Human-only policy approval | contract test with an agent identity | refused |
| Eligibility gates | one failing test per condition | human action + reason |
| Expiry/Compliance/void | tests | never delegates |
| Forged delegation | validate test | invalid record |
| Digest flow | tests | listed, ack resets, reject recorded |
| Commit scope | temp-repo test | only changed paths, no push |

## Applicable Risk and Recovery

- Security: the threat is self-approval by an agent. Mitigations are the
  human-only artifact approval, the fingerprint binding, the validator
  re-check at every `next`, and a fail-closed default.
- Rollback: delete or unapprove the policy. Behavior then returns to fully
  human.

## Autonomy and Escalation

- Replan if any condition must loosen beyond D2.
- Replan if delegation would touch push or merge.
