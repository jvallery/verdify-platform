from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def load_script(filename: str):
    script_path = REPO_ROOT / "scripts" / filename
    module_name = filename.removesuffix(".py").replace("-", "_") + "_under_test"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_plan_index_and_lessons_public_text_handles_amounts_and_missing_values():
    plans = load_script("generate-plans-index.py")
    lessons = load_script("generate-lessons-page.py")

    for module in (plans, lessons):
        assert module.public_text("canna feed cost $5") == "canna feed cost USD 5"
        assert module.public_text(None) == ""


def test_crop_profiles_keep_observation_metadata_without_inventing_missing_images(tmp_path):
    crops = load_script("render-crop-profiles.py")
    source = tmp_path / "source.jpg"
    source.write_bytes(b"original")
    retained = tmp_path / "public" / "lettuce-2.jpg"
    retained.parent.mkdir()
    retained.write_bytes(b"retained")
    rows = [
        {
            "id": 1,
            "image_path": str(source),
            "ts": "2026-06-07 06:00:00",
            "camera": "greenhouse_2",
            "zone": "east",
            "crop_name": "lettuce",
            "notes": "Original image remains available.",
            "health_score": "8",
        },
        {
            "id": 2,
            "image_path": str(tmp_path / "missing-retained-source.jpg"),
            "ts": "2026-06-07 02:00:00",
            "camera": "greenhouse_2",
            "zone": "east",
            "crop_name": "lettuce",
            "notes": "Same-ID retained copy remains available.",
            "health_score": "8",
        },
        {
            "id": 3,
            "image_path": str(tmp_path / "missing.jpg"),
            "ts": "2026-06-06 22:00:00",
            "camera": "greenhouse_2",
            "zone": "east",
            "crop_name": "lettuce",
            "notes": "Observation notes remain available.",
            "health_score": "7",
        },
    ]

    refs, assets = crops._vision_publication_assets("lettuce", rows, retained.parent)
    rendered = crops._render_latest_vision(rows, refs, "Lettuce")

    assert refs == {1: "/static/vision/lettuce-1.jpg", 2: "/static/vision/lettuce-2.jpg"}
    assert [dest.name for _source, dest in assets] == ["lettuce-1.jpg", "lettuce-2.jpg"]
    assert 'src="/static/vision/lettuce-1.jpg"' in rendered
    assert 'src="/static/vision/lettuce-2.jpg"' in rendered
    assert "lettuce-3.jpg" not in rendered
    assert "Historical image unavailable" in rendered
    assert "Observation notes remain available." in rendered
    assert "2026-06-06 22:00" in rendered
