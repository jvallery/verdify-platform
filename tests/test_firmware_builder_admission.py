"""Security regressions for the suspended builder; never invoke a build or device."""

from __future__ import annotations

import ipaddress
import os
import subprocess
from pathlib import Path

import pytest
import yaml

MANIFEST = Path(__file__).resolve().parents[1] / "deploy/k8s/components/firmware-builder/firmware-builder.yaml"


def documents():
    return list(yaml.safe_load_all(MANIFEST.read_text()))


def builder():
    job = next(d for d in documents() if d["kind"] == "CronJob")
    return job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]


@pytest.mark.parametrize("revision", ["", "main", "v2026.1", "a" * 12, "A" * 40, "a" * 39 + ";", "-help"])
def test_mutable_or_malformed_revision_fails_before_clone(revision):
    # YAML removes the block's indentation; execute only admission, never git.
    prefix = builder()["args"][0].split('echo "[builder] cloning', 1)[0]
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", prefix], env={**os.environ, "FW_REVISION": revision}, capture_output=True
    )
    assert result.returncode == 64


def test_exact_commit_passes_admission_and_checkout_is_verified():
    script = builder()["args"][0]
    prefix = script.split('echo "[builder] cloning', 1)[0]
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", prefix],
        env={**os.environ, "FW_REVISION": "0123456789abcdef" * 2 + "01234567"},
        capture_output=True,
    )
    assert result.returncode == 0
    assert 'git checkout --detach -q "${FW_REVISION}"' in script
    assert 'test "$(git rev-parse HEAD)" = "${FW_REVISION}"' in script
    assert next(e for e in builder()["env"] if e["name"] == "FW_REVISION")["value"] == ""


def test_builder_private_networks_and_device_are_excluded():
    policy = next(d for d in documents() if d["kind"] == "NetworkPolicy")
    public, dns = policy["spec"]["egress"]
    block = public["to"][0]["ipBlock"]
    exceptions = [ipaddress.ip_network(n) for n in block["except"]]
    assert block["cidr"] == "0.0.0.0/0"
    assert public["ports"] == [{"port": 443, "protocol": "TCP"}]
    for address in [
        "10.42.0.1",
        *(str(ipaddress.ip_network(n)[-2]) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")),
        "169.254.169.254",
        "100.64.0.1",
        "127.0.0.1",
        "224.0.0.1",
    ]:
        assert any(ipaddress.ip_address(address) in network for network in exceptions)
    assert dns["to"] == [
        {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
        }
    ]
    assert sorted((p["port"], p["protocol"]) for p in dns["ports"]) == [(53, "TCP"), (53, "UDP")]


def test_secrets_are_escaped_and_checked_before_the_archive_and_the_signature():
    script = builder()["args"][0]
    assert "<<SECRETS" not in script
    assert "${WIFI_PASSWORD}" not in script and "${OTA_PASSWORD}" not in script
    write = script.index("firmware_release.py secrets-yaml --output /work/firmware/secrets.yaml")
    compile_step = script.index("esphome -s fw_version")
    correction = script.index("components/api_batch_patch/patch.py")
    check = script.index("firmware_release.py check-credentials")
    archive = script.index('bash scripts/archive-firmware-artifacts.sh "${FW_VERSION}"')
    manifest = script.index("firmware_release.py manifest")
    assert write < compile_step < correction < check < archive < manifest
    assert '--main-cpp "${ESPHOME_DATA_DIR}/build/greenhouse/src/main.cpp"' in script
    assert '--binary "${BUILD_DIR}/firmware.ota.bin"' in script


def test_archive_format_is_checked_before_a_build_but_not_for_recovery(tmp_path):
    script = builder()["args"][0]
    start = script.index('test "$(bash scripts/archive-firmware-artifacts.sh --format-version)"')
    end = script.index("SHORT_SHA=", start)
    assert end < script.index("firmware_release.py secrets-yaml")
    gate = script[start:end]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    archive = scripts / "archive-firmware-artifacts.sh"
    root = MANIFEST.parents[4]
    # The old archive admission rejects the leading dash before creating anything.
    archive.write_text('[[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || exit 2\nexit 99\n')
    assert subprocess.run(["bash", "-euc", gate], cwd=tmp_path, capture_output=True).returncode == 64
    archive.write_text((root / "scripts/archive-firmware-artifacts.sh").read_text())
    assert subprocess.run(["bash", "-euc", gate], cwd=tmp_path, capture_output=True).returncode == 0
    for path in (MANIFEST.with_name("firmware-flasher.yaml"), root / "scripts/firmware-rollback.sh"):
        assert "--format-version" not in path.read_text()
