# Backup artifact metrics

The operator API's `/metrics` exposes observations from two independent,
15-minute, read-only Jobs. The dump reader mounts only the dump volume; the base
backup reader lists the object archive. Neither creates a backup or connects to
the database. A mount failure cannot prevent the other reader from running, and
neither mount is part of the operator API's readiness.

## Contract

All series have `artifact="dump"` or `artifact="base-backup"`. These are gauges:

| Metric | Meaning |
|---|---|
| `verdify_backup_artifact_timestamp_seconds` | Unix seconds: dump file modification time, or the completed base backup's `backup.info` object modification time. Never observation time. |
| `verdify_backup_artifact_size_bytes` | Dump file bytes, or sum of stored compressed data/tablespace archive bytes. Zero if any base archive constituent is empty. |
| `verdify_backup_observation_timestamp_seconds` | Unix seconds when the reader started this observation. |
| `verdify_backup_observation_status` | Value 1 with the additional `status` label described below. |

Exactly one status per artifact is emitted: `ok` (metadata readable, including a
zero-byte artifact), `missing` (no completed artifact), `unreadable` (read failed,
incomplete published pair, or a bound exceeded), `stale` (receipt older than one
hour), or `unavailable` (receipt absent or invalid). Artifact timestamp and size
are emitted **only** for `ok`; an old healthy receipt cannot remain healthy
indefinitely. Observation timestamp is emitted for any valid receipt, including
stale and failed observations. If `/metrics` itself is unreachable all series are
absent. Consumers must cover non-`ok` and absent status as well as artifact age
(`time() - timestamp`) and zero size. Job completion alone says nothing about
artifact age or usability.

The dump reader selects the newest timestamp-named published manifest, checks
that it and the roles file are nonempty/readable, and opens the associated dump.
Partial files are ignored. The base reader selects the newest `DONE` backup,
requires its main data archive and reads metadata for every compressed archive.
These checks establish metadata presence and size, **not** checksum integrity or
restorability; the restore drills remain responsible for those.

## Bounds and receipt ownership

Each reader has a 90-second observation deadline and a 180-second Job deadline,
no Job retries, and no concurrent run. It reads at most 4,096 directory entries, one
non-paginated response (at most 1,000 keys) per object listing, 64 backup prefixes, and 64 KiB per
`backup.info`. Object requests have five-second connect/read timeouts and at most
two attempts. Backup payloads are never downloaded or hashed. An oversized
catalog fails closed instead of silently selecting an older subset.

The reader patches `data.receipt.json` in its fixed ConfigMap. Git declares only
the ConfigMap identity, leaving its runtime data unowned by apply. Its namespaced
Role permits only patching the two receipt names. The operator API mounts these
as optional, local files, reads at most 4 KiB each per scrape, and needs no new
network client. Failure to publish leaves the old receipt, which becomes stale;
the generic Job failure signal remains independent.

Publication retries transport failures at most four times, with ten-second
request timeouts and two-second gaps (46 seconds total). This covers a new pod's
network-policy startup delay. Every attempt patches the identical receipt, so
neither artifact time nor observation time is advanced by a retry. HTTP 429 and
5xx responses also retry; other HTTP rejections (including authorization failures)
and TLS errors fail immediately. Attempt timestamps and sanitized failure causes
are logged without endpoints or authorization values.

The environment must admit the observer pods to the exact Kubernetes API
endpoints for receipt publication. Do not grant general HTTPS egress to these
readers. A failed observer Job can also make the Application Degraded because
CronJob health reflects the latest run; inspect that run before blaming a sync.

Keep `data` absent from the Git receipt manifests and retain client-side
three-way apply. Adding even an empty `data`, or enabling replacement/server-side
apply, requires an explicit runtime field-ownership design first.

Delivery includes checking that a subsequent Argo comparison stays Synced and
does not erase runtime receipt data. Rollback is a revert and the usual release;
no backup artifact or retention policy is changed.
