"""Fail closed if the attended firmware builder regains a mutable image."""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "deploy/k8s/components/firmware-builder/firmware-builder.yaml"
FLASHER = ROOT / "deploy/k8s/components/firmware-builder/firmware-flasher.yaml"
# ESPHome 2026.11.1 (#1990): the compile check's job image, built by ci/esphome-ci.Dockerfile on the upstream
# index below, with PlatformIO 6.1.19 and the firmware's platform baked in.
ESPHOME_IMAGE = (
    "registry.vallery.net/verdifyconsultancy/verdify-esphome-ci"
    "@sha256:5eacff87fde65a5d0e387f6cd3efbbdea8eae66d155e41d2f23ede5d9b3edf65"
)
COSIGN_IMAGE = (
    "registry.vallery.net/jvallery/mirror-ghcr-io-sigstore-cosign-cosign:v3.1.6-513fd126c428"
    "@sha256:513fd126c4287646111bd8e40c52ec2f49d81e7a1021ee09cef3e456c359812e"
)
UPSTREAM_INDEX = "eb1a5383cb1ce62df8683d7d728deaa5d8d78f0de0c6dccc9e3215cda53a1c6f"
PATCH_LINE = "Verified Verdify fallible DeferredBatch/overflow patch for ESPHome${ESPHOME_VERSION}"


def cronjob(path: Path) -> dict:
    return next(
        document for document in yaml.safe_load_all(path.read_text()) if document and document.get("kind") == "CronJob"
    )


def test_firmware_builder_uses_the_qualified_immutable_esphome_image() -> None:
    cronjob = next(
        document
        for document in yaml.safe_load_all(MANIFEST.read_text())
        if document and document.get("kind") == "CronJob"
    )
    containers = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"]
    builder = next(container for container in containers if container["name"] == "builder")

    assert builder["image"] == ESPHOME_IMAGE
    assert cronjob["spec"]["suspend"] is True
    assert not any(entry["name"] == "FLASH" for entry in builder["env"])


def test_builder_project_resolves_the_tracked_platformio_pre_scripts() -> None:
    cronjob = next(
        document
        for document in yaml.safe_load_all(MANIFEST.read_text())
        if document and document.get("kind") == "CronJob"
    )
    builder = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]
    data = next(entry["value"] for entry in builder["env"] if entry["name"] == "ESPHOME_DATA_DIR")
    project = posixpath.join(data, "build/greenhouse")
    scripts = re.findall(r"^\s*- pre:(.+)$", (ROOT / "firmware/greenhouse.yaml").read_text(), re.MULTILINE)
    assert scripts
    for script in scripts:
        resolved = posixpath.normpath(posixpath.join(project, script))
        assert resolved.startswith("/work/firmware/"), resolved
        assert (ROOT / resolved.removeprefix("/work/")).is_file(), resolved


def test_builder_compiles_2026_11_1_on_platformio_and_requires_the_patch_line() -> None:
    builder = cronjob(MANIFEST)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]
    script = builder["args"][0]
    env = {entry["name"]: entry.get("value") for entry in builder["env"]}
    assert 'test "${ESPHOME_VERSION}" = "2026.11.1"' in script
    compiles = [line.strip() for line in script.splitlines() if "esphome " in line and " compile " in line]
    assert compiles == [
        'esphome --toolchain platformio -s fw_version "${FW_VERSION}" compile greenhouse.yaml 2>&1 | tee /tmp/compile.log'
    ]
    assert f'grep -qF "{PATCH_LINE}" /tmp/compile.log' in script
    # The baked platform of the job image, not a per-Job download.
    assert env["PLATFORMIO_CORE_DIR"] == "/opt/verdify-platformio"
    assert f'--toolchain "{ESPHOME_IMAGE}"' in script
    dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
    assert f"esphome@sha256:{UPSTREAM_INDEX}" in dockerfile and "platformio==6.1.19" in dockerfile


def test_every_esphome_container_runs_the_one_toolchain_image() -> None:
    images = []
    for path in (MANIFEST, FLASHER):
        spec = cronjob(path)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        images += [
            c["image"] for c in spec.get("initContainers", []) + spec["containers"] if "cosign" not in c["image"]
        ]
    assert images == [ESPHOME_IMAGE] * 3


def test_suspended_jobs_sign_and_verify_with_the_same_pinned_cosign() -> None:
    for path, group, name in ((MANIFEST, "containers", "signer"), (FLASHER, "initContainers", "verify-signature")):
        job = cronjob(path)["spec"]
        assert job["suspend"] is True
        containers = job["jobTemplate"]["spec"]["template"]["spec"][group]
        assert [c["image"] for c in containers if c["name"] == name] == [COSIGN_IMAGE]


def test_firmware_register_matches_pinned_images() -> None:
    register = json.loads((ROOT / "version-register.json").read_text())
    installed = {row["component"]: row["installed"] for row in register["components"] if "installed" in row}
    for component in ("esphome", "verdify-esphome-ci"):
        assert installed[component]["digest"] == ESPHOME_IMAGE.split("@")[1]
    assert installed["cosign"]["version"] == "v3.1.6"
    assert installed["cosign"]["digest"] == COSIGN_IMAGE.split("@")[1]
