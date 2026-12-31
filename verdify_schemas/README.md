# verdify_schemas

Shared Pydantic v2 models. The database is the source of truth; this package
is the typed contract every other layer uses when it reads from, writes to,
or passes data alongside the DB.

## Why this exists

Before Sprint 20/21 the project had ~40 ad-hoc data shapes drifting across
layers:

- Ingestor INSERTs built dicts by hand; a typo in a column name landed
  silently as `None` in the row.
- MCP tools took free-form JSON strings and parsed them with `.get()`; the
  planner could omit required fields and the tool wrote partial rows.
- `api/main.py` had 4 local Pydantic models; none of them were shared with
  the MCP server or the ingestor.
- Open-Meteo's 27 parallel hourly arrays were zipped by index with no length
  check.

One schema package ends all of that. Every shape lives here; every layer
validates at its boundary; drift is caught by CI.

## What's inside

| File | Purpose | Layers that use it |
|---|---|---|
| `tunables.py` | Canonical set of dispatcher-emitted parameters + `TunableParameter` validator | the ingestor dispatcher and band anchors, schema tests |
| `plan.py` | `Plan`, `PlanTransition`, `PlanHypothesisStructured`, `PlanJournalRow` | `audit-climate-intent-contract.py`, schema tests |
| `setpoint.py` | `SetpointChange`, `SetpointPlanRow`, `SetpointSnapshot`, `SetpointClamp` | ingestor confirmation loop, dispatcher audit |
| `telemetry.py` | `ClimateRow`, `Diagnostics`, `EquipmentStateEvent`, `EnergySample`, `SystemStateRow`, `OverrideEvent` | ingestor write paths |
| `alerts.py` | `AlertLogRow`, `AlertEnvelope`, `AlertAction` | `alert_monitor` task; `AlertAction` only in its tests |
| `activity.py` | `ActivityLogRow` (`activity_log`), `DesiredStateRow` (`desired_state`), `ACTOR_SOURCE_PATTERN` (the R4 sources) and `ACTIVITY_ACTION_PATTERN` (the architecture §9 actions), migration 280 | `verdify_services.activity` (operator API and MCP writes), the ingestor's forecast-rule activity rows |
| `crops.py` | The planting writes: `PlantingCreate`, `PlantingMove`, `PlantingHarvest`, `PlantingEnd`, `PlantingPatch`, `PlantingNote`, `PlantingCheck` | `verdify_services.crops` (operator API and MCP planting tools) |
| `daily.py` | `DailySummaryRow` (61 fields) | the ingestor's daily row |
| `external.py` | `OpenMeteoHourly`, `OpenMeteoForecastResponse`, `HAEntityState` | the ingestor's forecast sync (`ingestor/tasks/forecast.py`) and its Shelly/Tempest/HA sync tasks |
| `irrigation.py` | The irrigation program record `VIP1` (`ProgramRecord`, `RecordLine`, `RecordSlot`, `pack_program`, `unpack_program`, `program_sha256`, `program_hash16`, `program_chunks`), the `irr_program_id`, `irr_state` and `irr_events` grammars (`parse_irr_*` and `format_irr_*`, `seq_newer`), `IrrigationCause`, `RunOutcome`, `REASON_WORDS` and the fixed codes (`DEVICE_IDX`, `MISTER_MASK_BIT`, `START_KIND`, `SCHEDULABLE_IDX`). Golden vectors: `tests/fixtures/irrigation_program_vectors.json`, written only by `scripts/gen-irrigation-program-vectors.py`. The schedule model (VD-37): `LineSpec`, `ScheduleSpec`, `Start`, `SiteValues` (`site_values`), the run-now `RunArgs` per line kind, `BOUNDS_BY_KIND` (`bounds_by_kind`), the submit checks `validate_schedule`, `validate_line` and `validate_run` (each a `Refusal` or `None`), `compile_program` (`CompiledProgram`) and `agenda` (`Agenda`) | the ingestor push and ledger (#1157), API and MCP irrigation reads and writes (#1155, #1156), firmware decoder native tests (#1159) |
| `watering_need.py` | The wall runs needed a week, from the soil probes and the water meter (#2193): `WateringNeed`, `need` and `lasting_difference` | `verdify_services.irrigation.need` (API-IRR-14), the ingestor's daily review |
| `band_rows.py` | The `crop_band_anchors` rows each band setting reads and writes (VD-67): `row_season_score`, the zone crop maps (`ZONE_CROP`, `CROP_TO_ZONE`), the width columns and `BAND_PARAM_ROWS` (crop types, series, anchor and column per setting) with `rows_in_force`, moved out of `ingestor/tasks/band_anchors.py`, which imports them | the ingestor band-anchor sync, `verdify_services.settings` crop-band writes, the band preview (#1170) |
| `solar.py` | The NOAA sunrise, solar-noon and sunset ephemeris and the Longmont site constants (`compute_solar_times`, `SolarTimes`, `GREENHOUSE_LAT_DEG`, `GREENHOUSE_LON_DEG`), moved from `ingestor/solar.py` (VD-37), which re-exports them beside the band-curve engine; `scripts/check-solar-constants.py` holds the firmware and SQL mirrors to it | the irrigation agenda's solar starts, the ingestor band-anchor sync |

## Principles

1. **Names match DB columns exactly.** A schema field is valid iff it also
   appears in `information_schema.columns` for its table.
   `tests/test_dashboard_db_drift_guards.py` enforces this against the campaign schema.
2. **Enums replace magic strings.** `SetpointSource`, `AlertSeverity`,
   `CropStage`, etc. — any magic string the codebase
   used more than once is now a `Literal[...]`.
3. **Validators enforce physics invariants.** `vpd_low < vpd_high`,
   `temp_low < temp_high`, `0 <= rh_pct <= 100`, `outcome_score in [1, 10]`.
   The same invariants as the ingestor's `_PHYSICS_INVARIANTS`, but at the
   schema level.
4. **`extra="ignore"` on DB-row models; `extra="forbid"` on input envelopes.**
   DB-row schemas tolerate new columns (additive migrations are the common
   case). Input envelopes (PlantingCreate, etc.) reject unknown
   fields — if an agent sends a typo'd key we want to hear about it.

## Adding a new schema

1. Add the model to the appropriate file (or create a new one if it's a new
   domain). One class, one docstring, one example in a unit test.
2. Re-export from `verdify_schemas/__init__.py` (`__all__` + the `from`
   import at the top).
3. Add a unit test in `verdify_schemas/tests/`:
   - Happy path
   - At least one rejection case (bad enum value, out-of-range number,
     missing required field)
4. If the new model mirrors a DB table, add it to the `DB_BACKED` list in
   `tests/test_dashboard_db_drift_guards.py` and confirm the drift guard passes.
5. Re-run `pytest verdify_schemas/tests/`. Not `make test`: it runs `tests/` against
   the live stack.

## Integration patterns

### Validate input at the MCP boundary

```python
from verdify_schemas.crops import PlantingNote
from pydantic import ValidationError

try:
    note = PlantingNote.model_validate(raw)
except ValidationError as e:
    return json.dumps({"error": "PlantingNote validation failed", "details": json.loads(e.json())})
# note is now typed; an unknown field or a value out of range was refused.
```

### Validate rows at ingestor write boundary

```python
from verdify_schemas import ClimateRow

row = ClimateRow.model_validate({"ts": ts, "temp_avg": t, "rh_avg": rh, ...})
# .model_dump(mode='python') hands the dict to asyncpg; out-of-range
# values get caught before they reach the hypertable.
```

## Testing

- `pytest verdify_schemas/tests/` — unit tests for every model
- Drift guards: `tests/test_dashboard_db_drift_guards.py`, on a private PostgreSQL
  with the campaign schema ([docs/agents/contracts.md](../docs/agents/contracts.md))
- The pull request's checks run both

## Migration history

History: some of the models and tools named here are gone.

- **Sprint 20** established the pattern with 8 models (Plan, PlanTransition,
  PlanEvaluation, SetpointChange, DailySummaryRow, ForecastHour,
  TunableParameter, PlanHypothesisStructured) around the planner feedback
  loop.
- **Sprint 21** extended coverage to every DB table the ingestor writes to,
  every view the renderers read, every MCP tool that accepts JSON, every
  vault markdown writer, and every external API. ~30 new models; 140+
  unit tests; 18 drift guards.
