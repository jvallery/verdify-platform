"""The `images:` block of the prod overlay is the only list of the digests that production runs (#2218).

The pin job of build.yml moves its entries, and the metric verdify_release_pin_info reads
the api, mcp, ingestor and migrate ones. Both find an entry by its text, so these tests
keep its shape, and keep every workload on the digest that stands there.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PROD = ROOT / "deploy/k8s/overlays/prod"
KUSTOMIZATION = PROD / "kustomization.yaml"
CANONICAL = "ghcr.io/verdifyconsultancy/"
ZOT = "registry.vallery.net/verdifyconsultancy/"
HOST_IMAGES = (
    "verdify-api",
    "verdify-mcp",
    "verdify-ingestor",
    "verdify-migrate",
    "verdify-setpoint-server",
    "verdify-lab-publisher-k3s",
)
ZERO_DIGEST = "sha256:" + "0" * 64


def _pins() -> dict[str, str]:
    text = KUSTOMIZATION.read_text()
    pins = {}
    for image in HOST_IMAGES:
        entry = rf"^  - name: {re.escape(CANONICAL + image)}\n    newName: {re.escape(ZOT + image)}\n"
        (pins[image],) = re.findall(entry + r"    digest: (sha256:[0-9a-f]{64})$", text, flags=re.M)
    return pins


def _container_images(node: object) -> list[str]:
    images: list[str] = []
    if isinstance(node, dict):
        for key in ("containers", "initContainers"):
            images.extend(container["image"] for container in node.get(key) or [])
        for value in node.values():
            images.extend(_container_images(value))
    elif isinstance(node, list):
        for value in node:
            images.extend(_container_images(value))
    return images


def test_each_host_image_has_one_entry_in_the_shape_that_the_pin_job_moves() -> None:
    images = yaml.safe_load(KUSTOMIZATION.read_text())["images"]
    for image, digest in _pins().items():
        # A second entry could decide instead of this one.
        (entry,) = [row for row in images if image in {row["name"].split("/")[-1], row["newName"].split("/")[-1]}]
        assert entry == {"name": CANONICAL + image, "newName": ZOT + image, "digest": digest}


def test_the_overlay_carries_no_all_zero_digest() -> None:
    """A zero digest matches the shape but cannot be pulled (CI audit 2026-11-16: the
    pin-only light path runs this file, so the guard must not live only elsewhere)."""
    assert ZERO_DIGEST not in KUSTOMIZATION.read_text()


def test_prod_render_runs_only_the_digests_of_the_list() -> None:
    render = subprocess.run(["kustomize", "build", str(PROD)], cwd=ROOT, check=True, text=True, capture_output=True)
    pins = _pins()
    released = set()
    for document in filter(None, yaml.safe_load_all(render.stdout)):
        for ref in _container_images(document):
            image = re.split("[@:]", ref.split("/")[-1])[0]
            if image in pins:
                identity = (document["kind"], document["metadata"]["name"])
                assert ref == f"{ZOT}{image}@{pins[image]}", f"{identity} does not run the digest of the list"
                released.add(image)
    assert released == set(HOST_IMAGES)
