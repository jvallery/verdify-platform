"""Scorecard contract 3 (#1623): one served-band basis on the wire. test_dashboard_db_scorecard.py asks the database.

`isolated_pg` is for other test files: a PostgreSQL server of its own on a private socket, from the binaries that
SCORECARD_TEST_PG_BIN names. It never uses DB_DSN, PGHOST or production credentials.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from verdify_schemas.mcp_responses import ScorecardResponse

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("version", [None, 1, 2])
def test_an_unverified_contract_says_so(version):
    card = ScorecardResponse(scorecard_contract_version=version, compliance_pct=85.8)
    assert card.model_dump()["metric_semantics"]["binary_fields_verified"] is False


def test_contract_3_is_served_band_only_and_zero_survives():
    card = ScorecardResponse.from_metric_rows(
        [
            ("scorecard_contract_version", 3),
            ("planner_score", 6.1),
            ("planner_score_resource_weight_pct", 0),
            ("resource_terms_available", 0),
            ("compliance_pct", 6.1),
            ("temp_compliance_pct", 34.3),
            ("vpd_compliance_pct", 30.8),
            ("heat_stress_h", 0),
        ]
    )
    evidence = json.loads(card.model_dump_json())
    assert evidence["compliance_pct"] == evidence["planner_score"] == 6.1
    assert evidence["temp_compliance_pct"] == 34.3
    assert evidence["vpd_compliance_pct"] == 30.8
    assert evidence["heat_stress_h"] == 0
    assert evidence["cold_stress_h"] is None
    assert not any("graded" in key or "observed_minute" in key for key in evidence)
    semantics = evidence["metric_semantics"]
    assert semantics["coverage_status"] == "unverified"
    assert semantics["target_basis"] == "served_house_band_audit_rows"
    assert semantics["planner_score_basis"] == "compliance_pct_100pct_weight"
    for key in ("fixed_sensor_panel", "center_probe_measured", "crop_outcome_eligible"):
        assert semantics[key] is False


def test_retired_graded_metrics_are_rejected():
    for metric in ("compliance_v2_attributable_pct", "graded_temp_compliance_pct", "graded_vpd_high_stress_h"):
        with pytest.raises(ValueError):
            ScorecardResponse.from_metric_rows([("scorecard_contract_version", 3), (metric, 85.8)])


@pytest.fixture
def isolated_pg(tmp_path, *, preload=None):
    bin_dir = os.environ.get("SCORECARD_TEST_PG_BIN")
    if not bin_dir:
        pytest.skip("set SCORECARD_TEST_PG_BIN to run isolated PostgreSQL proof")
    # Socket path must fit the Unix 108-byte limit; pytest tmp_path can be long.
    import tempfile

    cluster = Path(tempfile.mkdtemp(prefix="scorecard-pg-"))
    pg_bin = Path(bin_dir)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["LC_ALL"] = "C"
    assert preload in (None, "timescaledb")
    server_options = (
        "" if preload is None else " -c shared_preload_libraries=timescaledb -c timescaledb.telemetry_level=off"
    )

    def run(args, **kwargs):
        result = subprocess.run(args, env=env, text=True, capture_output=True, timeout=60, **kwargs)
        assert result.returncode == 0, result.stderr  # only our synthetic local fixture
        return result

    started = False
    try:
        run(
            [
                str(pg_bin / "initdb"),
                "-D",
                str(cluster / "data"),
                "-U",
                "scorecard_fixture",
                "--auth-local=trust",
                "--auth-host=reject",
                "--no-locale",
                "--encoding=UTF8",
            ]
        )
        run(
            [
                str(pg_bin / "pg_ctl"),
                "-D",
                str(cluster / "data"),
                "-l",
                str(cluster / "server.log"),
                "-o",
                f"-k {cluster} -c listen_addresses='' -p 55472{server_options}",
                "-w",
                "start",
            ]
        )
        started = True

        def query(sql):
            result = run(
                [
                    str(pg_bin / "psql"),
                    "-X",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-h",
                    str(cluster),
                    "-p",
                    "55472",
                    "-U",
                    "scorecard_fixture",
                    "-d",
                    "postgres",
                    "-qAt",
                ],
                input=sql,
            )
            return result.stdout.strip()

        yield query
    finally:
        if started:
            run([str(pg_bin / "pg_ctl"), "-D", str(cluster / "data"), "-m", "fast", "-w", "stop"])
        # Only this fixture's generated cluster, never an existing DB/workspace.
        shutil.rmtree(cluster)
