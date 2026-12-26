# Ingestor source spool (#382)

The ingestor writes what it accepts to SQLite queues on the claim `verdify-ingestor-state` (mounted at
`/srv/verdify/state`) before it counts as accepted, and removes a record only when PostgreSQL has it. So a restart, a
move to another node or a database outage loses no accepted record. All four queues are in use: equipment, climate,
observational and history. The Deployment sets `VERDIFY_SOURCE_SPOOL_ENABLED`, `VERDIFY_CLIMATE_EVENT_SPOOL_ENABLED` and
`VERDIFY_OBSERVATION_SPOOL_ENABLED` to `1`.

### A repeat is recognized for 35 days

PostgreSQL remembers the UUID of every record that the ingestor sends, in four tables: `climate_source_events`,
`observational_source_events`, `equipment_counter_samples` and `equipment_state_source_receipts`. A record that comes a
second time is therefore stored once. Since migration 342 these ledgers keep 35 days, counted from the moment when the
database accepted the record, and a daily job in the database deletes the older rows.

A repeat normally comes seconds after the first try, or when an outage ends. So one rule is left for a queue that was
parked, or put back from a backup: do not let the ingestor drain records that are more than 35 days old. The database
may have stored them and forgotten their UUIDs, and would store them a second time. First compare them by time and value
with the table they belong to.

### Periodic backlog signal

The ingestor emits `ingestor_spool_health {JSON}` every 60 seconds for each
initialized enabled queue, independent of new acceptance or successful draining.
Fields are `queue` (`equipment`, `climate`, `observational`), `format`, `rows`,
`payload_bytes`, `disk_bytes` (SQLite plus rollback journal), `free_bytes`,
`max_rows`, `max_payload_bytes`, `utilization`, `backlog_high`,
`oldest_source_age_seconds`, `backlog_stale` and `disk_headroom_low`.
The high threshold is 80% of either configured queue limit; stale means an
original source timestamp at least 300 seconds old. Source age is not local
enqueue residence time: format 1 does not record that clock. Missing clocks stay
null. Drained queues report zero rows/utilization, null age and false stale/high
flags. Headroom warns below twice that queue's payload cap, allowing for journal
overhead without claiming another write must succeed. Metadata failure emits
`ingestor_spool_health_failed queue=<name> reason=<exception-class>` and does not
drop work or stop the writer. No event payload/UUID or credential is logged.

Shared alert rules and routing belong in monitoring-stack. Verify warning and
clear states from actual Loki ingestion; source logs alone are not deployed alert
acceptance. Suggested sustained-warning duration is 3 minutes for high/stale/low
headroom and a separate failed-report signal.

### Executable component fault qualification

Run `python scripts/qualify-ingestor-spool.py --directory <new-owned-directory>`
using the release Python and actual filesystem. It refuses an existing directory
and never imports the device client or connects to PostgreSQL, ESP32, HA or a
model. Three named component queues each accept 1,000 immutable records, exit
abruptly, reopen and verify timestamp/generation/FIFO/digest, die in an
uncommitted acknowledgement transaction, recover the actual hot journal,
encounter SQLite page-limit `SQLITE_FULL`, preserve all accepted work, refuse
format 999 and recover a consistent v1 SQLite backup. It reports enqueue,
reopen/decode and local acknowledgement timings plus capacity/disk metadata.
Page-limit exhaustion is a real SQLite full error, not exhaustion of the shared
physical filesystem. This measurement does not prove PostgreSQL replay or
Longhorn physical-node recovery.

### Coordinated real-environment qualification plan

Whoever runs this merges the exact source before promotion; it waits for nobody's approval. Do not run
these stages concurrently with production writer or migration changes.

1. Preserve production UID/node/digest, enabled limits, exact accepted queue
   identities/lineage and a consistent SQLite backup. Use SQLite backup or a
   quiescent archive including journals, never a racing raw database copy.
2. Run the existing climate and observational insert-only SQL fixtures on a
   disposable restore of the current schema, never production. Join actual
   PostgreSQL immutable UUID/hash, duplicate rejection, source-time confirmation
   and ordinary-login capability results with the source tests; a fake pool is
   not this database acceptance proof. Preserve all failed receipts.
3. On a separate owned retained claim of the same declared Longhorn class, run
   the exact ingestor image in a file/queue-only process (no ingestor entrypoint,
   no ESP32/HA/MQTT credentials or egress). Record accepted IDs/hash before an
   abrupt process kill and before replacing the Pod onto a different eligible
   worker. Verify the same PV/claim, accepted digest and FIFO after reattachment.
   Join replay to the disposable database through real source APIs, measure
   unknown-commit retries and backlog/recovery/clear times. Keep synthetic
   qualification rows separate from live product data.
4. A process crash plus cross-node reattachment proves that declared process/
   relocation boundary. It does not simulate hard loss of a physical host,
   unfenced dual attachment or power loss. Physical-node outage is not performed
   by this source lane; record its limitation explicitly. Never start a second
   device consumer. An actual NFS or node-recovery change is a task
   for the repository that owns the storage or the nodes.
5. Perform the bounded sole-writer Recreate at exact promoted digest,
   preserving accepted queue work and measuring actual replay counts/gaps. Prove
   exactly one controller connection, fresh telemetry, unchanged old source
   lineage and no replay-derived current confirmation. Verify Argo full sync
   without pruning, five-minute validation-error observation and alert clear.
6. Format stays 1 and existing readers remain compatible; no schema migration or
   automatic conversion is added. Retain the DB ledgers (35 days, see above) and
   queue backups across rollback. Incompatible future formats fail closed; parking them
   preserves data but does not complete recovery acceptance.

## Buffer inventory

| Buffer | Where it waits |
|---|---|
| Raw climate readings of the current minute | Memory, until the minute's aggregate is accepted |
| Accepted climate aggregates | Climate queue, each with its own UUID. Migration 265 records the UUID with the row, so a repeat is stored once |
| Raw equipment counters, direct state snapshots | Equipment queue, the original sample |
| Equipment state callbacks | Equipment queue, replaced by the sealed receipt in one transaction |
| Sealed equipment receipts | Equipment queue |
| State transitions, override starts, setpoint changes the controller reported, its log, diagnostics snapshots | Observational queue |
| Power samples, the controller's decision each minute, the reservoir probe | The database at once; the history queue only during an outage |
| cfg readbacks | Memory, for the present connection. They are never replayed as a fresh confirmation |

An older `spool/climate.jsonl` has no UUIDs. If one with content is found, the ingestor refuses to start: keep the file
and never convert it by hand.

## Equipment source acceptance and replay

`VERDIFY_SOURCE_SPOOL_ENABLED=1` requires the dedicated equipment collector login
before device-loop startup. Without the flag, there is no filesystem change.
The queue is `/srv/verdify/state/spool/equipment-source-v1.sqlite`, format version
1. SQLite uses rollback journaling and `synchronous=FULL`; initial directory
entries are fsynced. Unsupported versions or corrupt records fail restoration
before the device loop. Do not delete or rename a failed queue.

An accepted counter, callback, snapshot or receipt is committed locally before
it enters the memory queue. Original UUID, observed timestamps, runtime instance,
transport generation, reset epoch and firmware remain unchanged. Callback sealing
replaces its event records with the receipt in one local transaction. Capacity
failure rolls that transaction back and keeps the original events.

Replay uses the existing dedicated, insert-only UUID-idempotent PostgreSQL
functions. The DB transaction commits before local acknowledgement. Cancellation,
DB failure or local acknowledgement failure retains the batch; an unknown DB
commit replays the same UUID and exact payload. Newer callbacks append behind the
original batch. Accepted durable rows are not discarded to fit retry buffers.

Restoration marks a new sticky source gap beyond any restored receipt's gap
version. Old runtime/generation receipts cannot set the current source freshness
watermark. The spool has no setters and never supplies cfg confirmation, current
readback freshness or component physical qualification.

## Capacity, backlog and recovery

Default limits are 30,000 total records and 128 MiB of serialized payload across
all four record kinds. Existing individual memory limits still reject new work
when full. No oldest-row eviction occurs in this queue. The 2 GiB claim includes
SQLite high-water pages, rollback journals and existing state/log files; disk
exhaustion rejects new acceptance and marks a source continuity gap while retaining
already accepted rows. Keep substantial free space beyond the payload limit.

At 80% of either queue limit, the ingestor logs a backlog warning at most once
per minute. Acceptance failure logs an error and a sticky source gap. Production
alert routing and actual Longhorn outage/reschedule recovery measurements remain
unverified; log warnings are not a deployed alert rule.

Focused tests cover abrupt process exit, atomic sealing failure, unknown DB
commit/local acknowledgement failure, DB outage, cancellation, full queue,
SQLite `SQLITE_FULL`, old generation retention, and no invented fresh receipt.

## Going back to an older ingestor

Prefer a compatible fix forward. If you must go back:

- An older image does not understand a queue that is newer than itself. Look at `ingestor_spool_health` first, and go back
  only when the queues that the older image does not know are empty. Otherwise the accepted rows stay parked in the file.
- Do not switch a queue off while it holds rows, and do not delete, rename or empty a queue file or its journal.
- Keep the claim `verdify-ingestor-state` mounted. With an `emptyDir` in its place, every new pod loses what it held.
- Do not remove rows from the UUID ledgers in the database. Only the daily job of migration 342 does that.
- A replay is never a new observation of the device.

## Observational queue

`observational-events-v1.sqlite` is on the same retained state PVC. With `VERDIFY_OBSERVATION_SPOOL_ENABLED=1`, validated system-state
transitions, firmware override starts, non-band ESP32-observed setpoint changes,
and ESP32 log callbacks are committed before their corresponding accepted cache
change. A state transition and its derived override starts commit together.
Diagnostics has a separate periodic acceptance boundary: the validated snapshot
is frozen at its original snapshot time before any database await. Raw diagnostic
callbacks remain a latest-value cache, not a claim to preserve every callback.

Every accepted observation carries its original UUID, observation/snapshot time,
process runtime identity and transport generation. FIFO replay calls only the
private insert-only `fn_record_observational_source_event` API. PostgreSQL commits
before local acknowledgement; an unknown commit retries that same UUID and
immutable payload. Distinct UUIDs at the same timestamp remain distinct. Integer
JSON input is normalized only for typed insertion, rejecting fractions, boolean
or string numeric input and out-of-range values. Immutable evidence is unchanged.

A historical ESP32-observed setpoint row retains `confirmed_at=source_ts` and
`delivery_status='observed'`; replay never runs the cfg-readback confirmation
UPDATE, changes current caches, sends a setpoint, or supplies current connection
freshness. C1 and equipment native callback identities are distinct source
contracts. A diagnostics snapshot is an observation of the cache at acceptance,
not a new native device callback. Existing bus/Loki emissions remain best effort;
unknown-commit replay does not duplicate them or promise subscriber delivery.

Defaults are 30,000 rows and 128MiB encoded payload for this queue, configurable
with `OBSERVATION_SPOOL_MAX_ROWS` and `OBSERVATION_SPOOL_MAX_BYTES`. Related-event
acceptance is atomic even if the final row exceeds capacity. New acceptance is
rejected on capacity or fsync failure, existing accepted rows are preserved, and
the callback cache does not advance. Payload limits exclude SQLite high-water
pages, journals and other state files. Warnings at 80% are limited to once per
minute; acceptance failures are explicitly logged. These logs do not prove
production backlog alert routing, which belongs in the monitoring lane.

Startup refuses the enabled gate if the insert-only API of migration 267 is absent.

Rollback preserves this SQLite database, journals and the immutable PostgreSQL
UUID ledger. An older image cannot drain this format; park incompatible accepted
work without deleting it or inventing a replay identity. Focused local crash,
DB failure/cancellation, unknown-commit, full-disk and no-fresh-confirmation tests
are source checks. A retained-PVC Recreate and production climate replay receipt
do not substitute for measured physical node-loss, database-outage, full-disk and
recovery-time drills across every enabled queue.

Diagnostic durable snapshots include only fields received by the current native
ESPHome subscription within the diagnostics cadence (60 seconds). The source
retains each field's callback timestamp and transport generation, excludes
unfenced, old-generation, and stale cached fields, and uses the latest included
callback time as the snapshot timestamp. An unchanged native observation set is
not accepted again. Reconnects and flush retries cannot relabel old fields as
current observations. Snapshot retry preserves its accepted UUID/time/generation.

## Rows that wait only during an outage

`history-v1.sqlite` holds three kinds of rows that nobody can read again from their source: power samples, the
controller's decision once a minute, and the readings of the reservoir probe. They go to the database at once and wait
on disk only while it cannot take them. It is on with `VERDIFY_SOURCE_SPOOL_ENABLED=1` and has room for two days. The
rows are stored under their own time after the climate queue is empty. `ingestor_spool_health` reports it as `history`,
which is normally 0 rows. An ingestor from before this queue does not read the file: go back only when it is empty.
A probe reading taken while climate rows still wait can land on a minute up to five minutes old, and the next reading
can replace it there.
