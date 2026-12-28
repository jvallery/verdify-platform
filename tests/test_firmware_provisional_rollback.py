"""The provisional rollback path must verify bytes before any OTA attempt."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _rollback(
    tmp_path: Path, *, expected_sha: str, ota_credential: str, mock_interpreter: Path | None = None, **more: str
) -> subprocess.CompletedProcess[str]:
    candidate = tmp_path / "candidate.ota.bin"
    candidate.write_bytes(b"offline test candidate; never an ESP32 image")
    environment = os.environ.copy()
    environment.update(
        {
            "ESP32_HOST": "127.0.0.1",
            "FIRMWARE_ROLLBACK_LOG": str(tmp_path / "rollback.log"),
            "FIRMWARE_ROLLBACK_SHA256": expected_sha,
            "OTA_PW": ota_credential,
            "SECRETS_YAML": str(tmp_path / "absent-secrets.yaml"),
        }
    )
    if mock_interpreter is not None:
        environment["FIRMWARE_PYTHON"] = str(mock_interpreter)
        environment["FIRMWARE_MOCK_STDIN"] = str(tmp_path / "ota-python-source.txt")
    environment.update(more)
    return subprocess.run(
        ["bash", "scripts/firmware-rollback.sh", str(candidate)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_wrong_provisional_sha_refuses_ota(tmp_path: Path) -> None:
    result = _rollback(tmp_path, expected_sha="0" * 64, ota_credential="offline-placeholder")
    assert result.returncode != 0
    assert "SHA-256 mismatch; refusing OTA" in result.stdout
    assert "Flashing previous binary" not in result.stdout


@pytest.mark.parametrize("record", [None, "", "0" * 64, "right"])
def test_without_a_given_sha_the_recorded_one_decides(tmp_path: Path, record: str | None) -> None:
    mock = tmp_path / "mock-python"
    mock.write_text('#!/bin/sh\ncat > "$FIRMWARE_MOCK_STDIN"\n')
    mock.chmod(0o700)
    if record is not None:
        right = hashlib.sha256(b"offline test candidate; never an ESP32 image").hexdigest()
        (tmp_path / "candidate.sha256").write_text((right if record == "right" else record) + "\n")
    result = _rollback(tmp_path, expected_sha="", ota_credential="offline-placeholder", mock_interpreter=mock)
    assert (result.returncode == 0) == (record == "right"), result.stdout
    assert (tmp_path / "ota-python-source.txt").exists() == (record == "right")
    assert ("refusing OTA" in result.stdout) == (record != "right")


def test_matching_provisional_sha_still_requires_ota_credential(tmp_path: Path) -> None:
    expected = hashlib.sha256(b"offline test candidate; never an ESP32 image").hexdigest()
    result = _rollback(tmp_path, expected_sha=expected, ota_credential="")
    assert result.returncode != 0
    assert "Rollback binary SHA-256 verified" in result.stdout
    assert "No OTA_PW env" in result.stdout
    assert "Flashing previous binary" not in result.stdout


@pytest.mark.parametrize("line", ["ota_password: offline-marker", 'ota_password: "offline-marker"  # note'])
def test_the_credential_comes_from_the_file_that_the_upload_used(tmp_path: Path, line: str) -> None:
    """`make firmware-deploy` hands its SECRETS_SRC on to the automatic rollback and reads no Secret of the cluster."""
    settings = tmp_path / "settings.yaml"
    settings.write_text(f"wifi_ssid: fixture\n{line}\n")
    mock = tmp_path / "mock-python"
    mock.write_text(
        f'#!/bin/sh\nif [ "$1" = -c ]; then exec {sys.executable} "$@"; fi\n'
        'cat > /dev/null; printf %s "$OTA_PW" > "$FIRMWARE_MOCK_STDIN"\n'
    )
    mock.chmod(0o700)
    expected = hashlib.sha256(b"offline test candidate; never an ESP32 image").hexdigest()
    sources = {"SECRETS_YAML": "", "SECRETS_SRC": str(settings)}
    result = _rollback(tmp_path, expected_sha=expected, ota_credential="", mock_interpreter=mock, **sources)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ota-python-source.txt").read_text() == "offline-marker"
    assert "offline-marker" not in result.stdout + result.stderr


def test_only_the_password_rotation_reads_a_secret_of_the_cluster() -> None:
    """The rotation has to compare values, so it is the one stated case. Everything else reads names at most."""
    files = subprocess.check_output(["git", "ls-files", "Makefile", "scripts"], cwd=ROOT, text=True).split()
    readers = {
        name
        for name in files
        if re.search(r"\bget\s+secrets?\b", (ROOT / name).read_text(encoding="utf-8", errors="ignore"))
    }
    assert readers == {"scripts/firmware-ota-password-rotate.sh"}


def test_ota_credential_is_not_interpolated_into_python_source(tmp_path: Path) -> None:
    mock = tmp_path / "mock-python"
    mock.write_text('#!/bin/sh\ncat > "$FIRMWARE_MOCK_STDIN"\n')
    mock.chmod(0o700)
    expected = hashlib.sha256(b"offline test candidate; never an ESP32 image").hexdigest()
    marker = "offline-ota-credential-marker"
    result = _rollback(tmp_path, expected_sha=expected, ota_credential=marker, mock_interpreter=mock)
    assert result.returncode == 0
    assert "Rollback binary SHA-256 verified" in result.stdout
    assert marker not in (tmp_path / "ota-python-source.txt").read_text()
