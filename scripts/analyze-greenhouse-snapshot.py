#!/usr/bin/env python3
"""
analyze-greenhouse-snapshot.py — Caption greenhouse camera snapshots via Cortex Vision.

Sends each snapshot to the local longctx route with the prompt and nothing else, and stores
the caption in image_observations.environment_notes.

Usage:
    analyze-greenhouse-snapshot.py                     # caption today's latest snapshots
    analyze-greenhouse-snapshot.py --image /path.jpg   # caption specific image
    analyze-greenhouse-snapshot.py --dry-run            # log the captions, store nothing
"""

import argparse
import asyncio
import base64
import logging
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent / "ingestor"))
import asyncpg
from ai_config import ai

logging.basicConfig(level=logging.INFO, format="%(asctime)s [vision] %(levelname)s %(message)s")
log = logging.getLogger(__name__)

DENVER = ZoneInfo("America/Denver")
# k3s-portable: snapshot dir shared with frigate-snapshot.py (emptyDir/PVC);
# legacy /mnt/iris + /srv/verdify are retired.
VAULT_DIR = Path(os.environ.get("VERDIFY_SNAPSHOT_DIR", "/mnt/iris/verdify-vault/snapshots"))


def get_db_url():
    # Prefer an explicit DSN (k3s: in-cluster verdify-db); fall back to the
    # legacy /srv/verdify/.env password + localhost for laptop/VM runs.
    dsn = os.environ.get("VERDIFY_DB_DSN") or os.environ.get("DATABASE_URL")
    if dsn:
        return dsn
    pw = "verdify"
    if os.path.exists("/srv/verdify/.env"):
        with open("/srv/verdify/.env") as f:
            for line in f:
                if line.strip().startswith("POSTGRES_PASSWORD="):
                    pw = line.strip().split("=", 1)[1].strip().strip('"').strip("'")
    return f"postgresql://verdify:{pw}@localhost:5432/verdify"


def camera_from_filename(filename: str) -> str:
    """Extract camera name from snapshot filename like greenhouse_1_1200.jpg"""
    parts = filename.replace(".jpg", "").split("_")
    if len(parts) >= 2:
        return f"{parts[0]}_{parts[1]}"
    return "unknown"


async def get_zone_mapping(conn, camera: str) -> list[str]:
    """Get zones visible from a specific camera."""
    rows = await conn.fetch("SELECT zone FROM camera_zone_map WHERE camera = $1 ORDER BY coverage_pct DESC", camera)
    return [r["zone"] for r in rows]


def cortex_vision_response(image_bytes: bytes, prompt: str) -> tuple[str, int | None]:
    """One bounded image request; no cloud fallback or implicit retry."""
    response = ai.get_client("vision").chat.completions.create(
        model=ai.model_name("vision"),
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image_bytes).decode("ascii")},
                    },
                ],
            }
        ],
        temperature=ai.temperature("vision"),
        max_tokens=ai.max_tokens("vision"),
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    if not response.choices or response.choices[0].finish_reason != "stop":
        raise ValueError("Cortex vision completion did not finish within its bounded budget")
    text = response.choices[0].message.content
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Cortex vision returned no caption")
    return text.strip(), getattr(response.usage, "total_tokens", None)


async def analyze_image(image_path: Path, conn, dry_run: bool = False) -> str | None:
    """Caption a single greenhouse snapshot via Cortex Vision."""
    camera = camera_from_filename(image_path.name)
    zones = await get_zone_mapping(conn, camera)
    if not zones:
        log.warning("No zone mapping for camera %s", camera)
        zones = ["unknown"]
    prompt = ai.render_template("vision", "prompt")

    # The successful Cortex image-input probe is recorded on #1021 / cortex #375.
    start = time.time()
    try:
        caption, token_count = cortex_vision_response(image_path.read_bytes(), prompt)
        elapsed_ms = int((time.time() - start) * 1000)
        log.info("%s: captioned in %dms: %s", image_path.name, elapsed_ms, caption)
        if dry_run:
            return caption

        await conn.execute(
            """
            INSERT INTO image_observations
                (ts, camera, zone, image_path, model, environment_notes, processing_ms, tokens_used)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
            datetime.now(UTC),
            camera,
            zones[0],
            str(image_path),
            ai.model_name("vision"),
            caption,
            elapsed_ms,
            token_count,
        )
        return caption
    except Exception as e:
        log.error("%s: Cortex API error (%s)", image_path.name, type(e).__name__)
        return None


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", type=str, help="Specific image to caption")
    parser.add_argument("--dry-run", action="store_true", help="Log the captions, store nothing")
    parser.add_argument("--date", type=str, help="Date folder to caption (YYYY-MM-DD)")
    args = parser.parse_args()

    conn = await asyncpg.connect(get_db_url())

    try:
        if args.image:
            path = Path(args.image)
            if path.exists():
                result = await analyze_image(path, conn, args.dry_run)
                return 0 if result is not None else 1
            else:
                log.error("File not found: %s", args.image)
                return 1
        else:
            # Caption today's latest snapshots
            date_str = args.date or datetime.now(DENVER).strftime("%Y-%m-%d")
            date_dir = VAULT_DIR / date_str
            if not date_dir.exists():
                log.warning("No snapshots for %s", date_str)
                return 1

            images = sorted(date_dir.glob("*.jpg"))
            if not images:
                log.warning("No .jpg files in %s", date_dir)
                return 1

            # Caption the latest snapshot per camera
            latest_per_camera = {}
            for img in images:
                cam = camera_from_filename(img.name)
                latest_per_camera[cam] = img

            log.info("Captioning %d snapshots from %s", len(latest_per_camera), date_str)
            complete = 0
            for _cam, img in sorted(latest_per_camera.items()):
                result = await analyze_image(img, conn, args.dry_run)
                complete += int(result is not None)
            return 0 if complete == len(latest_per_camera) else 1

    finally:
        await conn.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
