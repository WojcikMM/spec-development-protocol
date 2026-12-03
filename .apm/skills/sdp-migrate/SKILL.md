---
name: sdp-migrate
description: Migrates a project from SDP 0.5.3 or 0.5.4 to the schema 4 layout, and converts an open schema 3 package, without losing approvals, history, or audit obligations. Use when upgrading an existing SDP project, when init reports earlier-installer files or legacy state, when a schema 3 run record needs converting, or when asked to restore or roll back a migration; previews first, backs up everything, and never fabricates an approval.
---

# Migrate an Existing Project

## Purpose

Move an existing project to the current record layout safely. The tool previews by default,
keeps a backup and a journal, validates its result, and restores everything if a step fails.

## Prerequisites

- The SDP package is installed (`sdp-core` is next to this skill). Python 3.9 or newer.
- A clean Git state, or a backup you trust. Commit or stash your work first.
- Supported sources are SDP 0.5.3 and 0.5.4, and open schema 3 records written by the
  earlier `/deliver`. Older layouts stop with an upgrade message.

## Procedure

1. Run `python <this skill>/scripts/migrate.py --repo <repo> preview`. Show the human the
   packages, what each becomes, warnings, and any `ambiguities` or `blockers`.
2. Resolve every ambiguity with the human. A status that cannot be determined is mapped
   explicitly: `--status-map <package id or slug>=<status>`. Never guess a status. A
   package that is carried over as `accepted` or `rejected` must already record that
   decision with a named human; otherwise the migration stops and asks. Pending audit
   obligations and notes in the old `spec/ACTIVE.md` must have a migrated package to live in;
   if they do not, the migration stops so they are not lost. Text that is not valid UTF-8 is
   refused rather than rewritten lossily.
3. With the human's go-ahead, run the same command with `apply`. It writes
   `.sdp-backup/<timestamp>/` first (the originals and a journal), makes the changes,
   validates every migrated record, and restores everything if validation fails.
4. Tell the human what changed per package:
   - an accepted or rejected schema 3 package is history and is left exactly as it is
     (`kept_as_history`); it is never rewritten, and `sdp.py inspect` still reads it;
   - an open schema 3 package in `planned` or `awaiting-acceptance` whose fields map cleanly
     is converted to schema 4 in place, with the original kept as `DELIVERY-RUN.json.bak`.
     Say what the conversion bound: the human-approved plan as it stands (it must pass the
     same gate checks as `sdp.py approve`) and, for `awaiting-acceptance`, the candidate and
     the latest passing stage results at the current working tree (read `migrated_from.notes`).
     Changes outside this package's folder and `spec/` that the record did not list make it
     refuse. The project policy is not in schema 3: pass `--profile-floor`,
     `--epic-security-policy`, and `--mandatory-stage` as for `sdp.py approve` (defaults are
     Lean, risk-based, none). When the policy or an earlier trigger requires a stage the
     carried results lack, the package returns as `changes-requested`. One awaiting package
     converts per run. The human still decides acceptance;
   - an open `awaiting-acceptance` package whose work was already committed cannot be
     converted. Only when the human has decided, record it with `--decide <package
     id>=accepted|rejected --by <human name> [--feedback <text>]`; never infer the decision or
     the name. The result is a terminal record whose evidence is marked unverifiable;
   - an open package that does not map cleanly is refused, naming the field. The choices are
     to finish it with the release that wrote it, fix the record, or restart it with
     `--status-map <package id>=planned`; a restart voids its plan approval, so it must be
     approved again. `--status-map` is refused for an accepted or rejected record.
5. Optional cleanup of copied files: add `--remove-legacy-files
   --confirm-replacement-installed` only after the human confirms the SDP package is
   installed and loads. Only files whose content matches a released file exactly, in a
   project with the old installer's `.github/sdp-version` marker, are moved into the backup.
   Customized copies and APM-managed files are kept.

## Rollback and recovery

- `migrate.py --repo <repo> restore --backup .sdp-backup/<timestamp>` returns every changed
  file to its original content and removes what the migration created. It leaves alone any
  file you changed after migrating and tells you which; move or revert those files and run
  `restore` again to finish. The journal is untrusted data: `restore` refuses, writing
  nothing, a journal that names `.git/`, an absolute or escaping path, or a file the
  migration does not write.
- `migrate.py --repo <repo> status` reports an interrupted migration. Apply refuses to run
  until it is restored. Roll back the package version together with the project state; do
  not resume schema 4 records with an older version.

## What it never does

- Fabricate or carry over an approval or acceptance it cannot verify. Accepted and rejected
  packages keep their recorded human decision; a restarted package restarts as `planned`.
- Rewrite an accepted or rejected schema 3 record, or reopen one with `--status-map`.
- Infer a human decision: `--decide` needs the human's explicit decision and name.
- Trust a journal: `restore` refuses any path the migration could not have written.
- Delete anything: removed files move into the backup.
- Edit product code, `TECH.md`, or shared specs (`PRD.md`, `BACKLOG.md`, `EPIC-*.md`,
  `DESIGN.md`).
- Follow links or junctions out of the repository, or contact the network.

## Quality Bar

- A preview and an apply agree, and a second run reports nothing to do.
- The original run record of each converted or restarted package is preserved
  (`DELIVERY-RUN.json.bak` for a conversion, `DELIVERY-RUN.legacy.json` for a restart or a
  0.5.3 move).
- Pending audit obligations survive.
