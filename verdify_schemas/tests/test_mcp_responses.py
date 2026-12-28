"""MCP read-tool response schema tests."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from verdify_schemas.mcp_responses import (
    OUTCOME_COMPOSITE_METRICS,
    ClimateSnapshot,
    EquipmentStateRow,
    ForecastSummaryRow,
    HistoryRow,
    PlanRunResponse,
    PlanStatusJournal,
    PlanStatusResponse,
    PlanStatusWaypoint,
    ScorecardResponse,
    SetpointSummary,
    ToolError,
)


class TestClimateSnapshot:
    def test_valid(self):
        s = ClimateSnapshot(temp_f=72.5, vpd_kpa=0.8, mode="VENTILATE", age_seconds=12)
        assert s.mode == "VENTILATE"

    def test_minimal(self):
        s = ClimateSnapshot()
        assert s.mode is None


class TestScorecard:
    FULL_METRICS = {
        "scorecard_contract_version": Decimal("3"),
        "planner_score": Decimal("88.0"),
        "planner_score_resource_weight_pct": Decimal("0"),
        "resource_terms_available": Decimal("0"),
        "compliance_pct": Decimal("88.0"),
        "temp_compliance_pct": Decimal("92.0"),
        "vpd_compliance_pct": Decimal("85.0"),
        "total_stress_h": Decimal("2.8"),
        "heat_stress_h": Decimal("0.0"),
        "cold_stress_h": Decimal("1.2"),
        "vpd_high_stress_h": Decimal("1.6"),
        "vpd_low_stress_h": Decimal("0.0"),
        "kwh": Decimal("22.3"),
        "therms": Decimal("3.1"),
        "water_gal": Decimal("280"),
        "mister_water_gal": Decimal("195"),
        "cost_electric": Decimal("2.48"),
        "cost_gas": Decimal("2.57"),
        "cost_water": Decimal("1.36"),
        "cost_total": Decimal("6.41"),
        "dp_margin_min_f": Decimal("7.2"),
        "dp_risk_hours": Decimal("0.0"),
        "7d_avg_score": Decimal("68.3"),
        "7d_avg_compliance": Decimal("81.2"),
        "7d_avg_cost": Decimal("5.84"),
        "7d_avg_kwh": Decimal("21.0"),
        "7d_avg_therms": Decimal("2.9"),
        "7d_avg_water_gal": Decimal("265"),
    }

    def test_full_day_roundtrip(self):
        """Contract 3: planner_score is compliance_pct; resource terms are informational (#1623)."""
        rows = [{"metric": m, "value": v} for m, v in self.FULL_METRICS.items()]
        s = ScorecardResponse.from_metric_rows(rows)
        assert s.planner_score == s.compliance_pct == 88.0
        assert s.cost_total == 6.41
        assert s.planner_score_resource_weight_pct == 0
        assert s.resource_terms_available == 0
        assert s.metric_semantics["binary_fields_verified"] is True
        assert not any("graded" in key or "observed_minute" in key for key in s.model_dump())
        # Alias field read via Python identifier
        assert s.avg_score_7d == 68.3
        # Wire format preserves the `7d_*` keys
        dumped = s.model_dump(by_alias=True)
        assert dumped["7d_avg_score"] == 68.3
        assert "avg_score_7d" not in dumped

    def test_partial_day_missing_fields_are_none(self):
        """Incomplete days emit fewer rows — missing metrics map to None, not error."""
        rows = [("planner_score", Decimal("60")), ("compliance_pct", Decimal("75"))]
        s = ScorecardResponse.from_metric_rows(rows)
        assert s.planner_score == 60.0
        assert s.cost_total is None
        assert s.avg_score_7d is None

    def test_sentinel_strings_become_none(self):
        """'n/a' and 'perfect' are DB-side sentinels for 'no data' — schema normalizes to None."""
        rows = [
            ("planner_score", None),
            ("dp_margin_min_f", "n/a"),
            ("cost_electric", "perfect"),
        ]
        s = ScorecardResponse.from_metric_rows(rows)
        assert s.planner_score is None
        assert s.dp_margin_min_f is None
        assert s.cost_electric is None

    def test_unknown_metric_rejected(self):
        """DB function growing a new metric must surface at the boundary."""
        with pytest.raises(ValidationError):
            ScorecardResponse.from_metric_rows([("totally_new_kpi", 42)])

    def test_metric_names_exposes_all_dialect_metrics(self):
        """Schema is a superset of both DB dialects:
        - The resource-aware function emits two explicit score-scope metrics.
        - Migration-076/077-era emitted 27 metrics —
          the deployed function dropped `7d_avg_stress` + `7d_avg_dp_risk`.
        Schema covers both until G15 resyncs migrations with live.

        The 9 graded + feasibility metrics are retired (migration 309, #1623):
        the served house band is the only temp/VPD basis.

        Plus the 6 ADR-0004 composite outcome-score metrics (schema-first,
        #388): outcome_score_composite + its component sub-scores — accepted
        BEFORE the #371 DB function emits them, same 500-proofing pattern."""
        names = ScorecardResponse.metric_names()
        assert len(names) == 27 + 2 + 6 + 1
        assert "scorecard_contract_version" in names
        assert "metric_semantics" not in names  # metadata is not a numeric SQL metric
        assert "planner_score" in names
        assert "7d_avg_score" in names
        assert "7d_avg_stress" in names  # CI-only until G15
        assert "7d_avg_dp_risk" in names  # CI-only until G15
        assert "planner_score_resource_weight_pct" in names
        assert "resource_terms_available" in names
        # The retired crop-band graded metrics are rejected (migration 309, #1623).
        assert "compliance_v2_attributable_pct" not in names
        assert "graded_vpd_high_stress_h" not in names
        with pytest.raises(ValidationError):
            ScorecardResponse.from_metric_rows([("compliance_v2_attributable_pct", 85.8)])
        # ADR-0004 composite outcome score (schema-first, #388).
        assert OUTCOME_COMPOSITE_METRICS <= names


class TestOutcomeCompositeContract:
    """#388 — ADR-0004 composite outcome score, schema-first wire contract.

    OUTCOME_COMPOSITE_METRICS is the single pinned name set that the
    ScorecardResponse model (== MCP scorecard() wire keys, the emitter is a
    pass-through), the #371 DB function / daily_summary columns, and the #365
    planner reader all bind to. These guards run with NO DB so a rename fails
    everywhere, immediately."""

    def test_model_fields_exactly_match_pinned_contract(self):
        """Every outcome_* field on the model must be in the pinned set and
        vice versa — a rename on either side fails loud instead of silently
        NULLing the planner reward (#365)."""
        model_outcome_fields = {n for n in ScorecardResponse.model_fields if n.startswith("outcome_")}
        assert model_outcome_fields == set(OUTCOME_COMPOSITE_METRICS), (
            f"ScorecardResponse outcome_* fields {sorted(model_outcome_fields)} != "
            f"pinned OUTCOME_COMPOSITE_METRICS {sorted(OUTCOME_COMPOSITE_METRICS)}. "
            f"Update BOTH together (and #371's DB fn / #365's reader)."
        )

    def test_no_wire_alias_on_outcome_fields(self):
        """The MCP emitter dumps by_alias — outcome fields must have NO alias
        so the Python identifier, the wire key, and the DB metric/column name
        are the identical string."""
        for name in OUTCOME_COMPOSITE_METRICS:
            field = ScorecardResponse.model_fields[name]
            assert field.alias is None, f"{name} must not carry a wire alias"

    def test_outcome_fields_optional_and_default_none(self):
        """Transitional safety (migration-147-header pattern): all outcome
        fields are Optional and default to None, so days before the #371 DB
        fn populates them serve present-but-null instead of 500."""
        s = ScorecardResponse()
        for name in OUTCOME_COMPOSITE_METRICS:
            assert getattr(s, name) is None

    def test_outcome_metric_rows_roundtrip(self):
        """Once #371's fn emits the composite rows, they parse as floats and
        survive the by_alias wire dump under their pinned names."""
        rows = [
            ("outcome_score_composite", Decimal("61.4")),
            ("outcome_time_in_band", Decimal("87.5")),
            ("outcome_dli_grade", Decimal("72.0")),
            ("outcome_dif_grade", Decimal("90.0")),
            ("outcome_wet_dry_completion", Decimal("100")),
            ("outcome_cost_cycling_penalty", Decimal("12.3")),
        ]
        s = ScorecardResponse.from_metric_rows(rows)
        assert s.outcome_score_composite == 61.4
        assert s.outcome_cost_cycling_penalty == 12.3
        dumped = s.model_dump(by_alias=True)
        for name, value in rows:
            assert dumped[name] == float(value)

    def test_outcome_null_rows_accepted(self):
        """Present-but-null rows (fn emits the metric with NULL value on a
        partial day) must not raise."""
        rows = [(name, None) for name in sorted(OUTCOME_COMPOSITE_METRICS)]
        s = ScorecardResponse.from_metric_rows(rows)
        assert s.outcome_score_composite is None
        assert s.outcome_time_in_band is None


class TestEquipmentStateRow:
    def test_valid(self):
        r = EquipmentStateRow(equipment="fan1", state=True, since="14:32:01")
        assert r.state is True

    def test_rejects_missing_state(self):
        with pytest.raises(ValidationError):
            EquipmentStateRow(equipment="fan1", since="14:32:01")


class TestForecastSummaryRow:
    def test_valid(self):
        f = ForecastSummaryRow(time="Sun 14:00", temp=82, rh=12, vpd=2.3, cloud=10, solar=900)
        assert f.solar == 900


class TestHistoryRow:
    def test_open_extra(self):
        h = HistoryRow(time="2026-04-19T01:00:00+00:00", temp_f=72, rh_pct=55)
        assert h.model_dump().get("temp_f") == 72


class TestSetpointSummary:
    def test_valid(self):
        s = SetpointSummary(parameter="temp_low", value=58.0, source="plan", updated="06:18")
        assert s.source == "plan"


class TestPlanStatus:
    def test_with_plan(self):
        j = PlanStatusJournal(
            plan_id="iris-20260418-0618",
            created="04-18 06:18",
            hypothesis="x",
        )
        wp = PlanStatusWaypoint(time="Sun 14:00", params=10)
        r = PlanStatusResponse(plan=j, future_waypoints=[wp])
        assert r.plan.plan_id.startswith("iris-")
        assert r.future_waypoints[0].params == 10

    def test_no_active_plan(self):
        r = PlanStatusResponse()
        assert r.plan is None
        assert r.future_waypoints == []

    def test_rejects_negative_params(self):
        with pytest.raises(ValidationError):
            PlanStatusWaypoint(time="x", params=-1)


class TestPlanRunResponse:
    def test_ok(self):
        r = PlanRunResponse(ok=True, note="sent")
        assert r.ok is True

    def test_audit_fields(self):
        r = PlanRunResponse(
            ok=True,
            trigger_id="00000000-0000-0000-0000-000000000001",
            event_type="MANUAL",
            planner_instance="local",
            session_key="agent:iris-planner:main",
            status="pending",
        )
        assert r.event_type == "MANUAL"
        assert r.planner_instance == "local"

    def test_error(self):
        r = PlanRunResponse(ok=False, error="Hermes unreachable")
        assert r.error.startswith("Hermes")


class TestToolError:
    def test_with_details(self):
        e = ToolError(error="validation failed", details={"field": "x"})
        assert e.details["field"] == "x"
