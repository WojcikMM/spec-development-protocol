---
description: Alias of /deliver, kept for the preview name. Runs the same coordinator and workflow loop.
argument-hint: "[delivery-id | inspect | resume]"
agent: sdp.coordinator
---

`/run-workflow` is an alias of `/deliver`. Run exactly what `/deliver` describes: follow the
`sdp-workflows` skill for the resolved package (`next`, do that action, record the result,
`next` again), stop for human decisions, and never approve a plan you were not given or
accept a delivery yourself. `inspect` and `resume` mean the same as in `/deliver`.
