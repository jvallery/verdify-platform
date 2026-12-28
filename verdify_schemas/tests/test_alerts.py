"""Phase 2 schema tests — alerts, crops + their MCP action envelopes."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from verdify_schemas.alerts import (
    AlertAckPayload,
    AlertAction,
    AlertEnvelope,
    AlertLogRow,
    AlertResolvePayload,
)

NOW = datetime(2026, 4, 19, 1, 0, tzinfo=UTC)


class TestAlertEnvelope:
    def test_valid(self):
        a = AlertEnvelope(
            alert_type="vpd_stress",
            severity="warning",
            category="climate",
            sensor_id="climate.vpd_avg",
            message="VPD outside band for 45 min",
            details={
                "vpd_stress_hours": 2.5,
                "recent_samples": 12,
                "recent_high_samples": 8,
                "recent_high_fraction": 0.67,
                "avg_vpd_15m": 2.3,
                "avg_vpd_high_15m": 1.8,
            },
            metric_value=2.3,
            threshold_value=2.0,
        )
        assert a.severity == "warning"

    def test_rejects_unknown_severity(self):
        with pytest.raises(ValidationError):
            AlertEnvelope(
                alert_type="x",
                severity="emergency",
                category="system",
                message="x",
            )

    def test_rejects_unknown_category(self):
        with pytest.raises(ValidationError):
            AlertEnvelope(
                alert_type="x",
                severity="warning",
                category="physics",
                message="x",
            )

    def test_rejects_empty_message(self):
        with pytest.raises(ValidationError):
            AlertEnvelope(
                alert_type="x",
                severity="warning",
                category="system",
                message="",
            )


class TestAlertLogRow:
    def test_full_row(self):
        row = AlertLogRow(
            id=42,
            ts=NOW,
            alert_type="setpoint_unconfirmed",
            severity="warning",
            category="system",
            sensor_id="setpoint.temp_low",
            message="setpoint unconfirmed for 7 min",
            disposition="open",
            source="ingestor",
        )
        assert row.disposition == "open"


class TestAlertAction:
    def test_ack_action(self):
        a = AlertAction(action="acknowledge", alert_id=123, data=AlertAckPayload(acknowledged_by="jason"))
        assert a.action == "acknowledge"

    def test_resolve_action(self):
        a = AlertAction(
            action="resolve",
            alert_id=123,
            data=AlertResolvePayload(resolved_by="jason", resolution="false positive"),
        )
        assert isinstance(a.data, AlertResolvePayload)

    def test_list_needs_no_payload(self):
        a = AlertAction(action="list")
        assert a.data is None
