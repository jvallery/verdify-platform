# The daily reviewer: inputs, outputs and what it cannot write

This is the planner's input and output contract. For control, see the control document
[`CONTROL-ARCHITECTURE.md`](../CONTROL-ARCHITECTURE.md).

Iris, the Hermes agent `verdify-hermes-iris`, is the greenhouse's daily reviewer. It is woken once a day and on
a manual request, reads the record of a day, and stores one review. It writes no climate value: the controller
decides climate alone with the band-edge law and its compiled constants
([plan](../design/climate-refactor-plan-2026-11-15.md) sections 3, 4 and 7; issues #1646, #1659, #1660, #1661).
The settings left on the host are the operator's: the house band and the drying cost limit (owner only, from the
dashboard), the operator switches, irrigation and lighting. Of the climate settings a named agent may write only the
operator switches, and Iris none.

- Prompt, with everything Iris is told about reading the record: `ingestor/review_prompt.py`
  (`REVIEW_PROMPT_VERSION`). `make planner-dry` renders it from a fixture with no database and no model call and
  checks its invariants.
- Gateway profile, tool list and identity: `deploy/k8s/components/hermes-iris/hermes-config.yaml`. It is the only
  copy; the gateway takes it at every start and keeps no notes of its own.
- Background facts about the house: [greenhouse-reference.md](greenhouse-reference.md).
- Delivery and context: `ingestor/tasks/heartbeat.py` (the `daily_review` task).
- Tools: `mcp/server.py` (`review_run`, `review_write`) and `verdify_schemas/review.py`.
- Table: `planner_review`, migration `db/migrations/313-planner-review.sql`.

---

## 1. When it runs

The ingestor's `daily_review` task runs every 60 s. Two kinds of request exist, and nothing else wakes Iris:

| Kind | Requested by | When |
|---|---|---|
| `daily` | the ingestor | at or after 07:00 America/Denver, when no `daily` row exists for yesterday; it reviews yesterday. The daily record of yesterday is final after its 00:32 refresh. One daily row per day (unique index on `review_date` where `kind = 'daily'`). |
| `manual` | MCP `review_run(review_date?)`, admin audience only | on request; the ingestor delivers it within a minute. `review_date` defaults to yesterday and may not be in the future. |

Delivery posts the run to Hermes (`POST /v1/runs`, the Iris key already mounted in the ingestor) and polls its
status and token use. A failed delivery is retried every 10 minutes, at most 6 attempts, then the row is
`failed` with `attempts_exhausted`. A delivered run with no terminal status after 60 minutes is
`hermes_run_failed`. The table is the state: a restarted ingestor carries on from it.

The `irrigation_changed` and `desired_state_changed` notifications wake the ingestor's irrigation sync and the
dispatcher, never Iris.

## 2. Inputs

The context is built in Python by `gather_review_context` in `ingestor/tasks/heartbeat.py`. Each part degrades to
"not available" on its own.

| Input | Source | Notes |
|---|---|---|
| Open items | `alert_log`, every alert nobody has closed | severity, subject, age, the days of the last seven it was open, whether a person acknowledged it, message. For missed watering and the reservoir the age is that of the trouble, because the alert can be younger. The review's first paragraph, "Needs you", takes its lines and their ages from here; an `info` alert is no item |
| Watering lines | `irrigation_ledger`, by the rules of the `irrigation_run_missed` alert | one row per enabled line: its last metered water, the days without water (for a line that never had any, since its first missed run), the misses in a row, and why the newest run was missed. One more line, only when the wall runs needed a week have differed from the runs scheduled for two weeks and nobody changed a wall schedule: both numbers, as a proposal (`verdify_schemas/watering_need.py`) |
| The reservoir | `climate`, with the range of the `reservoir_out_of_range` alert (`RESERVOIR_RANGE`, `verdify_schemas/alerts.py`) | the range and the last day whose mean was inside it |
| The daily record | `v_daily_record`, the reviewed day, the 7 days before it and their mean; `climate` and `diagnostics` for each day | served-band compliance, starts and run hours per relay, utilities (kWh, therms, water), drying figures, lost-OFF hours (plan section 10; #1668); the outdoor mean, the reservoir's pH and EC, the controller's lowest free memory since its last start and its restarts |
| The reference period | the means of the same columns over the days of `REFERENCE_PERIOD` (`ingestor/review_prompt.py`) | two fixed weeks under the present law and band. The pull request that changes the law, or that follows a change of the band, moves the two dates to the weeks after the change; the line says how many of its days are over |
| The house band in force | `crop_band_anchors`, the 16 edge anchors as the dispatcher reads them | |
| Earlier band proposals | `planner_review.band_proposal`, the newest five of the last 60 days, each value beside the one in force | the reviewer repeats none that is not in force, and names the one it contradicts |
| The law's state over the day | `system_state` `climate_law_state`: minutes with drying wanted, in all, allowed, and split by the refusal reason `dr` | "not reported" when the day has no state rows. How long drying ran is `drying_h` in the daily record |
| Forecast | `weather_forecast`, the next 72 h, one line per day (min and max temperature, min RH) | |
| Weekly plant checks | `crop_events` rows of type `weekly_check`, the newest two of each active planting: plants alive, new growth, and better, same or worse than the week before | entered on the planting's page |
| Band price list | plan section 5.7, committed text in the prompt | a proposal quotes its simulated price from it |

During the run Iris may read more through its MCP tools. The one list of them is `tools.include` in
`deploy/k8s/components/hermes-iris/hermes-config.yaml`: `alerts`, `climate`, `equipment_state`,
`irrigation_history`, `irrigation_schedule`, `irrigation_status` and `scorecard`, which the reviews of November and
December 2026 used, and `review_write`. The gateway offers nothing else: no tool of Hermes's own, such as files, code,
memory or skills.

The server's `iris` audience (`mcp/server.py`) equals that list (`tests/test_mcp_audience_auth.py`), and the server
refuses Iris every other tool. The gateway's readiness probe asks the running server's `/readyz` for the tools it
serves to Iris; while one of the list is missing, the gateway is not Ready and the probe's output names it
(`missing_server_tools`).

## 3. Outputs

### 3.1 The review

`review_write(trigger_id, summary, band_proposal?)` stores the review on the open row whose `run_id` equals
`trigger_id` (the run id from the wake-up's audit header), once. It writes no setting and no band. A second call, or
an unknown run id, answers `not_found`.

`planner_review` (migration 313), one row per request:

| Column | Meaning |
|---|---|
| `run_id` | the review's run id, unique; passed by Iris as `trigger_id` to `review_write` |
| `kind`, `review_date` | `daily` or `manual`; the America/Denver day reviewed |
| `requested_at`, `requested_by` | `ingestor` for a daily row, the MCP caller for a manual one |
| `status` | `requested`, `delivered`, `written` or `failed` |
| `attempts`, `delivered_at`, `hermes_run_id`, `gateway_status` | delivery to Hermes |
| `failure` | a fixed class only: `gateway_rejected`, `gateway_unreachable`, `hermes_run_failed`, `hermes_run_cancelled`, `completed_without_review`, `attempts_exhausted` |
| `run_finished_at`, `input_tokens`, `output_tokens`, `total_tokens` | from the Hermes run status (#1661) |
| `written_at`, `summary` | the review (1 to 4000 characters) |
| `band_proposal` | optional: `{"anchors": {"<house band anchor>": <value>, ...}, "price": "<price-list rows quoted>", "reason": "<why>"}`; the anchors are the 24 the band editor accepts (`HOUSE_PARAMS`, `verdify_schemas/band_profile.py`) |

A band proposal is a proposal only. Its anchors must be band rows within their registry range
(`verdify_schemas/review.py`). `price` is one string; a list of quoted rows is accepted and stored as one string,
one row a line. `review_write` also lays the proposal over the stored band and refuses what the band editor would refuse
to save, in the editor's words. The owner applies it in the dashboard's band editor, or does not; no tool applies
it.

## 4. What the reviewer and other agents cannot write

- **Anything but the review.** Iris changes no watering, acknowledges and resolves no alert, and records no crop or
  observation (#2199). Named agents keep the irrigation tools, with the dashboard's checks
  ([irrigation section 8.2](../design/dashboard/irrigation.md#82-mcp-tools-one-surface-for-every-agent)).
- **Climate values**, that is the band, the drying cost limit and the climate settings. No MCP tool writes one. `set_setting` is not in Iris's audience or toolset; for a named
  agent it changes only an operator switch (`AGENT_SETTABLE_PARAMS`: the occupancy inhibit and the two light
  circuits' out-of-service switches) and answers `forbidden` for every other row, the band rows and the drying cost
  limit included (`tests/test_dashboard_db_mcp_settings.py`, `tests/test_law_owner_only_settings.py`). A named agent
  still reaches the climate law in two ways: the occupancy inhibit holds back mist and fog, and `irrigation_line_set`
  decides whether the misters L04, L07 and L09 serve humidity control and for how many minutes a day.
- **The band and the drying cost limit.** Owner only (`OWNER_ONLY_PARAMS`): written only from the dashboard under
  the owner's own sign-in. The house band has no agent write tool; `band_profile` and `band_profile_preview` read it
  and evaluate a draft.
- **Plans.** Nothing writes `plan_journal`, `setpoint_plan` or `planner_trigger_ledger`, every `setpoint_plan` row is
  inactive, and no read or push treats a plan as in force. The tables stay as the record of the stored plans.

## 5. Health

`daily_review_missed` (warning, `sensor_id = 'system.daily_review'`) opens when, at or after 10:00 America/Denver,
no daily row for yesterday has `status = 'written'`. Its details carry the row's `review_date`, `status`,
`attempts` and `failure`. It resolves when the review is written, a manual review of the same day included. While
it is open, Needs you on the dashboard's Now (`/`) shows the review as failed or late.

Read the newest reviews from any kubectl host:

```bash
scripts/verdify-db.sh prod -c "SELECT kind, review_date, status, attempts, failure, written_at,
  band_proposal IS NOT NULL AS proposal, total_tokens FROM planner_review ORDER BY requested_at DESC LIMIT 7;"
```

Request a review again for a day (admin audience): MCP `review_run(review_date='YYYY-MM-DD')`, then read the row
above until it is `written`.
