# Shelly Modbus attempt event, version 1

The ingestor emits `shelly_modbus_attempt ` followed by one JSON object through
the `ingestor.shelly` logger. Select that marker in the ingestor's existing logs,
then parse the suffix as JSON. The older `shelly_source_sample` line is unchanged.
The event is emitted in the existing read worker immediately after each attempt
ends, before returning to history or database work. No additional connection,
retry, listener or change to the 300-second schedule is involved.

| Field | JSON type | Meaning |
| --- | --- | --- |
| `event` | string | Always `shelly_modbus_attempt` |
| `schema_version` | integer | `1`; independent of measurement revision |
| `measurement_revision` | string | `shelly_modbus_source_v2` |
| `reader` | string | `VERDIFY_SHELLY_READER_ID`, or runtime `POD_NAMESPACE` plus `/verdify-ingestor`; missing namespace becomes `unknown` |
| `reader_instance` | string or null | Runtime `POD_NAME`, falling back to `HOSTNAME` |
| `reader_epoch` | string | Random process UUID; changes on every process start |
| `reader_started_at` | string | UTC ISO 8601 process-module initialization time |
| `attempt_sequence` | integer | Increasing from 1 in each epoch, assigned before I/O |
| `target` | string or null | Host argument actually passed to the read; null/empty when unconfigured |
| `port` | integer | Port argument actually passed to the read (currently 502) |
| `peer_address` | string or null | Connected socket's peer on a completed register read; null when unavailable |
| `identity_validated` | boolean | Whether the returned identity matched the configured meter check; false also means not checked |
| `observed_at` | string | Original UTC ISO 8601 observation time at read completion/failure, also used for the history sample |
| `ch0_source_ts`, `ch1_source_ts` | string or null | Original UTC ISO 8601 meter clocks, never renewed on re-read or replay |
| `ch0_quality`, `ch1_quality` | string | Existing quality: `ok`, `stale`, `future`, `invalid`, `nonfinite`, or `unavailable` |
| `failure_class` | string or null | Null when both qualities are `ok` with matching identity; otherwise one of the categories below |

Failure categories are `unconfigured`, `timeout`, `refused`, `unreachable`,
`name_resolution`, `transport`, `bad_response`, `wrong_identity`, `quality` and
`internal`. No exception text or raw device identity is included. Unexpected
exceptions emit `internal` before propagating to the existing scheduler. Expected
read failures still produce an unavailable history sample. A successful socket
read with bad quality preserves both original source clocks where decodable.

## Consumer rules

Validate the schema, expected reader/target/port, observation time and **both**
channel qualities and clocks. Producer `ok` allows clocks up to 2 seconds ahead
of observation (`MAX_LEAD_SECONDS`); it does not imply a strict nonfuture clock.
A consumer requiring nonfuture clocks must compare them itself. Source age is
measured from the older original channel clock, never from log ingestion or
scrape time. Persistence failure does not stop this event, but the existing
producer's retrograde-clock watermark still advances only after persistence.

Within an epoch, retain the greatest attempt sequence, regardless of log arrival
order. Across epochs, use increasing `reader_started_at`, with the UUID identifying
each epoch: a late result from an older epoch must not replace a newer failure.
Do not order UUIDs. Equal start times with different UUIDs, regressed process
clocks, conflicting instances or missing identity metadata are **unknown**, not
proof of success. Cross-restart chronological order requires trustworthy UTC;
the event provides no durable generation counter. Use workload lifecycle/log
metadata to reject superseded instances and fail closed on ambiguous epochs.

A latest failure invalidates earlier success. Missing startup results, missing
events, malformed results and stale results mean **unknown**, never continued
last-good success. Log emission is best effort so that a broken log handler
cannot stop energy collection. Abrupt process termination or logging failure
can lose an event. Cancellation of an already-running read's async waiter does
not suppress its eventual event; executor work cancelled before I/O starts made
no attempt. Event replay must not renew any clock or overwrite a newer result.
