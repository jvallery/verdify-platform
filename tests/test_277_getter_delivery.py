"""Exact277 delivery/authority source contracts; no native database or grants.

Native measurement establishes the fingerprints. These tests exercise runner
refusal and preserve historical276; they do not claim native277 bootstrap proof.
"""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename, directory=None):
    spec = importlib.util.spec_from_file_location(name, (directory or ROOT / "scripts") / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


c0 = load("getter277_delivery", "c0-migration-delivery.py")
six = load("getter277_six", "bootstrap-six-runtime-roles.py")
maintenance = load("getter277_maintenance", "bootstrap-maintenance-runtime-roles.py")
# The helpers as qualified before #2073 guarded the retired duties' predicates. The two chain tests below bind the
# historical 276 helper to them; test_six_runtime_role_bootstrap.py and test_maintenance_runtime_boundaries.py bind
# them to the current helpers.
QUALIFIED = ROOT / "tests/fixtures/runtime-bootstrap-329"
qualified_six = load("getter277_qualified_six", "bootstrap-six-runtime-roles.py", QUALIFIED)
qualified_maintenance = load("getter277_qualified_maintenance", "bootstrap-maintenance-runtime-roles.py", QUALIFIED)
MCP = "1cd20508c9196bf9758d7df40ae699e6b83aefccb91a4c5242492f7993f6eb02"
MIGRATION_SHA = "a8a0bc063bd655d2e96dd3d424768169edb4ea714c7a1b51dca2b41cc39b29a1"


def later(last=277):
    return [c0.SUCCESSOR_254] + [getattr(c0, f"SUCCESSOR_{n}") for n in range(255, last + 1)]


def test_exact_migration_and_cross_consumer_fingerprints():
    raw = (ROOT / "db/migrations" / c0.SUCCESSOR_277).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_277_SHA256 == six.GETTER_MIGRATION[2] == MIGRATION_SHA
    assert six.GETTER_MIGRATION[:2] == (277, c0.SUCCESSOR_277)
    assert c0.SUCCESSOR_277_MCP_DIGEST == six.SUCCESSOR_277["mcp"] == MCP
    assert (
        c0.SUCCESSOR_277_DIGESTS
        == c0.SUCCESSOR_276_DIGESTS
        == {
            "verdify_api_runtime_login": six.SUCCESSOR_277["api"],
            "verdify_ingestor_runtime_login": six.SUCCESSOR_277["ingestor"],
        }
    )
    files = {getattr(c0, f"SUCCESSOR_{n}"): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in range(255, 278)}
    c0.reviewed_post_254(later(), files)
    with pytest.raises(c0.DeliveryError, match="277 successor source drift"):
        c0.reviewed_post_254(later(), {**files, c0.SUCCESSOR_277: "0" * 64})


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows + ["278-unreviewed.sql"],
        lambda rows: rows[:-2] + rows[-1:],
        lambda rows: rows[:-1] + ["277-other.sql"],
        lambda rows: rows[:-2] + list(reversed(rows[-2:])),
    ],
)
def test_unknown_missing_or_reordered_successor_is_refused(mutate):
    with pytest.raises(c0.DeliveryError, match="unreviewed"):
        c0.reviewed_post_254(mutate(later()))


def states(mcp=MCP):
    api, ingestor = six.SUCCESSOR_277["api"], six.SUCCESSOR_277["ingestor"]
    ordinary = dict(
        api=api,
        api_receipt=api,
        ingestor=ingestor,
        ingestor_receipt=ingestor,
        receipt_count=2,
        column_update=True,
        table_update=False,
    )
    mcp_state = dict(
        mcp=mcp,
        mcp_receipt=mcp,
        mcp_login=True,
        mcp_arm_read=False,
        mcp_experiment_read=False,
        outcome_scorecard=True,
        outcome_scorecard_exec=True,
        outcome_band_exec=True,
        outcome_season_exec=True,
        outcome_zone_exec=True,
        outcome_anchor_read=True,
        outcome_profile_read=True,
    )
    return ordinary, mcp_state


def verify(monkeypatch, ordinary, mcp_state, *, last=277):
    outputs = iter(["a" * 64, json.dumps(ordinary), json.dumps(mcp_state)])
    sqls = []

    def fake_psql(sql, environment):
        assert sql.startswith("BEGIN READ ONLY;") and sql.rstrip().endswith("COMMIT;")
        sqls.append(sql)
        return next(outputs)

    monkeypatch.setattr(c0, "psql", fake_psql)
    c0.verify_post_249(
        {"version": c0.transition.RESOURCE_VERSION, "predecessor_ledger_sha256": "a" * 64}, {}, later=later(last)
    )
    assert len(sqls) == 3


def test_real_runner_selects_measured277_and_preserves276(monkeypatch):
    verify(monkeypatch, *states())
    verify(monkeypatch, *states(c0.SUCCESSOR_276_MCP_DIGEST), last=276)


@pytest.mark.parametrize(
    "target,key,value",
    [
        ("mcp", "mcp", c0.SUCCESSOR_276_MCP_DIGEST),
        ("mcp", "mcp_receipt", c0.SUCCESSOR_276_MCP_DIGEST),
        ("mcp", "mcp", "0" * 64),
        ("mcp", "mcp_arm_read", True),
        ("ordinary", "api_receipt", "0" * 64),
        ("ordinary", "ingestor", "0" * 64),
    ],
)
def test_mixed_old_unknown_or_extra_authority_is_refused(monkeypatch, target, key, value):
    ordinary, mcp_state = states()
    (ordinary if target == "ordinary" else mcp_state)[key] = value
    with pytest.raises(c0.DeliveryError, match="boundary is not exact"):
        verify(monkeypatch, ordinary, mcp_state)


def test_277_retains_every276_authority_predicate_and_binds_exact_successor():
    historical = load(
        "getter277_historical_six", "bootstrap-six-runtime-roles.py", ROOT / "tests/fixtures/runtime-bootstrap-276"
    )
    assert qualified_six.sealed_sql_276() == historical.sealed_sql_276()
    assert hashlib.sha256(qualified_six.sealed_sql_276().encode()).hexdigest() == (
        "02954dcc43d8dda1841563b14bb4139832035561c6102d96e2f2d71e1236964a"
    )
    assert qualified_six.admin_role_contract_sql() == historical.admin_role_contract_sql()
    profile = qualified_six.seal_profile_sql(277, qualified_six.SUCCESSOR_277)
    assert "WHERE source='db/migrations')=277" in profile
    assert profile.count(MCP) == 2  # independently bound computed and stored seal
    predecessor_profile = qualified_six.seal_profile_sql(276, qualified_six.SUCCESSOR_275)
    expected = "(" + qualified_six.sealed_sql_276().replace(predecessor_profile, profile, 1)
    expected += " AND " + qualified_six.ledger_row_sql(*qualified_six.GETTER_MIGRATION) + ")"
    assert qualified_six.sealed_sql_277() == expected
    assert "stamp_method='runner'" in qualified_six.ledger_row_sql(*qualified_six.GETTER_MIGRATION)
    assert (
        qualified_six.sealed_sql()
        == historical.sealed_sql()[:-1]
        + " OR "
        + expected
        + " OR "
        + qualified_six.sealed_sql_278()
        + " OR "
        + qualified_six.sealed_sql_279()
        + " OR "
        + qualified_six.sealed_sql_280()
        + " OR "
        + qualified_six.sealed_sql_281()
        + " OR "
        + qualified_six.sealed_sql_282()
        + " OR "
        + qualified_six.sealed_sql_283()
        + " OR "
        + qualified_six.sealed_sql_284()
        + " OR "
        + qualified_six.sealed_sql_285()
        + " OR "
        + qualified_six.sealed_sql_286()
        + " OR "
        + qualified_six.sealed_sql_287()
        + " OR "
        + qualified_six.sealed_sql_288()
        + " OR "
        + qualified_six.sealed_sql_289()
        + " OR "
        + qualified_six.sealed_sql_290()
        + " OR "
        + qualified_six.sealed_sql_291()
        + " OR "
        + qualified_six.sealed_sql_293()
        + " OR "
        + qualified_six.sealed_sql_294()
        + " OR "
        + qualified_six.sealed_sql_296()
        + " OR "
        + qualified_six.sealed_sql_301()
        + " OR "
        + qualified_six.sealed_sql_302()
        + " OR "
        + qualified_six.sealed_sql_303()
        + " OR "
        + qualified_six.sealed_sql_304()
        + " OR "
        + qualified_six.sealed_sql_305()
        + " OR "
        + qualified_six.sealed_sql_306()
        + " OR "
        + qualified_six.sealed_sql_307()
        + " OR "
        + qualified_six.sealed_sql_308()
        + " OR "
        + qualified_six.sealed_sql_309()
        + " OR "
        + qualified_six.sealed_sql_310()
        + " OR "
        + qualified_six.sealed_sql_311()
        + " OR "
        + qualified_six.sealed_sql_312()
        + " OR "
        + qualified_six.sealed_sql_313()
        + " OR "
        + qualified_six.sealed_sql_314()
        + " OR "
        + qualified_six.sealed_sql_315()
        + " OR "
        + qualified_six.sealed_sql_316()
        + " OR "
        + qualified_six.sealed_sql_317()
        + " OR "
        + qualified_six.sealed_sql_318()
        + " OR "
        + qualified_six.sealed_sql_319()
        + " OR "
        + qualified_six.sealed_sql_320()
        + " OR "
        + qualified_six.sealed_sql_321()
        + " OR "
        + qualified_six.sealed_sql_322()
        + " OR "
        + qualified_six.sealed_sql_323()
        + " OR "
        + qualified_six.sealed_sql_324()
        + " OR "
        + qualified_six.sealed_sql_325()
        + " OR "
        + qualified_six.sealed_sql_326()
        + " OR "
        + qualified_six.sealed_sql_327()
        + " OR "
        + qualified_six.sealed_sql_328()
        + " OR "
        + qualified_six.sealed_sql_329()
        + ")"
    )


def test_maintenance_or_is_scoped_inside_unchanged_authority_conjunction():
    historical = load(
        "getter277_historical_maintenance",
        "bootstrap-maintenance-runtime-roles.py",
        ROOT / "tests/fixtures/runtime-bootstrap-276",
    )
    old = historical.contract_sql()
    assert old.count(qualified_six.sealed_sql_276()) == 1
    assert qualified_maintenance.contract_sql() == old.replace(
        qualified_six.sealed_sql_276(),
        "("
        + qualified_six.sealed_sql_276()
        + " OR "
        + qualified_six.sealed_sql_277()
        + " OR "
        + qualified_six.sealed_sql_278()
        + " OR "
        + qualified_six.sealed_sql_279()
        + " OR "
        + qualified_six.sealed_sql_280()
        + " OR "
        + qualified_six.sealed_sql_281()
        + " OR "
        + qualified_six.sealed_sql_282()
        + " OR "
        + qualified_six.sealed_sql_283()
        + " OR "
        + qualified_six.sealed_sql_284()
        + " OR "
        + qualified_six.sealed_sql_285()
        + " OR "
        + qualified_six.sealed_sql_286()
        + " OR "
        + qualified_six.sealed_sql_287()
        + " OR "
        + qualified_six.sealed_sql_288()
        + " OR "
        + qualified_six.sealed_sql_289()
        + " OR "
        + qualified_six.sealed_sql_290()
        + " OR "
        + qualified_six.sealed_sql_291()
        + " OR "
        + qualified_six.sealed_sql_293()
        + " OR "
        + qualified_six.sealed_sql_294()
        + " OR "
        + qualified_six.sealed_sql_296()
        + " OR "
        + qualified_six.sealed_sql_301()
        + " OR "
        + qualified_six.sealed_sql_302()
        + " OR "
        + qualified_six.sealed_sql_303()
        + " OR "
        + qualified_six.sealed_sql_304()
        + " OR "
        + qualified_six.sealed_sql_305()
        + " OR "
        + qualified_six.sealed_sql_306()
        + " OR "
        + qualified_six.sealed_sql_307()
        + " OR "
        + qualified_six.sealed_sql_308()
        + " OR "
        + qualified_six.sealed_sql_309()
        + " OR "
        + qualified_six.sealed_sql_310()
        + " OR "
        + qualified_six.sealed_sql_311()
        + " OR "
        + qualified_six.sealed_sql_312()
        + " OR "
        + qualified_six.sealed_sql_313()
        + " OR "
        + qualified_six.sealed_sql_314()
        + " OR "
        + qualified_six.sealed_sql_315()
        + " OR "
        + qualified_six.sealed_sql_316()
        + " OR "
        + qualified_six.sealed_sql_317()
        + " OR "
        + qualified_six.sealed_sql_318()
        + " OR "
        + qualified_six.sealed_sql_319()
        + " OR "
        + qualified_six.sealed_sql_320()
        + " OR "
        + qualified_six.sealed_sql_321()
        + " OR "
        + qualified_six.sealed_sql_322()
        + " OR "
        + qualified_six.sealed_sql_323()
        + " OR "
        + qualified_six.sealed_sql_324()
        + " OR "
        + qualified_six.sealed_sql_325()
        + " OR "
        + qualified_six.sealed_sql_326()
        + " OR "
        + qualified_six.sealed_sql_327()
        + " OR "
        + qualified_six.sealed_sql_328()
        + " OR "
        + qualified_six.sealed_sql_329()
        + ")",
        1,
    )
    assert qualified_maintenance.DUTIES == historical.DUTIES
    assert qualified_maintenance.FUNCTIONS == historical.FUNCTIONS
