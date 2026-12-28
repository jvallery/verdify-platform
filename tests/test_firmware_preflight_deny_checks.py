"""#390: the firmware preflight denies a release on wrong topology, impossible
cycling and stale outdoor inputs.

The preflight runs against a stub `psql` that answers each query by its
content, in a folder that also holds a last-good rollback file: with clean
inputs the preflight passes, so a refusal comes from the check under test alone.
No database is touched.
"""

import hashlib
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = REPO_ROOT / "scripts" / "firmware-deploy-preflight.sh"

STUB = textwrap.dedent(
    r"""
    #!/usr/bin/env bash
    q="${@: -1}"
    case "$q" in
      *"preflight:topology"*) printf '%s\n' "$STUB_TOPOLOGY" ;;
      *"preflight:cycling"*) printf '%s\n' "$q" > "$HOME/cycling.sql"; printf '%s\n' "$STUB_CYCLING" ;;
      *"preflight:outdoor"*) printf '%s\n' "$STUB_OUTDOOR" ;;
      *"preflight:law-heartbeat"*) printf '%s\n' "$STUB_LAW_AGE" ;;
      *"preflight:law-dr"*) printf '%s\n' "$STUB_LAW_DR" ;;
      *"preflight:source-of-outdoor"*) printf '%s\n' "$STUB_OUTDOOR_SOURCE" ;;
      *"FROM climate_action_log"*"concat_ws"*) printf '%s\n' "$STUB_ACTION_PROOF" ;;
      *"FROM alert_log WHERE disposition"*) echo "$STUB_ALERTS" ;;
      *"to_regclass"*) echo 1 ;;
      *"FROM climate WHERE"*) printf '%s\n' "$STUB_CLIMATE_AGE" ;;
      *"EXTRACT(EPOCH"*) echo 30 ;;
      *"weather_forecast"*) echo 70 ;;
      *"INSERT INTO alert_log"*) : ;;
      *) echo "" ;;
    esac
    """
).lstrip()


def run_preflight(
    tmp_path,
    topology="",
    cycling="",
    outdoor="ok",
    law_age="",
    outdoor_source="",
    action_proof="",
    law_dr="none",
    alerts="0",
    climate_age="30",
):
    artifacts = tmp_path / "firmware" / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "last-good.ota.bin").write_bytes(b"offline test image")
    (artifacts / "last-good.sha256").write_text(hashlib.sha256(b"offline test image").hexdigest() + "\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "psql"
    stub.write_text(STUB)
    stub.chmod(0o755)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DB_", "PG", "VERDIFY_DB", "ALLOW_FIRMWARE", "FIRMWARE_"))
    }
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '/usr/bin:/bin')}",
            "VERDIFY_DB_BACKEND": "dsn",
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "5432",
            "FIRMWARE_OTA_FREEZE_OVERRIDE_LOG": str(tmp_path / "override.log"),
            "HOME": str(tmp_path),
            "STUB_TOPOLOGY": topology,
            "STUB_CYCLING": cycling,
            "STUB_OUTDOOR": outdoor,
            "STUB_LAW_AGE": law_age,
            "STUB_LAW_DR": law_dr,
            "STUB_OUTDOOR_SOURCE": outdoor_source,
            "STUB_ACTION_PROOF": action_proof,
            "STUB_ALERTS": alerts,
            "STUB_CLIMATE_AGE": climate_age,
        }
    )
    return subprocess.run(
        ["bash", str(PREFLIGHT)], capture_output=True, text=True, timeout=60, cwd=str(tmp_path), env=env
    )


def test_all_three_checks_pass_on_clean_inputs(tmp_path):
    res = run_preflight(tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "✓ Irrigation topology confirmed" in res.stdout, res.stdout + res.stderr
    assert "✓ Relay cycling within the dwell bound" in res.stdout
    assert "✓ Outdoor (Tempest) inputs fresh on the controller" in res.stdout


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"alerts": "1"}, "1 unresolved critical/legacy-high alert(s)"),
        ({"climate_age": "301"}, "Climate telemetry stale or missing (301s)"),
        ({"climate_age": ""}, "Climate telemetry stale or missing (no datas)"),
        ({"topology": "device_program_mismatch"}, "Irrigation topology not confirmed (device_program_mismatch)"),
        ({"topology": "push_rejected:hash"}, "Irrigation topology not confirmed (push_rejected:hash)"),
        ({"cycling": "heat1=20>13"}, "Impossible relay cycling in the last hour (heat1=20>13 starts)"),
        (
            {"outdoor": "device_reports_stale"},
            "Outdoor (Tempest) inputs stale on the controller (device_reports_stale)",
        ),
        ({"outdoor": ""}, "Outdoor (Tempest) inputs stale on the controller (query_failed)"),
    ],
)
def test_each_check_denies_the_release(tmp_path, kwargs, message):
    res = run_preflight(tmp_path, **kwargs)
    assert res.returncode != 0
    assert message in res.stderr, res.stdout + res.stderr


# ── #1633 package 4.1: the law's state record and outdoor source are the gate's proof once they exist ──────


def test_a_fresh_law_state_record_is_the_decision_proof_and_the_action_log_is_not_read(tmp_path):
    res = run_preflight(tmp_path, law_age="45", action_proof="climate_action,priority_axis")
    assert "✓ Climate law state record fresh (45s): controller-decision proof" in res.stdout, res.stdout + res.stderr
    assert "Climate action log proof" not in res.stdout + res.stderr


@pytest.mark.parametrize("law_dr", ["no_temperature", "humidity_invalid"])
def test_a_law_state_record_with_invalid_inputs_refuses_the_flash(tmp_path, law_dr):
    res = run_preflight(tmp_path, law_age="45", law_dr=law_dr)
    assert f"Climate law reports {law_dr}" in res.stdout + res.stderr
    assert res.returncode != 0


@pytest.mark.parametrize("law_age", ["", "121"])
def test_without_a_fresh_state_record_the_action_log_still_gates(tmp_path, law_age):
    res = run_preflight(tmp_path, law_age=law_age, action_proof="climate_action")
    assert "Climate action log proof incomplete (climate_action)" in res.stdout + res.stderr
    assert res.returncode != 0
    clean = run_preflight(tmp_path, law_age=law_age)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "✓ Climate action log proof complete" in clean.stdout


@pytest.mark.parametrize("source", ["station", "intake"])
def test_the_reported_outdoor_source_passes_the_outdoor_gate(tmp_path, source):
    res = run_preflight(tmp_path, outdoor_source=source, outdoor="device_reports_stale")
    assert f"✓ Outdoor inputs on the controller: {source}" in res.stdout, res.stdout + res.stderr
    assert res.returncode == 0


def test_an_outdoor_source_of_none_is_outdoor_blind(tmp_path):
    res = run_preflight(tmp_path, outdoor_source="none")
    assert "The controller reports no outdoor reading (outdoor_source=none)" in res.stdout + res.stderr
    assert res.returncode != 0


def test_cycling_bound_is_the_laws_compiled_relay_times(tmp_path):
    """C-m8 (package 4.3): the bound comes from verdify_schemas/climate_law.yaml, not the retired min_* readbacks."""
    import yaml

    res = run_preflight(tmp_path)
    assert "✓ Relay cycling within the dwell bound" in res.stdout, res.stdout + res.stderr
    sql = (tmp_path / "cycling.sql").read_text()
    assert "setpoint_snapshot" not in sql and "min_" not in sql
    law = yaml.safe_load((REPO_ROOT / "verdify_schemas" / "climate_law.yaml").read_text())
    flat = {k: v for group in law.values() if isinstance(group, dict) for k, v in group.items() if isinstance(v, dict)}
    for family in ("heat", "fan", "fog", "vent"):
        on_s, off_s = flat[f"{family}_min_on_s"]["value"], flat[f"{family}_min_off_s"]["value"]
        assert f"('{family}',{on_s},{off_s})" in sql
