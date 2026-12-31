# Alerts

What rings the owner's phone, what only shows on the dashboard, and what nobody is told. The checks in the code decide; this page is the map to them.

## How an alert travels

1. Every five minutes the ingestor checks the readings (`ingestor/tasks/alerts.py` and `coverage_alerts.py`). It keeps one row for each problem in `alert_log` and closes the row when the problem is over.
2. A **critical** row rings. The operator API counts the open rows that nobody has acknowledged in the metric `verdify_alert_open`, and a rule outside this repository sends a message for each alert type that has been open for two minutes.
3. A **warning** or an **info** row never rings. It is on [Activity](https://dashboard.verdify.ai/activity).
4. An acknowledged row is quiet. It opens again when the problem becomes critical, or when a watering line misses one more run.

No service here sends a message to a person by itself. The one exception is the lab's contact form, which mails the visitor's message to the owner.

## What rings

| Alert | When | Type |
|---|---|---|
| The house is dangerously cold or hot | average under 40 °F or over 100 °F | `temp_safety` |
| [The house is cold](../runbooks/house-is-cold.md) | average under 55 °F for 15 minutes | `house_cold` |
| The controller has no valid indoor reading | 2 minutes | `sensor_fault` |
| Every wall probe is silent, only the one in the controller's case reports | 10 minutes | `case_sensor_only` |
| A relay chip does not answer, so heaters, fans, vent and fogger or watering valves cannot be switched | next check after 30 seconds of it | `relay_chip_down` |
| No outdoor reading, and wall probes are missing too | 10 minutes | `outdoor_none_indoor_degraded` |
| Water flows with every valve closed | next check | `leak_detected` |
| A valve opened outside the watering program | next check | `irrigation_fence_breach` |
| The plants missed their water | second missed run in a row of a line with a schedule | `irrigation_run_missed` |
| The soil of a planted zone is too dry | under its wilt line for 2 hours | `soil_dryout` |
| The hydroponic reservoir harms the plants | pH under 5.0 or over 7.5, or EC over 3,000 µS/cm, while a hydroponic planting is registered | `reservoir_out_of_range` |
| A setting does not reach the controller | 45 minutes, or 15 minutes for a setting that is sent and not confirmed | `setpoint_delivery_stuck`, `setpoint_unconfirmed` |
| The controller's clock is wrong | 2 minutes off, or not confirmed for 30 minutes | `clock_unconfirmed` |
| The controller restarts by itself | third restart reported within an hour | `esp32_reboot` |
| The controller is short of memory | its own critical flag | `heap_pressure_critical` |
| The lamps' light limits differ from the values held on the dashboard, or else from the policy | next check | `lighting_cfg_threshold_drift` |
| The daily reviewer wrote a climate value | next check | `reviewer_wrote_climate` |

Rules outside this repository watch the services and ring by themselves: [the controller out of contact](../runbooks/controller-is-dead.md), crashed or without valid wall probes; more or fewer than one connection to it; the database down; its backup older than 26 hours; the controller's free memory under 10 KiB in every one-minute low of the last two minutes (`VerdifyControllerHeapMinuteCritical`); a public site down; and the alert path itself blind.

One of them watches the heat, since 23 December 2026: the gas furnace has been switched on for 15 minutes, the house is under 60 °F, and it is at least 1 °F colder than 10 minutes ago. It rings before `house_cold`, and the first steps are on the page [The house is cold](../runbooks/house-is-cold.md). When the electric heater alone fails, nothing rings, because the furnace is strong enough without it. On a mild day the electric heater can hide a furnace without a flame. So the dashboard also warns when the furnace was on for a whole hour above 25 °F outdoors (`furnace_saturated`).

## What nobody is told

- **A lamp that stays dark while its switch is on.** The lamps have no power meter, and the light meter in the house hardly sees them: after dark all of them together add about 1 micromole there. When a lamp's switch does not follow the controller, or no reading of it has come for 3 hours, the dashboard warns (`lamps_not_following`). When Home Assistant refuses the sign-in, it warns at once (`home_assistant_refused`).
- **A vent that does not move.** Nothing reports its position.
- **A light meter in the house that sticks at 0.** The lamps then stay on through their hours, for about $10 more a month in December and about $40 in June (calculated). A silent meter is reported (`sensor_offline`), and the lamps go by the weather station on the roof.
- **Plants that do badly.** The sensors measure the air, the water and the soil, not the leaves.

## Periodic ingestor task health

The operator API's existing `/metrics` exposes
`verdify_ingestor_task_last_success_timestamp_seconds{task}` for every name in
`verdify_schemas/ingestor_tasks.py`. The ingestor publishes the timestamps in
its once-per-minute `ingestor_counters` row. Compute age with `time() - metric`:
scraping or rereading the row never advances a task's timestamp. Zero means
never succeeded in this process, missing/invalid evidence, a failed metrics
read, or a metrics cache older than 180 seconds. Monitor the existing counters
age and state-group refresh health as well as task ages.

A successful pass means its scheduled work completed without an execution
failure; it does not prove source quality, device readback, or a written daily
review. Disabled optional work and a review that is not due can complete a
pass. Those outcomes retain their existing source-quality and delivery checks.
Partial execution failures leave the last success unchanged while independent
checks continue. The fixed task vocabulary also gives the cadence and execution
budget; allow the 60-second publication and 60-second metrics refresh cadences
when setting age thresholds. Hourly/daily tasks need thresholds appropriate to
their cadence.

Both ingestor pools use a 30-second command timeout and client TCP keepalive
(30 seconds idle, three probes 10 seconds apart, 60-second user timeout).
The locked asyncpg version permits up to another 30 seconds to cancel a query,
then discards an unresponsive connection. Tasks retain their individual total
budgets, including 300 seconds for reconnect dispatch, 600 for the three-day
summary refresh, 180 for the review, 150 for irrigation transactions, 270 for
the hydro reader and 2100 for forecast retries. The slow runtime-view fallback
in `_equipment_runtime_day` gets 90 seconds (normally about 40); its callers
are `grow_light_daily` and `daily_summary_live`. Materialized-view refreshes run
in the separate refresh job and do not use these pools. Cancellation does not
confirm a device write: the single-writer queue, lease and readback rules still
decide its outcome.

## To change an alert

- The condition and the severity are in the check's own code, with a test beside it: `tests/test_coverage_alerts*.py` for the rules, `tests/test_dashboard_db_*alerts*.py` for the queries.
- A new type or a new `rule` needs its name in `verdify_schemas/alerts.py`. An alert that does not fit the model is stored as `alert_validation_failed` with the same severity, so a critical one still rings, without its own words.
- Its words for the dashboard and what to do first are in `dashboard/app/lib/words.ts` (`ALERT_TYPE`, `ALERT_ABOUT` and `ALERT_STEPS`). An alert that rings the phone always has first steps; a test compares them with the table above.
- A new critical alert rings as soon as it is live. Its words on the phone are kept with the rule outside this repository; without them the phone shows the type's name.
