"""Read-only view projection schemas.

Each model mirrors exactly what the underlying VIEW emits. Consumers
(website renderers, MCP scorecard tool, backfill script) validate through
these so a view refactor that drops a column fails loud at the caller
instead of appearing as None or KeyError in the website HTML.

Views covered:
- v_planner_performance       → PlannerPerformance   (daily KPI scorecard)
- v_plan_accuracy             → PlanAccuracy         (per-plan compliance rollup)
- v_dew_point_risk            → DewPointRiskRow
- v_water_budget              → WaterBudgetRow
- v_daily_oscillation         → DailyOscillation     (CANONICAL BASE: per-day,
                                                      per-equipment peak hourly
                                                      transition count; render
                                                      for drill-down)
- v_daily_oscillation_summary → DailyOscillationSummary (DERIVED single-row-per-day
                                                      rollup built FROM the base;
                                                      render for the scorecard)
- v_override_activity_24h     → OverrideActivity24h
- v_clamp_activity_24h        → ClampActivity24h
- v_band_trace_recent         → BandTraceRow
"""

from __future__ import annotations

from datetime import date as DateType
from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class PlannerPerformance(BaseModel):
    """v_planner_performance row — the Planner Score for a given date.

    Every temperature/VPD field grades the served house band (migration 290).
    planner_score = compliance_pct at 100% weight (migration 309, #1623); cost
    is informational, never a reward term. It is not a fixed-panel physical
    crop outcome. Target: >70.
    """

    model_config = ConfigDict(extra="ignore")

    date: DateType
    heat_stress_h: float | None = Field(default=None, ge=0, le=24)
    cold_stress_h: float | None = Field(default=None, ge=0, le=24)
    vpd_high_stress_h: float | None = Field(default=None, ge=0, le=24)
    vpd_low_stress_h: float | None = Field(default=None, ge=0, le=24)
    total_stress_h: float | None = Field(default=None, ge=0, le=96)  # 4 axes, max 4×24
    # Share of 5-minute house-average buckets inside the served house band.
    compliance_pct: Decimal | None = Field(default=None, ge=0, le=100)
    temp_compliance_pct: Decimal | None = Field(default=None, ge=0, le=100)
    vpd_compliance_pct: Decimal | None = Field(default=None, ge=0, le=100)
    cost_total: float | None = Field(default=None, ge=0)
    cost_electric: float | None = Field(default=None, ge=0)
    cost_gas: float | None = Field(default=None, ge=0)
    cost_water: float | None = Field(default=None, ge=0)
    cost_per_stress_hour: Decimal | None = None
    planner_score: Decimal | None = Field(default=None, ge=0, le=100)
    # Compatibility duplicate of compliance_pct.
    compliance_binary_pct: Decimal | None = Field(default=None, ge=0, le=100)


class PlanAccuracy(BaseModel):
    """v_plan_accuracy row — retrospective compliance rollup for one plan."""

    model_config = ConfigDict(extra="ignore")

    plan_id: str
    waypoints: int = Field(..., ge=0)
    achieved: int = Field(..., ge=0)
    accuracy_pct: Decimal | None = Field(default=None, ge=0, le=100)
    mean_abs_error: Decimal | None = Field(default=None, ge=0)
    worst_ceiling_overshoot: Decimal | None = None
    worst_floor_undershoot: Decimal | None = None
    plan_start: AwareDatetime | None = None
    plan_end: AwareDatetime | None = None


class DewPointRiskRow(BaseModel):
    """v_dew_point_risk row — per-day condensation risk.

    <5°F margin = risk; <3°F margin = critical.
    """

    model_config = ConfigDict(extra="ignore")

    date: DateType
    min_margin_f: Decimal | None = None
    avg_margin_f: Decimal | None = None
    risk_hours: Decimal | None = Field(default=None, ge=0, le=24)
    critical_hours: Decimal | None = Field(default=None, ge=0, le=24)


class WaterBudgetRow(BaseModel):
    """v_water_budget row — per-day water decomposition."""

    model_config = ConfigDict(extra="ignore")

    date: DateType
    total_gal: float | None = Field(default=None, ge=0)
    mister_gal: float | None = Field(default=None, ge=0)
    drip_gal: float | None = Field(default=None, ge=0)
    unaccounted_gal: float | None = None
    gal_per_vpd_stress_hour: Decimal | None = None


class DailyOscillation(BaseModel):
    """v_daily_oscillation row — per-equipment peak hourly transitions.

    FW-2 (Sprint 18). Target post-DI-1: peak_transitions_per_hour << 170.

    CANONICAL BASE of the oscillation pair (#47). Render this for
    per-equipment drill-down; DailyOscillationSummary is the day-rollup
    derived from this view.
    """

    model_config = ConfigDict(extra="ignore")

    date: DateType
    equipment: str
    peak_transitions_per_hour: int = Field(..., ge=0)
    peak_hour: AwareDatetime | None = None
    avg_transitions_per_hour: Decimal | None = Field(default=None, ge=0)
    active_hours: int = Field(..., ge=0, le=24)


class DailyOscillationSummary(BaseModel):
    """v_daily_oscillation_summary — one row per day, worst-case snapshot.

    DERIVED rollup (#47): computed strictly FROM v_daily_oscillation (the
    canonical base). Render this for the day scorecard / embeds; drill down
    via DailyOscillation.
    """

    model_config = ConfigDict(extra="ignore")

    date: DateType
    total_peak_per_hour: Decimal | None = None
    worst_equipment_peak: int | None = Field(default=None, ge=0)
    worst_equipment: str | None = None
    worst_hour: AwareDatetime | None = None
    avg_across_equipment: Decimal | None = None


class OverrideActivity24h(BaseModel):
    """v_override_activity_24h row — one row per override_type."""

    model_config = ConfigDict(extra="ignore")

    override_type: str
    events: int = Field(..., ge=0)
    first_seen: AwareDatetime | None = None
    last_seen: AwareDatetime | None = None
    distinct_modes: int = Field(..., ge=0)


class ClampActivity24h(BaseModel):
    """v_clamp_activity_24h row — one row per clamped parameter."""

    model_config = ConfigDict(extra="ignore")

    parameter: str
    clamp_events: int = Field(..., ge=0)
    avg_clamp_delta: Decimal | None = None
    max_clamp_delta: Decimal | None = None
    first_seen: AwareDatetime | None = None
    last_seen: AwareDatetime | None = None


class BandTraceRow(BaseModel):
    """v_band_trace_recent row — crop band, pushed firmware band, cfg readback."""

    model_config = ConfigDict(extra="ignore")

    ts: AwareDatetime
    greenhouse_id: str
    temp_avg: float | None = None
    vpd_avg: float | None = None
    rh_avg: float | None = None
    dew_point: float | None = None
    temp_avg_smooth_15m: float | None = None
    vpd_avg_smooth_30m: float | None = None
    crop_temp_low: float | None = None
    crop_temp_high: float | None = None
    crop_vpd_low: float | None = None
    crop_vpd_high: float | None = None
    vpd_target_south: float | None = None
    vpd_target_west: float | None = None
    vpd_target_east: float | None = None
    vpd_target_center: float | None = None
    house_vpd_low: float | None = None
    house_vpd_high: float | None = None
    fw_temp_low: float | None = None
    fw_temp_high: float | None = None
    fw_vpd_low: float | None = None
    fw_vpd_high: float | None = None
    rb_temp_low: float | None = None
    rb_temp_high: float | None = None
    rb_vpd_low: float | None = None
    rb_vpd_high: float | None = None
    crop_temp_in_band: bool | None = None
    crop_vpd_in_band: bool | None = None
    crop_both_in_band: bool | None = None
    fw_temp_in_band: bool | None = None
    fw_vpd_in_band: bool | None = None
    fw_both_in_band: bool | None = None
    readback_matches_fw_temp: bool | None = None
    readback_matches_fw_vpd: bool | None = None
    readback_matches_fw_band: bool | None = None
    fw_minus_crop_temp_low_f: float | None = None
    fw_minus_crop_temp_high_f: float | None = None
    fw_minus_crop_vpd_low_kpa: float | None = None
    fw_minus_crop_vpd_high_kpa: float | None = None
    trace_quality_flag: str
