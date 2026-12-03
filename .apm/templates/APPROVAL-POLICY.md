---
status: draft
approved_by: pending
approved_at: pending
approved_fingerprint: pending
policy_id: <policy-id>
expires_at: <ISO instant with an offset, at most 366 days after approval>
max_auto_accepts: 3
auto_plan_sizes: [S]
auto_plan_risks: [Low]
auto_plan_uncertainty: [Resolved]
auto_profiles: [Lean, Balanced]
auto_accept_max_severity: Low
auto_accept_max_repairs: 0
never_delegate_paths: [.github/workflows/**, "**/migrations/**", ".env*", "**/*.pem", "**/auth/**", "**/secrets/**", .github/TECH.md, spec/APPROVAL-POLICY.md]
never_delegate_changes: [public-contract, dependency, data-boundary, destructive, release]
on_accept: none
---

# Approval Policy

This file lets a named human approve, once, that the validator may take the plan
approval and the acceptance decision for small, low-risk packages. It is opt-in: copy
it to `spec/APPROVAL-POLICY.md` and fill in `policy_id` and `expires_at`. Nothing is
delegated until a human approves it.

## How it works

- Only a named human approves it, with
  `sdp.py approve-artifact --path spec/APPROVAL-POLICY.md --by <name> --expect-fingerprint <fingerprint from sdp.py policy>`.
  An agent identity is refused. Any edit after approval voids it, because the
  approval stores a fingerprint of every field and the body.
- Every field above is required and strictly validated. There are no defaults, and
  unknown fields are refused. A policy that is expired, unapproved, voided, or invalid
  delegates nothing.
- `expires_at` must be an ISO 8601 instant with seconds and an offset, after the
  approval and at most 366 days after it.
- `max_auto_accepts` (1 to 20) is the number of delegated acceptances that may await
  human review. A human clears it with `sdp.py digest --ack --by <name>`.
- A plan qualifies only when its size, risk, and uncertainty are in the lists, no
  security trigger applies, `check-plan` reports no Critical or High finding, and no
  allowed path matches `never_delegate_paths`.
- An acceptance qualifies only when every required stage passed, no finding is above
  `auto_accept_max_severity` (None, Low, or Medium), repairs are within
  `auto_accept_max_repairs` (0 or 1), the changed paths are inside the plan's allowed
  paths, and the counter is below `max_auto_accepts`.
- The Compliance profile never delegates, and neither do security-triggered changes or
  the `never_delegate_changes` kinds. `destructive` and `release` must stay listed.
- `on_accept: commit` makes one local commit of only the package's changed paths after
  an acceptance by this policy. It never pushes. `none` makes no commit.

## Notes for the approving human

- Review `never_delegate_paths` against this repository's sensitive areas before you
  approve. The list above is only a starting point.
- A plan can declare `changes: [dependency]` (or another kind) in its frontmatter. The
  validator also reads change kinds from path names, as a backstop.
- Delegated decisions are listed by `sdp.py digest`. Acknowledge them, or reject one
  after the fact, with a reason.
- To stop delegating, delete the file or set `status: draft`.
