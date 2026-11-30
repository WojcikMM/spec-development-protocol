# Delivery History - Converge on One Delivery Engine (sdp-fast-delivery-DP-4)

## 2026-11-27 - Blocked: real host delivery not yet executed

Approved by wojcikmm-dnv (bare `/deliver`, all remaining fast-delivery plans in one decision).

Delivered: `/deliver` routes to `sdp.coordinator` (`/run-workflow` kept as an alias);
`sdp.orchestrator` removed (breaking change named in CHANGELOG and UPGRADING); schema 3 records are
read-only legacy to the validator (`legacy_record`); `sdp-migrate` converts an open `planned` or
`awaiting-acceptance` record with a clean mapping (keeps `.bak`), refuses the rest naming the field,
never rewrites accepted or rejected history, and has an explicit human `--decide` path;
`raise-profile` for `--profile compliance`.

Assurance: developer, reviewer, security and QA all pass. Security first failed (High: forged
`.sdp-backup` journal could overwrite any in-repo file); one autonomous repair; re-review clean.

BLOCKED (plan criterion 5): the real host delivery was not executed. Starting one needs
sdp-fast-delivery-DP-2 and DP-3 accepted by a human (they are open schema 3 packages and the
validator reports `prerequisite_open`), and both host profiles stay `unverified`, so a human must
supply `--capabilities`. `delivery_executed` remains `false`. The package is not accepted on tests
alone. Steps to finish: commit or accept DP-1..DP-3, then run the plan-approved `approve` with
`--mandatory-stage security --mandatory-stage qa --epic-security-policy per-story`, run bare
`/deliver` on one host, record the evidence here, and set `qualification.delivery_executed: true`
with `docs/COMPATIBILITY.md` and the README line.

Not run: `bash scripts/check-all.sh` (dirty tree). Nothing was committed by the delivery.
