"""Physical / logical topology schemas — Sprint 22 Phase 1.

First-class entities for the greenhouse structural spine:

    Greenhouse → Zone → Shelf → Position → Crop
    Zone → Equipment

Prior to Sprint 22, this topology was encoded as free-text fields
(`crops.zone`, `crops.position`, `sensor_registry.zone`) and hand-typed
markdown tables. This module promotes each concept to a typed entity with
a typed-ID reference so the planner, API and DB share one model.

Multi-tenant contract: every top-level entity requires `greenhouse_id`;
there is no `"vallery"` default. New code should go through these types.
"""

from __future__ import annotations

from datetime import date as DateType
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .telemetry import EquipmentId as EquipmentSlug  # Literal of known equipment slugs

# ── Typed ID layer ─────────────────────────────────────────────────
#
# Slug-style IDs follow the PlanId / TunableParameter pattern: an
# Annotated[str, ...] that enforces a URL-safe shape at the boundary.
# The closed-Literal `EquipmentSlug` (re-exported from telemetry) stays
# the canonical valid-equipment-name set.

_SLUG_PATTERN = r"^[a-z][a-z0-9_]*$"
_POSITION_PATTERN = r"^[A-Z][A-Z0-9_\-]*[A-Z0-9]$"

GreenhouseId = Annotated[str, Field(pattern=_SLUG_PATTERN, min_length=1, max_length=64)]
"""Greenhouse slug: lowercase snake_case (e.g., "vallery")."""

ZoneId = Annotated[str, Field(pattern=_SLUG_PATTERN, min_length=1, max_length=64)]
"""Zone slug: lowercase snake_case (e.g., "south", "north", "center")."""

ShelfId = Annotated[str, Field(pattern=_SLUG_PATTERN, min_length=1, max_length=64)]
"""Shelf slug within a zone (e.g., "south_shelf_top", "south_floor")."""

PositionId = Annotated[str, Field(pattern=_POSITION_PATTERN, min_length=1, max_length=64)]
"""Position label: upper-snake with optional hyphens and digit suffix
(e.g., "SOUTH-FLOOR-1", "SOUTH-SHELF-T1", "CENTER-HANG-2")."""


# ── Taxonomies (Literals) ──────────────────────────────────────────

ZoneStatus = Literal["active", "offline", "decommissioned"]

ShelfKind = Literal["floor", "shelf", "hang", "rack", "nft", "hydro"]
"""Structural kind of a shelf/location within a zone."""

MountType = Literal["pot", "shelf_slot", "hanging_hook", "nft_port", "hydro_raft", "direct_ground"]

EquipmentKind = Literal[
    "heater",
    "fan",
    "vent",
    "fog",
    "mister",
    "drip",
    "valve",
    "light",
    "pump",
    "heater_water",
    "sensor_bridge",
    "controller",
    "camera",
]

ResourceKind = Literal["electric_watts", "gas_btu_per_hour", "water_gpm"]
ResourceCoefficientSource = Literal["nameplate", "operator", "meter_fit", "measured", "unknown"]
ResourceUnit = Literal["W", "BTU/h", "gal/min"]


# ── Greenhouse ─────────────────────────────────────────────────────


class Greenhouse(BaseModel):
    """greenhouses table row — multi-tenant root."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: GreenhouseId
    name: str = Field(..., min_length=1, max_length=200)
    owner_email: str | None = Field(default=None, max_length=200)
    timezone: str = Field(default="America/Denver", max_length=64)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    elevation_ft: float | None = None
    esp32_host: str | None = Field(default=None, max_length=200)
    esp32_port: int | None = Field(default=6053, ge=1, le=65535)
    mqtt_topic: str | None = Field(default=None, max_length=200)
    status: Literal["active", "inactive", "provisioning"] = "active"
    config: dict = Field(default_factory=dict)
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None


# ── Zone ───────────────────────────────────────────────────────────


class Zone(BaseModel):
    """zones table row — a spatial region with its own sensor + climate profile."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int | None = None
    greenhouse_id: GreenhouseId
    slug: ZoneId
    name: str = Field(..., min_length=1, max_length=200)
    orientation: str | None = Field(default=None, max_length=500)
    sensor_modbus_addr: int | None = Field(default=None, ge=1, le=247)
    peak_temp_f: float | None = None
    status: ZoneStatus = "active"
    notes: str | None = None
    created_at: AwareDatetime | None = None


class ZoneCreate(BaseModel):
    """POST /api/v1/zones body + import payload."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    greenhouse_id: GreenhouseId
    slug: ZoneId
    name: str = Field(..., min_length=1, max_length=200)
    orientation: str | None = Field(default=None, max_length=500)
    sensor_modbus_addr: int | None = Field(default=None, ge=1, le=247)
    peak_temp_f: float | None = None
    status: ZoneStatus = "active"
    notes: str | None = None


class ZoneUpdate(BaseModel):
    """PATCH /api/v1/zones/{id} body — all fields optional."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=200)
    orientation: str | None = Field(default=None, max_length=500)
    sensor_modbus_addr: int | None = Field(default=None, ge=1, le=247)
    peak_temp_f: float | None = None
    status: ZoneStatus | None = None
    notes: str | None = None


# ── Shelf ──────────────────────────────────────────────────────────


class Shelf(BaseModel):
    """shelves table row — a structural sub-region within a zone.

    Examples: "south_shelf_top" (top tier of south-zone shelf rack),
    "south_floor" (floor pots area), "center_hang" (hanging hooks).
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int | None = None
    greenhouse_id: GreenhouseId
    zone_id: int  # FK → zones.id
    slug: ShelfId
    name: str = Field(..., min_length=1, max_length=200)
    kind: ShelfKind
    tier: int | None = Field(default=None, ge=0, description="Vertical tier 0=bottom")
    position_scheme: str | None = Field(
        default=None,
        max_length=200,
        description='Template e.g. "SOUTH-SHELF-T{1..4}" — documentation only',
    )
    notes: str | None = None
    created_at: AwareDatetime | None = None


class ShelfCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    greenhouse_id: GreenhouseId
    zone_id: int
    slug: ShelfId
    name: str = Field(..., min_length=1, max_length=200)
    kind: ShelfKind
    tier: int | None = Field(default=None, ge=0)
    position_scheme: str | None = Field(default=None, max_length=200)
    notes: str | None = None


# ── Position ───────────────────────────────────────────────────────


class Position(BaseModel):
    """positions table row — an individual planting slot.

    A position is the canonical FK target for crops and observations —
    instead of `crops.position: text`, crops point here via position_id.
    Label is the human-facing identifier (e.g., "SOUTH-FLOOR-1").
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int | None = None
    greenhouse_id: GreenhouseId
    shelf_id: int  # FK → shelves.id
    label: PositionId
    slot_number: int | None = Field(default=None, ge=1)
    mount_type: MountType
    is_active: bool = True
    notes: str | None = None
    created_at: AwareDatetime | None = None


class PositionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    greenhouse_id: GreenhouseId
    shelf_id: int
    label: PositionId
    slot_number: int | None = Field(default=None, ge=1)
    mount_type: MountType
    notes: str | None = None


# ── Equipment ──────────────────────────────────────────────────────


class Equipment(BaseModel):
    """equipment table row — the devices controlled by the ESP32.

    `slug` is the canonical instance name (e.g., "mister_south", "fan1",
    "heat2") and must be a member of telemetry.EquipmentId. This is what
    equipment_state events reference; `id` is the relational PK used by
    switches.equipment_id.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int | None = None
    greenhouse_id: GreenhouseId
    slug: EquipmentSlug  # Literal of known equipment names (telemetry.EquipmentId)
    zone_id: int | None = None  # Nullable: whole-greenhouse equipment (gas furnace)
    kind: EquipmentKind
    name: str = Field(..., min_length=1, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    manufacturer: str | None = Field(default=None, max_length=200)
    watts: float | None = Field(default=None, ge=0)
    cost_per_hour_usd: float | None = Field(default=None, ge=0)
    specs: dict = Field(default_factory=dict)  # freeform: CFM, BTU, head count, etc.
    install_date: DateType | None = None
    is_active: bool = True
    notes: str | None = None
    created_at: AwareDatetime | None = None


class EquipmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    greenhouse_id: GreenhouseId
    slug: EquipmentSlug
    zone_id: int | None = None
    kind: EquipmentKind
    name: str = Field(..., min_length=1, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    manufacturer: str | None = Field(default=None, max_length=200)
    watts: float | None = Field(default=None, ge=0)
    cost_per_hour_usd: float | None = Field(default=None, ge=0)
    specs: dict = Field(default_factory=dict)
    install_date: DateType | None = None
    notes: str | None = None


class ResourceCoefficient(BaseModel):
    """Revisioned resource coefficient with machine-readable uncertainty."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int | None = None
    equipment_id: int
    resource_kind: ResourceKind
    unit: ResourceUnit
    nominal_value: float = Field(..., ge=0)
    lower_bound: float = Field(..., ge=0)
    upper_bound: float = Field(..., ge=0)
    coefficient_source: ResourceCoefficientSource
    revision: str = Field(..., min_length=1, max_length=200)
    evidence_ref: str = Field(..., min_length=1, max_length=500)
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None = None
    is_model_default: bool = False
    notes: str | None = None

    @model_validator(mode="after")
    def validate_bounds_and_interval(self) -> ResourceCoefficient:
        if not self.lower_bound <= self.nominal_value <= self.upper_bound:
            raise ValueError("coefficient bounds must contain nominal_value")
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be later than valid_from")
        return self
