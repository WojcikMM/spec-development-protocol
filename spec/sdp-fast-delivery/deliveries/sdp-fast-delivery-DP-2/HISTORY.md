# Delivery History - Parallel Assurance With Merged Repair (sdp-fast-delivery-DP-2)

## 2026-11-27 - Awaiting acceptance

Approved by wojcikmm-dnv (bare `/deliver`, all remaining fast-delivery plans in one decision).

Delivered the `parallel-workers` capability (unverified in both host profiles), the
`run-stages` action, `result --parallel` (defers repair until every dispatched stage has
reported), merged-findings repair, and a per-candidate rejection ceiling. Without the
capability the sequential `run-stage` output is unchanged. Docs, README and CHANGELOG updated.
`result --parallel` is not named in the plan; it is how a result is marked as part of a set.

Assurance:

- Developer: contracts 196, skills 43, init 32, migrate 46, packaging 47, release 114 pass;
  baseline, skills, template sync and `git diff --check` pass.
- Reviewer: pass; Mediums fixed in one bounded repair and re-reviewed. Open Low: a stage
  recorded `not_applicable` and later made required counts as reported.
- QA: pass; real CLI scenarios for every plan Verification row.
- Security: not applicable (reason in the run record).

Not run: `bash scripts/check-all.sh` (it refuses a dirty tree). Nothing was committed by the
delivery.
