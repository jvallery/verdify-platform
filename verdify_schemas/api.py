"""The answers of the public API (``api/main.py``), one model for each route.

The two picture routes have none: the API lists them with the content type of their picture.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .control_proof import ControlProof


class ApiIndex(BaseModel):
    """GET /"""

    service: str
    version: str
    greenhouse: str
    docs: str | None
    public_contact: str


class HealthChecks(BaseModel):
    """What GET /health read. A value is null while its source has no answer."""

    climate_age_seconds: int | None
    climate_action_log_age_seconds: int | None
    climate_action_log_proof_missing: str
    climate_law_state_age_seconds: int | None
    control_proof: ControlProof
    active_alerts_1h: int
    last_setpoint_change_seconds: int | None
    greenhouse_mode: str | None
    compliance_pct: float | None = None
    planner_score: float | None = None
    service_ingestor: Literal["ok", "stale"]
    service_climate_action_log: Literal["ok", "stale"]
    service_controller: Literal["ok", "stale"]


class Health(BaseModel):
    """GET /health"""

    status: Literal["ok", "degraded"]
    checks: HealthChecks


class DetailedHealthChecks(BaseModel):
    db_reachable: bool
    db_error: str | None = None


class DetailedHealth(BaseModel):
    """GET /health/detailed"""

    status: Literal["ready", "not_ready"]
    git_sha: str
    git_ref: str
    build_time: str
    checks: DetailedHealthChecks


class ContactReceipt(BaseModel):
    """POST /api/v1/public/contact"""

    ok: Literal[True]
    status: Literal["received"]


class SavedDashboard(BaseModel):
    """GET /api/public/dashboards/{token}: a saved public dashboard as Grafana describes it."""

    model_config = ConfigDict(extra="allow")

    meta: dict[str, Any]
    dashboard: dict[str, Any]
