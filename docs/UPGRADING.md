# Upgrading and Migration

Choose by what your project has today.

| Your project | Do this |
| --- | --- |
| SDP 0.5.3 or 0.5.4 (with or without `spec/` state) | Migrate with `sdp-migrate` (below). |
| A project with schema 3 records written by the earlier `/deliver` | Run `sdp-migrate preview`: accepted and rejected records stay as history, an open `planned` or `awaiting-acceptance` package is converted, anything else is refused with the field named. |
| An earlier layout (0.5.2 or older) | Not supported by the tool; upgrade by hand to 0.5.3 using the steps at the end of this page, then migrate. |
| No `spec/` state yet | Nothing to migrate; initialize the project (see [Installation](INSTALLATION.md)). |

## Migrating to the schema 4 layout

`sdp-migrate` moves delivery records to schema 4 without inventing approvals. Commit or back
up your work first. It previews by default.

```bash
python <installed skills>/sdp-migrate/scripts/migrate.py --repo . preview
python <installed skills>/sdp-migrate/scripts/migrate.py --repo . apply
```

What it does:

- **Accepted and rejected schema 3 packages are history and are never rewritten.** The tool
  leaves their files byte for byte as they are, provided the decision names a human;
  otherwise it stops and asks. `sdp.py inspect` and `validate` still read them (reported as
  `legacy: true`), and feature progress and `sequenced_after` still count an accepted one.
  Nothing writes to them.
- **An open schema 3 package whose fields map cleanly is converted to schema 4 in place.**
  Only `planned` and `awaiting-acceptance` qualify. The original is kept as
  `DELIVERY-RUN.json.bak` and its hash is recorded in `migrated_from`, and `HISTORY.md` gets a
  "Converted to schema 4" entry. A human-approved `PLAN.md` is bound as it stands (its
  approver and time are not re-asked), but only if it passes the same gate checks as
  `sdp.py approve` (upstream gates, or a stated basis for a lightweight or fast-lane plan);
  otherwise the package is refused. For `awaiting-acceptance` the candidate and the passing
  stage results are bound to the working tree at conversion. That tree must still contain every
  path in `changed_paths` (a trailing `/` matches a folder, and entries inside the package
  folder are ignored), and anything else changed must be limited to this package's folder and
  `spec/`: a changed path anywhere else is refused, naming the count and the first few paths.
  Earlier assurance cannot be re-verified against that tree, so request changes if it is not
  what was reviewed. Only the latest result of each stage is carried over, but the union of the
  `detected_triggers` of every result is kept, so a trigger an earlier run reported still
  requires its stage. A `ceiling_exception` text is preserved in `migrated_from.notes`
  (collapsed to one line) because schema 4 has no field for it, and `capability_source` stays
  empty.
- **The project policy comes from the command line.** Schema 3 records none, so converted and
  restarted records get the defaults (profile floor Lean, risk-based security, no mandatory
  stages) unless you pass the same flags as `sdp.py approve`: `--profile-floor`,
  `--epic-security-policy`, and `--mandatory-stage` (repeatable). The applied policy is
  written to `migrated_from.notes`. A record's own profile is raised to the floor, never
  lowered. When the policy, or a trigger an earlier result reported, requires a stage the
  carried results do not show, the package returns as `changes-requested` so that stage runs;
  acceptance stays blocked until it passes.
- **Only one `awaiting-acceptance` package is converted per run**, because its candidate covers
  the whole working tree including the other package's record. Convert, accept, or reject one,
  then run the tool again.
- **A candidate that was already committed can be closed by an explicit human decision.** An
  open schema 3 `awaiting-acceptance` package cannot be converted when its work is no longer
  uncommitted. If you have reviewed it, record your decision yourself:

  ```bash
  python <installed skills>/sdp-migrate/scripts/migrate.py --repo . apply \
    --decide <package id>=accepted --by "<your name>" --feedback "<optional text>"
  ```

  `--decide <id>=accepted|rejected` needs `--by` with the name of a human (an agent identity
  or a placeholder is refused) and is never inferred. It is valid only for an open schema 3
  package in `awaiting-acceptance`; any other status is refused. The result is a terminal
  schema 4 record that carries `decided_by`, `decided_at`, and the feedback, a
  `DELIVERY-RUN.json.bak` of the original, and a "Human decision recorded" entry in
  `HISTORY.md`. Its `migrated_from.notes` state that the evidence is unverifiable: no stage
  result is carried over and none is re-checked, so the decision rests on your judgement. A
  `Compliance` package cannot be accepted this way (it can be rejected).
- **Otherwise the package is refused, naming the field.** Examples: an unknown record field, a
  stage result that is not `pass` or `not_applicable`, a `Compliance` profile, a plan that
  is not approved by a named human, `changed_paths` that have no uncommitted change in the
  working tree (the candidate was committed or discarded), or a `delivering`, `blocked`, or
  `changes-requested` status. Finish such a package with the release that wrote it, fix the
  record, or restart it with `--status-map <package id>=planned`, which restarts it as
  `planned` with its plan approval voided (the original is kept as `DELIVERY-RUN.legacy.json`).
  `--status-map` is refused for a record that is already `accepted` or `rejected`: closed
  history is never reopened.
- A 0.5.3 (schema 2) package restarts as `planned` the same way, and an approved plan's
  approval is voided in `PLAN.md` (the body is untouched) and recorded in `HISTORY.md`. A
  nested package with a `PLAN.md` and no run record is left untouched; the validator records
  its approval on `/deliver`.
- It never fabricates an approval or acceptance. Pending audit obligations are preserved;
  notes and audits in the old `ACTIVE.md` that no converted package can hold stop the
  migration instead of being dropped.
- A 0.5.3 feature-level package moves to `spec/<slug>/deliveries/<id>/`.
- Ambiguous statuses need a human mapping: `--status-map <package id or slug>=<status>`.
- Text that is not valid UTF-8, links, junctions, and paths outside the repository are
  refused.

`apply` first writes `.sdp-backup/<timestamp>/` (the originals and a journal), makes the
changes with atomic replaces, validates every migrated record, and restores everything if
anything fails. Re-running a plain `apply` on a migrated project reports nothing to do. Keep
`.sdp-backup/` until you have accepted the result; it shows up as untracked in Git, so decide
whether to commit it or ignore it. Candidate identity now includes `.sdp-backup/` (unless Git
ignores it), so a forged or edited backup file is visible to assurance. For a converted
`awaiting-acceptance` package, `apply` therefore writes the backup, the journal, and every
other change first and computes the candidate fingerprint last, then verifies the written
record against the tree and rolls back on a mismatch. Later changes to the backup make the
package stale like any other change.

### Removing copied install-script files

Only after the new package is installed and loads:

```bash
python <installed skills>/sdp-migrate/scripts/migrate.py --repo . apply \
  --remove-legacy-files --confirm-replacement-installed
```

Files are moved into the backup (nothing is deleted) and only when the old installer marker
exists, the file is not APM-managed, and its content equals a released 0.5.3 or 0.5.4 file.
Customized copies stay and are listed.

### Rolling back

- `migrate.py --repo . status` reports an interrupted migration; `apply` refuses to run until
  it is restored.
- `migrate.py --repo . restore --backup .sdp-backup/<timestamp>` returns every changed file to
  its original content and removes what the migration created. A file you edited after the
  migration is left alone and listed; move or revert it and run `restore` again. The journal
  is plain data in the repository, so `restore` never trusts it: it refuses a journal that
  names anything under `.git/`, an absolute or escaping path, or a file the migration could
  not have written (only `spec/` files, the copied files listed in the legacy manifest, and the
  installer marker qualify), and it changes nothing when it refuses. A conversion interrupted
  before its record was written is reported by `status` and restored the same way.
- Roll the package version back together with the project state. Do not resume schema 4
  records with an older package.

## What changes for users

**Breaking change: `/deliver` now runs the schema 4 engine and `sdp.orchestrator` is
removed.** `/deliver` routes to the `sdp.coordinator` agent, which follows the validator's
`next` action (the `sdp-workflows` skill). If you invoked `sdp.orchestrator` by name (for
example from a custom prompt or agent handoff), point it at `sdp.coordinator` or `/deliver`.
It no longer writes schema 3 run records. The advanced actions keep their commands:
`/deliver --profile compliance`, `resume`, `inspect`, and `reject` map to validator commands
(see [PROTOCOL.md](PROTOCOL.md#command-mapping)). `/run-workflow`, the preview name, stays as
an alias of `/deliver`. A bare `/deliver` still approves the plan you reviewed; the approval is
now recorded against that exact plan.

The other commands keep working. The legacy install scripts are removed in this line (see
[Installation](INSTALLATION.md)); the other superseded agents and prompts stay, and their
replacement remains tracked in the roadmap. Projects upgraded from 0.5.x keep working with
`sdp-init` and `sdp-migrate`.

## Manual steps for earlier layouts

### From the strict identity workflow (0.5.2 and older)

1. Back up project customizations.
2. Upgrade the SDP-managed files by hand from a pinned tag without overwriting your
   customizations (the legacy install scripts are retired; download the `v0.5.3` tag
   archive and copy its `.apm/` contents into `.github/`).
3. Update `TECH.md` with the SDP Delivery Policy.
4. Migrate active state: `current_story` becomes `current_delivery`, `status` becomes
   `feature_status`, `final_status` becomes the closest `delivery_status`.
5. Regenerate the active `PLAN.md` with the current template.
6. Start new run checkpoints with the current `DELIVERY-RUN.json` schema and keep unresolved
   security obligations in `pending_audit`.

Do not mix old plan or run semantics with new agents; a default non-overwriting install can
leave mixed versions, so upgrade deliberately. Projects that still need strict digests,
manifests, and retained stage evidence should set Compliance as their mandatory profile.

### To package-scoped state (0.5.3 to 0.5.4)

1. Move `spec/<slug>/PLAN.md` to `spec/<slug>/deliveries/<delivery-id>/PLAN.md`, with the run
   record and that delivery's history entries.
2. Move `delivery_status` and `pending_audit` from `ACTIVE.md` into the package
   `DELIVERY-RUN.json` and drop `feature_status`.
3. Optionally add `spec/ACTIVE.md` to `.gitignore` and fill the integration-branch and
   merge-hotspot lines in `TECH.md`.

`sdp-migrate` performs these moves for you and is the supported way to do them.
