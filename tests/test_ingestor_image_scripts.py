"""The ingestor image copies exactly the files of scripts/ that a workload on it runs (CI audit C5, #1716).

Today both sides are empty: ingestor/Dockerfile copies nothing from scripts/, and no manifest names an
/app/scripts path on that image.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_IMAGE = "ghcr.io/verdifyconsultancy/verdify-ingestor"


def copied_scripts() -> set[str]:
    names = set()
    for line in (ROOT / "ingestor" / "Dockerfile").read_text().splitlines():
        parts = line.split()
        if parts[:1] == ["COPY"] and not parts[1].startswith("--"):
            for source in parts[1:-1]:
                assert source != "scripts/" and not source.startswith("scripts/*"), "copy named scripts only"
                if source.startswith("scripts/"):
                    names.add(source.removeprefix("scripts/"))
    return names


def _pod_specs(doc: dict):
    spec = doc.get("spec") or {}
    if doc.get("kind") == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    template = (spec.get("template") or {}).get("spec")
    return [template] if template else []


def commands_on_the_ingestor_image() -> dict[str, str]:
    """The command line of every container that runs the image, by workload and container name."""
    commands = {}
    for path in sorted((ROOT / "deploy" / "k8s").rglob("*.yaml")):
        try:
            docs = list(yaml.safe_load_all(path.read_text()))
        except yaml.YAMLError:
            continue
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            for pod in _pod_specs(doc):
                for container in (pod.get("containers") or []) + (pod.get("initContainers") or []):
                    if str(container.get("image", "")).startswith(INGESTOR_IMAGE):
                        words = (container.get("command") or []) + (container.get("args") or [])
                        commands[f"{doc['metadata']['name']}/{container['name']}"] = " ".join(map(str, words))
    return commands


def test_the_image_copies_exactly_the_scripts_that_its_workloads_run():
    commands = commands_on_the_ingestor_image()
    # The scan sees the workloads of the image: the ingestor and the camera job.
    assert {"verdify-ingestor/ingestor", "verdify-vision/vision"} <= set(commands)
    run = {name for command in commands.values() for name in re.findall(r"/app/scripts/([A-Za-z0-9_.-]+)", command)}
    assert copied_scripts() == run
