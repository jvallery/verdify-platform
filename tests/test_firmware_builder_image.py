"""Fail closed if the attended firmware builder regains a mutable image."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "deploy/k8s/components/firmware-builder/firmware-builder.yaml"
FLASHER = ROOT / "deploy/k8s/components/firmware-builder/firmware-flasher.yaml"
# The compile check's job image (#1990), built by ci/esphome-ci.Dockerfile. It follows that image after a move.
ESPHOME_IMAGE = (
    "registry.vallery.net/verdifyconsultancy/verdify-esphome-ci"
    "@sha256:2394457fee0e7261d71a3b66cade92f4d55f62a42c8ef1455f0687b2a2c411c0"
)
COSIGN_IMAGE = (
    "registry.vallery.net/jvallery/mirror-ghcr-io-sigstore-cosign-cosign:v3.1.7-311272447182"
    "@sha256:31127244718217cd2d148c59cdc48a4710c9f597134663975243809cb9d873f4"
)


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


def test_builder_compiles_with_the_esp_idf_of_the_image_and_checks_the_api_correction() -> None:
    builder = cronjob(MANIFEST)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]
    script = builder["args"][0]
    env = {entry["name"]: entry.get("value") for entry in builder["env"]}
    assert 'test "${ESPHOME_VERSION}" = "2026.11.1"' in script
    compiles = [line.strip() for line in script.splitlines() if "esphome " in line and " compile " in line]
    assert compiles == ['esphome -s fw_version "${FW_VERSION}" compile greenhouse.yaml']
    # A release is built only with an ESPHome that the compile check accepts too.
    assert '    "2026.11.1": "ghcr.io/esphome/' in (ROOT / "ci/gha/firmware_secretless_compile.py").read_text()
    # The program is part of the revision that is built; without the correction it ends the Job.
    assert 'python3 components/api_batch_patch/patch.py "${ESPHOME_DATA_DIR}/build/greenhouse"' in script
    assert (ROOT / "firmware/components/api_batch_patch/patch.py").is_file()
    assert f'--toolchain "{ESPHOME_IMAGE}"' in script
    # The folder of the job image, not a download in each Job.
    dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
    assert f"ENV ESPHOME_ESP_IDF_PREFIX={env['ESPHOME_ESP_IDF_PREFIX']}\n" in dockerfile


def test_every_esphome_container_runs_the_one_toolchain_image() -> None:
    images = []
    for path in (MANIFEST, FLASHER):
        spec = cronjob(path)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        images += [
            c["image"] for c in spec.get("initContainers", []) + spec["containers"] if "cosign" not in c["image"]
        ]
    assert images == [ESPHOME_IMAGE] * 3


def test_builder_work_is_bounded_memory_with_a_compile_budget() -> None:
    pod = cronjob(MANIFEST)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    work = next(volume for volume in pod["volumes"] if volume["name"] == "work")
    assert work["emptyDir"] == {"medium": "Memory", "sizeLimit": "2Gi"}
    builder = next(container for container in pod["initContainers"] if container["name"] == "builder")
    assert {"name": "work", "mountPath": "/work"} in builder["volumeMounts"]
    # Include the full work-volume allowance in both the request and the limit.
    assert builder["resources"]["requests"]["memory"] == "4Gi"
    assert builder["resources"]["limits"]["memory"] == "6Gi"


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
    assert installed["cosign"]["version"] == "v3.1.7"
    assert installed["cosign"]["digest"] == COSIGN_IMAGE.split("@")[1]
