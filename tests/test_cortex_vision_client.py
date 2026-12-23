"""Local vision protocol and failure behavior; no database or provider calls."""

import asyncio
import base64
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
CAPTION = "Potted plants stand on wire shelves under a grow light."


def load_vision():
    spec = importlib.util.spec_from_file_location("cortex_vision", ROOT / "scripts/analyze-greenhouse-snapshot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setup_client(monkeypatch, response):
    module = load_vision()
    sent = []

    def create(**kwargs):
        sent.append(kwargs)
        return response

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(module.ai, "get_client", lambda task: client)
    return module, sent


def completion(content=CAPTION, finish="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish)],
        usage=SimpleNamespace(total_tokens=455),
    )


class Database:
    """Answers the camera's zone and no other question; keeps what is stored."""

    def __init__(self):
        self.stored = []

    async def fetchval(self, sql, camera):
        assert "FROM camera_zone_map" in sql
        return "south"

    async def execute(self, sql, *values):
        table, columns = sql.split("INSERT INTO", 1)[1].split("VALUES", 1)[0].strip(" \n)").split("(")
        names = [name.strip() for name in columns.split(",")]
        self.stored.append((table.strip(), dict(zip(names, values, strict=True))))


def analyze(module, folder, **options):
    picture = folder / "greenhouse_1_1200.jpg"
    picture.write_bytes(b"synthetic-jpeg-fixture")
    database = Database()
    return asyncio.run(module.analyze_image(picture, database, **options)), database.stored


def test_the_model_gets_the_prompt_and_the_picture_alone(monkeypatch, tmp_path):
    module, sent = setup_client(monkeypatch, completion())
    analyze(module, tmp_path)
    [payload] = sent
    assert payload["model"] == "llm.primary.longctx"
    assert payload["max_tokens"] == 4096
    assert payload["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert "response_format" not in payload
    prompt = (ROOT / "templates/vision-analysis.j2").read_text()
    assert "{" not in prompt
    [message] = payload["messages"]
    text, image = message["content"]
    assert text == {"type": "text", "text": prompt}
    assert base64.b64decode(image["image_url"]["url"].split(",", 1)[1]) == b"synthetic-jpeg-fixture"


def test_one_row_takes_the_caption_and_a_dry_run_stores_nothing(monkeypatch, tmp_path):
    module, _ = setup_client(monkeypatch, completion(f' {CAPTION}"\n'))
    caption, [(table, row)] = analyze(module, tmp_path)
    assert table == "image_observations"
    assert caption == row["environment_notes"] == CAPTION
    assert (row["camera"], row["zone"], row["model"], row["tokens_used"]) == (
        "greenhouse_1",
        "south",
        "llm.primary.longctx",
        455,
    )
    assert analyze(module, tmp_path, dry_run=True) == (CAPTION, [])


@pytest.mark.parametrize("content,finish", [(CAPTION, "length"), (' "\n', "stop"), (None, "stop")])
def test_a_cut_off_or_empty_answer_is_not_stored(monkeypatch, tmp_path, content, finish):
    module, sent = setup_client(monkeypatch, completion(content, finish))
    assert analyze(module, tmp_path) == (None, [])
    assert len(sent) == 1


def test_cronjob_references_only_dedicated_cortex_key_and_preserves_old_secret():
    import yaml

    job = yaml.safe_load((ROOT / "deploy/k8s/vision/verdify-vision-cronjob.yaml").read_text())
    pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    secrets = {v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v}
    assert "verdify-vision-cortex" in secrets
    assert "verdify-vision-key" not in secrets
    assert not any(e["name"].startswith("GEMINI") for c in pod["containers"] for e in c.get("env", []))
