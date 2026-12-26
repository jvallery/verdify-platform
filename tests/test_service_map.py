"""docs/SERVICE_MAP.md lists every workload of the three renders, and nothing that is gone (EA-20261225 F122)."""

import re
from pathlib import Path

from conftest import rendered_objects

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "docs/SERVICE_MAP.md").read_text()
RENDERS = ("deploy/k8s/overlays/prod", "deploy/k8s/dashboard", "deploy/k8s/descheduler")


def rows(heading: str) -> dict[str, list[str]]:
    section = PAGE.split(f"\n## {heading}\n", 1)[1]
    section = re.split(r"\n##+ ", section)[0]
    lines = [line for line in section.splitlines() if line.startswith("| `")]
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    return {row[0].strip("`"): row for row in cells}


def workloads(*kinds: str) -> dict[str, dict]:
    return {o["metadata"]["name"]: o for folder in RENDERS for o in rendered_objects(folder) if o["kind"] in kinds}


def images(body: dict) -> set[str]:
    spec = body["spec"]
    pod = (spec["jobTemplate"]["spec"] if body["kind"] == "CronJob" else spec)["template"]["spec"]
    return {c["image"].split("@")[0].split(":")[0].rsplit("/", 1)[-1] for c in pod["containers"]}


def test_every_workload_has_a_row_and_every_row_a_workload():
    assert set(rows("Services")) == set(workloads("Deployment", "StatefulSet"))
    assert set(rows("Jobs")) == set(workloads("Job", "CronJob"))


def test_each_row_names_the_file_and_the_images():
    bodies = workloads("Deployment", "StatefulSet", "Job", "CronJob")
    for name, row in {**rows("Services"), **rows("Jobs")}.items():
        manifest = ROOT / row[1].strip("`")
        assert manifest.is_file() and re.search(rf"^\s*name: {name}$", manifest.read_text(), re.M), (name, row[1])
        named = {word.rsplit("/", 1)[-1] for word in re.findall(r"`([^`]+)`", row[2])}
        for image in images(bodies[name]):
            assert any(image.endswith(word) for word in named), (name, image, row[2])


def test_every_path_on_the_page_exists():
    for path in re.findall(r"`((?:deploy|docs|db|scripts|api|mcp|ingestor|tests)/[\w./-]+)`", PAGE):
        assert (ROOT / path).exists(), path
