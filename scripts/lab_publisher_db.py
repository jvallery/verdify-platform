"""PostgreSQL startup limits for the scheduled Lab publisher's asyncpg clients."""

import os


def publisher_server_settings() -> dict[str, str] | None:
    # Standalone renderers keep their own connection defaults. In the Job,
    # asyncpg ignores libpq's PGOPTIONS. Bound the server statement itself
    # so a disconnected generator cannot keep working through refresh.
    if not os.environ.get("VERDIFY_PUBLISH_CAPTURE_EPOCH"):
        return None
    return {
        "application_name": "verdify-lab-publisher",
        "statement_timeout": "45000",
        "work_mem": "4MB",
        "max_parallel_workers_per_gather": "1",
    }
