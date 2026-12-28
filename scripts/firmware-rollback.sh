#!/usr/bin/env bash
# firmware-rollback.sh — Flash a previously-saved OTA binary back to the ESP32.
#
# FW-15 (Sprint 17). Invoked automatically by `make firmware-deploy` when
# post-deploy `sensor-health` fails, and runnable manually via
# `make firmware-rollback`.
#
# Uses ESPHome's espota2 module directly (the same transport esphome
# upload uses) to flash an arbitrary .ota.bin over the network without
# recompiling. By default, the rollback target is this repo worktree's
# firmware/artifacts/last-good.ota.bin, promoted explicitly (no minimum wait).

set -uo pipefail

REPO_ROOT="${REPO_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
ROLLBACK_BIN="${1:-$REPO_ROOT/firmware/artifacts/last-good.ota.bin}"
ESP32_HOST="${ESP32_HOST:?export ESP32_HOST, the address of the controller}"
ESP32_OTA_PORT="${ESP32_OTA_PORT:-3232}"
# The OTA password: OTA_PW, or ota_password of the operator's secrets.yaml. That is the file (SECRETS_SRC) that
# scripts/firmware-esphome-worktree.sh compiled and uploaded with, so it opens the build that this script replaces.
OTA_PW="${OTA_PW:-}"
SECRETS_YAML="${SECRETS_YAML:-${SECRETS_SRC:-/srv/greenhouse/esphome/secrets.yaml}}"
LOG="${FIRMWARE_ROLLBACK_LOG:-/var/local/verdify/state/firmware-rollback.log}"
mkdir -p "$(dirname "$LOG")"

exec > >(tee -a "$LOG") 2>&1

echo ""
echo "══════════════════════════════════════════════════════════════"
echo "  FIRMWARE ROLLBACK  —  $(date '+%Y-%m-%dT%H:%M:%S%z')"
echo "══════════════════════════════════════════════════════════════"
echo "  Target: $ESP32_HOST:$ESP32_OTA_PORT"
echo "  Binary: $ROLLBACK_BIN"

if [[ ! -f "$ROLLBACK_BIN" ]]; then
    echo "  ✗ Rollback binary not found — cannot auto-roll-back."
    echo "  MANUAL RECOVERY: re-run previous commit's firmware-deploy,"
    echo "                   or flash a known good build over the serial console."
    exit 1
fi

# The bytes are always compared: with FIRMWARE_ROLLBACK_SHA256, or with the hash that the promotion to last-good
# recorded beside the binary.
expected_sha="${FIRMWARE_ROLLBACK_SHA256:-$(cat "${ROLLBACK_BIN%.ota.bin}.sha256" 2>/dev/null)}"
if [[ ! "$expected_sha" =~ ^[0-9a-f]{64}$ ]]; then
    echo "  ✗ Missing or invalid expected rollback SHA-256; refusing OTA."
    echo "    Export FIRMWARE_ROLLBACK_SHA256 (firmware.ota.bin in the release's manifest or SHA256SUMS)."
    exit 1
fi
actual_sha="$(sha256sum "$ROLLBACK_BIN" | awk '{print $1}')"
if [[ "$actual_sha" != "$expected_sha" ]]; then
    echo "  ✗ Rollback binary SHA-256 mismatch; refusing OTA."
    exit 1
fi
echo "  ✓ Rollback binary SHA-256 verified."

# An interpreter with ESPHome: FIRMWARE_PYTHON, else the repository's .venv, else python3 on PATH.
FIRMWARE_PYTHON="${FIRMWARE_PYTHON:-}"
if [[ -z "$FIRMWARE_PYTHON" ]]; then
    if [[ -x .venv/bin/python ]]; then
        FIRMWARE_PYTHON=.venv/bin/python
    elif command -v python3 >/dev/null 2>&1; then
        FIRMWARE_PYTHON=python3
    else
        FIRMWARE_PYTHON="$(command -v python3 || command -v python)"
    fi
fi
# The value is never printed. YAML reads it, because the file may quote it or not.
if [[ -z "$OTA_PW" ]]; then
    if [[ ! -f "$SECRETS_YAML" ]]; then
        echo "  ✗ No OTA_PW env and secrets.yaml not found at $SECRETS_YAML"
        echo "    Set SECRETS_SRC to the secrets.yaml that the upload used. Cannot roll back without it."
        exit 1
    fi
    OTA_PW="$("$FIRMWARE_PYTHON" -c '
import sys, yaml
with open(sys.argv[1], encoding="utf-8") as settings:
    print((yaml.safe_load(settings) or {}).get("ota_password") or "")
' "$SECRETS_YAML" 2>/dev/null)"
fi
if [[ -z "$OTA_PW" ]]; then
    echo "  ✗ Could not resolve ota_password (OTA_PW env or $SECRETS_YAML)"
    exit 1
fi

echo "  Flashing previous binary via ESPHome OTA protocol..."
export OTA_PW
"$FIRMWARE_PYTHON" - "$ESP32_HOST" "$ESP32_OTA_PORT" "$ROLLBACK_BIN" <<'PYEOF'
import os
import sys
from pathlib import Path
from esphome import espota2

host, port, binary = sys.argv[1:]
rc, version = espota2.run_ota(
    remote_host=host,
    remote_port=int(port),
    password=os.environ["OTA_PW"],
    filename=Path(binary),
)
sys.exit(rc)
PYEOF

RC=$?
if [[ $RC -eq 0 ]]; then
    echo "  ✓ Rollback successful. Previous firmware flashed."
    echo "  Wait 60s, then run 'make sensor-health' to verify recovery."
    exit 0
else
    echo "  ✗ Rollback failed (espota rc=$RC). ESP32 may still be on the"
    echo "    bad firmware. Try manual retry: make firmware-rollback"
    echo "    If that fails, serial-flash via USB."
    exit $RC
fi
