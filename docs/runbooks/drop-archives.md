# Drop archives

A migration that drops a table, view, materialized view, function or role cannot be rolled back: the objects come
back only from the archive written before the drop. Every drop migration therefore ships with a checksummed archive
of exactly the objects it drops, and this file records each one. Archives are kept for two years (the Verdify
owner's decision 18) and are never pruned, overwritten or deleted.

`scripts/check-drop-archives.py` (in `ci / validate`, tested by `tests/test_check_drop_archives.py`) fails a
migration numbered 323 or later that drops one of those objects unless the table below has rows whose first column
is its number, which carry their manifest digests, and whose Objects column names every object the migration drops,
each in backticks (`` `public.t1` ``, `` `public.fn(uuid)` ``). A view or function that the same migration creates
again, and an object the same migration created first, is not a drop.

## The record

| Migration | Objects | Archive directory on `verdify-db-dumps` | `MANIFEST.sha256` SHA-256 | Written (UTC) | Issue |
|---|---|---|---|---|---|
| 316 | 48 tables (3 hypertables), 11 views, 113 functions, 13 roles: the experiment platform, the digital twin, the shadow planner | `archive/phase4-drops-316-20261117-a2` | `6f662f7ca704f3767db9f448b8b4c92650cf1950f433f876127ceb1db010b596` | 2026-11-17 03:28, by hand ([restore](phase4-drop-316-restore.md)) | #1735 |
| vp1750 | `public.planner_inference_runs` (165 rows), `public.v_planner_inference_runs` | `archive/phase4-drops-vp1750-20261130` | `58469eeacfb7903495dca6e6c7be6693baa563f3105483da1d987c9c1c767fe2` | 2026-11-30 20:51, Job `verdify-drop-archive-vp1750` | #1700; dropped by #1752 |
| 336 | `public.slack_alert_runbooks` (13 rows); views `public.v_relay_stuck`, `public.v_iris_planning_context`, `public.v_plan_comparison`, `public.v_runtime_setpoint_plan_write`, `verdify_ha_backfill_runtime.climate`, `verdify_ha_backfill_runtime.diagnostics`, `verdify_ha_backfill_runtime.energy`, `verdify_ha_backfill_runtime.equipment_state`, `verdify_ha_backfill_runtime.setpoint_snapshot`, `verdify_ha_backfill_runtime.system_state`; functions `public.refresh_relay_stuck(integer, jsonb)`, `public.refresh_climate_merged(integer, jsonb)`, `public.fn_operational_health()`, `verdify_ha_backfill_runtime.fn_insert_climate()`, `verdify_ha_backfill_runtime.fn_insert_diagnostics()`, `verdify_ha_backfill_runtime.fn_insert_energy()`, `verdify_ha_backfill_runtime.fn_insert_equipment_state()`, `verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot()`, `verdify_ha_backfill_runtime.fn_insert_system_state()`, `verdify_writer_watchdog_runtime.fn_attest_login()`, `verdify_writer_watchdog_runtime.fn_sweep(text, bigint)`; roles `verdify_writer_watchdog_runtime`, `verdify_writer_watchdog_runtime_login`, `verdify_ha_backfill_runtime`, `verdify_ha_backfill_runtime_login` | `archive/phase4-drops-336-20261223` | `8bbfe1d4efc4fbdae3585a64cb88bcea9c2cfe28a807c5aea5b794bbdce4043e` | 2026-12-23 11:22, Job `verdify-drop-archive-336` | #2118, #2187, #2279 |

An archive written before its drop migration has a number carries the label `vp<issue>` in the first column. The pull
request that adds the migration changes that cell to the migration number, and adds its own row, with its own archive,
for every other object the migration drops. One number may have several rows; together their Objects columns must name
every object the migration drops, and each row names only the objects its own archive holds.

## Writing an archive

The archive is written by a one-shot Job from the template `deploy/k8s/components/db-backup/drop-archive-job.yaml`
(not part of the render, so Argo CD never syncs it). `scripts/archive-drop-group.sh render` fills in the drop group
and inlines the script; inside the pod the same script writes `archive/phase4-drops-<label>-<UTC date>/` (with `-a2`,
`-a3` when that name exists) in the layout of the 316 archive:

- `tables.dump` (`pg_dump -Fc`: schema, data, owners and grants), `hypertable-<table>.csv.gz` for each hypertable's
  chunk data, `views.sql` (schema-only), `functions.sql` (`pg_get_functiondef`, then the owner and ACL as a comment
  line), `roles.sql` (the named roles from `pg_dumpall --roles-only`, without passwords);
- `counts.tsv` (`count(*)` per table), `expected-counts.tsv` when counts were given, and the input lists
  `tables.txt`, `hypertables.txt`, `views.txt`, `functions.txt`, `roles.txt`;
- `MANIFEST.sha256`, the SHA-256 of every other file, written last.

Everything is read inside one exported `REPEATABLE READ READ ONLY` snapshot, with every session forced to
`default_transaction_read_only=on`. Before it publishes, the Job checks that the archive holds as many rows of each
table as the snapshot has (and the expected counts, when given), that every view and function is defined, and that
`sha256sum -c MANIFEST.sha256` passes. It builds the directory under a hidden name, so neither a reader nor the
off-site copy sees a partial archive, and a failed run leaves nothing behind.

Archive a table after its last writer has stopped, so the copy is final. Then, from a checkout of `main`:

```bash
scripts/archive-drop-group.sh render --label <migration number or vp<issue>> \
    --tables 'public.t1;public.t2' --views 'public.v1' \
    --functions 'public.fn(uuid, text)' --roles 'some_role' \
    --expected-counts 'public.t1=165' | kubectl create -f -
kubectl -n verdify-prod wait --for=condition=complete job/verdify-drop-archive-<label> --timeout=30m
kubectl -n verdify-prod logs job/verdify-drop-archive-<label>
```

Lists are separated by `;`; functions carry their argument types as in `DROP FUNCTION`. The log must show every file
`OK`, a `rows <table> snapshot=N archived=N` line per table, and the final `MANIFEST.sha256 sha256 <digest>` line.
Put that digest in the table above, with every archived object named in the Objects column, in the drop
migration's pull request. The Job and its log are kept seven days.

The maintainer's daily off-site copy picks up everything under `archive/` and never removes it. Merge the drop
migration only after that copy reports the archive with the same manifest.

To restore, follow [`phase4-drop-316-restore.md`](phase4-drop-316-restore.md) with the archive's own directory and
manifest digest: verify the manifest first, then restore into a scratch database.
