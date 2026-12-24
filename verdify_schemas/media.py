"""Image observation schema — the vision model's caption of a camera snapshot.

Each row ties a camera capture to:
- A caption (`environment_notes`)
- Processing metadata (model, tokens, latency)
- Before #2196: a structured JSONB analysis (crops detected, environmental notes, actions)
"""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ImageObservation(BaseModel):
    """image_observations hypertable row — one per analyzed camera snapshot."""

    model_config = ConfigDict(extra="ignore")

    id: int | None = None
    ts: AwareDatetime
    camera: str = Field(..., min_length=1)
    zone: str = Field(..., min_length=1)
    image_path: str = Field(..., min_length=1)
    model: str = "gemini-2.0-flash"
    raw_response: dict | None = None
    crops_observed: list | dict | None = None
    environment_notes: str | None = None
    recommended_actions: list[str] | None = None
    processing_ms: int | None = Field(default=None, ge=0)
    tokens_used: int | None = Field(default=None, ge=0)
    confidence: float | None = Field(default=None, ge=0, le=1)
    greenhouse_id: str = "vallery"
