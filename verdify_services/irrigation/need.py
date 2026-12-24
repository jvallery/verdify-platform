"""API-IRR-14 ``GET /v1/irrigation/need``: the wall runs needed a week beside the runs scheduled (#2193).

The rule, its queries and the answer's models are in ``verdify_schemas.watering_need``, because the daily review in the
ingestor reads the same answer. MCP has no twin of this read: its login may not read ``sensor_registry.trusted``.
"""

from __future__ import annotations

import asyncpg

from verdify_schemas import watering_need
from verdify_schemas.watering_need import WateringNeed as WateringNeed  # re-exported: the route's response model


async def need(conn: asyncpg.Connection) -> WateringNeed:
    return await watering_need.need(conn)
