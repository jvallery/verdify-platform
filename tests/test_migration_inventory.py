"""The delivery runner with the registered migrations, all of them at once.

For each migration from 254 on: the digest of its file, its place in the order, the predecessor that it names, the seals
that it moves, and that the release hook accepts exactly those seals once it is stamped. No migration needs a test file
of its own for that.
"""

import hashlib
import importlib.util
import itertools
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from migration_texts import IMAGE_ONLY, image_tree, public_text, text

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "c0_migration_delivery_successor", ROOT / "scripts/c0-migration-delivery.py"
)
delivery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(delivery)
NAME = delivery.FILES[249]
# The hook takes these five from the ledger alone, so their files are pinned here. Later ones: scripts/migration-register.json.
BEFORE_255 = {
    "250-band-divergence-provenance.sql": "e3d015be232c12a14f7b4e90200dce357861099568f8a140f9f5a1a0deae7f2a",
    "251-experiment-v2-legacy-expired-recovery-terminalization.sql": "0740d10a6680f58e12245507bb37cb755e9b0fd9c63990d536eba1e27ecfd4eb",
    "252-fixed-panel-source-history.sql": "144d55f7e667416249412fc297aa00e515907d7ee4866b77c841996aab75b69a",
    "253-gate-p-sealed-recovery-target.sql": "c47cd3ff31d2665d2299b5d402c189feae40d14d5d0c8c2322be4dec636447d2",
    "254-post-253-ordinary-login-attestation.sql": "d4f5a0d5366caf4ed74835aa5a768ed8261cd5683afe09a0c1c14b4f07ef1cd8",
}
# The recorded qualification of a migration leaves the repository when production has applied it. This is the newest one
# whose record has left; each later one needs its record before it merges (docs/agents/contracts.md).
LAST_WITHOUT_RECORD = 349
SOURCE = ROOT / "db/migrations" / NAME
# A restored database has other seals than the migration left. Name the migration here when its registered seals were
# measured again after a restore (docs/runbooks/db-backup-pair-restore.md, step 6).
RESEALED_AFTER_RESTORE = frozenset()


def inventory():
    """What the delivery finds in the image: the files of the checkout, and the hashes of those that only the image has."""
    files = delivery.inventory(ROOT / "db/migrations")
    assert not files.keys() & IMAGE_ONLY.keys()
    return dict(sorted({**files, **IMAGE_ONLY}.items()))


def resource_inventory():
    contract = {"version": delivery.transition.RESOURCE_VERSION}
    files = dict(delivery.transition.release_migrations(contract["version"]))
    files[NAME] = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    rows = {
        ("db/migrations", "db/migrations/" + name): {
            "source": "db/migrations",
            "filename": "db/migrations/" + name,
            "seq": int(name[:3]),
            "sha256": sha,
            "stamp_method": "runner",
        }
        for name, sha in files.items()
        if name != NAME
    }
    return contract, files, rows


def test_successor_requires_all_nine_exact_c0_stamps():
    contract, files, rows = resource_inventory()
    assert delivery.completed_resource_successor(files, rows, contract)
    name = next(iter(delivery.transition.release_migrations(contract["version"])))
    key = ("db/migrations", "db/migrations/" + name)
    missing = dict(rows)
    del missing[key]
    assert not delivery.completed_resource_successor(files, missing, contract)
    changed_rows = dict(rows)
    changed_rows[key] = dict(rows[key], sha256="0" * 64)
    with pytest.raises(delivery.DeliveryError, match="C0 stamp is not exact"):
        delivery.completed_resource_successor(files, changed_rows, contract)
    changed = dict(files, **{NAME: "0" * 64})
    with pytest.raises(delivery.DeliveryError, match="reviewed successor source drift"):
        delivery.completed_resource_successor(changed, rows, contract)


def test_exact_249_stamp_is_required_on_replay():
    contract, files, rows = resource_inventory()
    key = ("db/migrations", "db/migrations/" + NAME)
    rows[key] = {
        "source": "db/migrations",
        "filename": key[1],
        "seq": 249,
        "sha256": delivery.SHA256[NAME],
        "stamp_method": "runner",
    }
    assert delivery.completed_resource_successor(files, rows, contract)
    rows[key]["sha256"] = "0" * 64
    with pytest.raises(delivery.DeliveryError, match="successor stamp is not exact"):
        delivery.completed_resource_successor(files, rows, contract)


def test_post_249_prefix_accepts_pending_and_exact_ordered_stamps():
    contract, files, rows = resource_inventory()
    rows[("db/migrations", "db/migrations/" + NAME)] = {
        "source": "db/migrations",
        "filename": "db/migrations/" + NAME,
        "seq": 249,
        "sha256": delivery.SHA256[NAME],
        "stamp_method": "runner",
    }
    for number in range(250, 254):
        path = next((ROOT / "db/migrations").glob(f"{number}-*.sql"))
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert delivery.completed_resource_successor(files, rows, contract)
    later = delivery.post_249_inventory(files, rows)
    assert [int(name[:3]) for name in sorted(later)] == [250, 251, 252, 253]
    for name in sorted(later)[:2]:
        rows[("db/migrations", "db/migrations/" + name)] = {
            "source": "db/migrations",
            "filename": "db/migrations/" + name,
            "seq": int(name[:3]),
            "sha256": files[name],
            "stamp_method": "runner",
        }
    assert delivery.post_249_inventory(files, rows) == later
    changed = {key: dict(value) for key, value in rows.items()}
    key = ("db/migrations", "db/migrations/" + sorted(later)[1])
    changed[key]["sha256"] = "0" * 64
    with pytest.raises(delivery.DeliveryError, match="post-249 stamp is not exact"):
        delivery.post_249_inventory(files, changed)
    changed = {key: dict(value) for key, value in rows.items()}
    del changed[("db/migrations", "db/migrations/" + sorted(later)[0])]
    with pytest.raises(delivery.DeliveryError, match="out-of-order stamp"):
        delivery.post_249_inventory(files, changed)
    changed = {key: dict(value) for key, value in rows.items()}
    changed[("db/migrations", "db/migrations/999-unreviewed.sql")] = {
        "source": "db/migrations",
        "filename": "db/migrations/999-unreviewed.sql",
        "seq": 999,
        "sha256": "0" * 64,
        "stamp_method": "runner",
    }
    with pytest.raises(delivery.DeliveryError, match="absent from inventory"):
        delivery.post_249_inventory(files, changed)


def test_post_249_runner_receives_only_later_exact_sources(tmp_path, monkeypatch):
    directory = tmp_path / "full-inventory"
    directory.mkdir()
    paths = [next((ROOT / "db/migrations").glob(f"{number}-*.sql")) for number in range(250, 254)]
    for path in paths:
        shutil.copyfile(path, directory / path.name)
    observed = []

    def inspect(command, *, env, text, capture_output, timeout):
        narrowed = Path(env["VERDIFY_MIGRATIONS_DIR"])
        observed.append({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in narrowed.iterdir()})
        assert command == ["sh", str(ROOT / "db/apply-migrations.sh")]
        assert text and capture_output and timeout == 3600
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(delivery.subprocess, "run", inspect)
    later = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    delivery.run_post_249(directory, later, {}, plan=False)
    assert observed == [later]


def test_a_refusal_of_the_first_command_guard_reaches_the_log_and_a_database_error_does_not(
    tmp_path, monkeypatch, capsys
):
    spec = importlib.util.spec_from_file_location("guard_of_the_handover", ROOT / "scripts/first-command-guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    monkeypatch.delenv("VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE", raising=False)
    update = "ALTER EXTENSION timescaledb UPDATE TO '2.29.3'"
    assert guard.main(["runner-check", "--statement", update, "--state", "{}"]) == 2
    refusal = capsys.readouterr().err
    assert "not armed" in refusal and refusal.count("\n") == 1
    answer = SimpleNamespace(returncode=1, stdout="pending\n", stderr=refusal + "ERROR:  a raw database error\n")
    monkeypatch.setattr(delivery.subprocess, "run", lambda *args, **kwargs: answer)
    path = next((ROOT / "db/migrations").glob("250-*.sql"))
    with pytest.raises(delivery.DeliveryError, match="ledgered post-249 runner failed"):
        delivery.run_post_249(path.parent, {path.name: "0" * 64}, {}, plan=False)
    log = capsys.readouterr()
    assert (log.out, log.err) == ("", refusal)


def test_delivery_hands_off_only_after_exact_c0_and_249(tmp_path, monkeypatch):
    contract, files, rows = resource_inventory()
    key_249 = ("db/migrations", "db/migrations/" + NAME)
    rows[key_249] = {
        "source": "db/migrations",
        "filename": key_249[1],
        "seq": 249,
        "sha256": delivery.SHA256[NAME],
        "stamp_method": "runner",
    }
    path = next((ROOT / "db/migrations").glob("250-*.sql"))
    files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    calls, checked = [], []
    monkeypatch.setattr(delivery, "inventory", lambda directory: files)
    # It reads the bytes of 248, which only the image has; the next test has its refusals.
    monkeypatch.setattr(delivery.transition, "checked_sources", checked.append)
    monkeypatch.setattr(delivery, "load_contract", lambda environment, *, plan: (contract, "reviewed-pin"))
    monkeypatch.setattr(
        delivery,
        "psql",
        lambda sql, env: (
            json.dumps({"timescale": True, "core": True, "timescale_version": "2.25.2"})
            if sql == delivery.CORE_SQL
            else pytest.fail("unexpected SQL")
        ),
    )
    monkeypatch.setattr(delivery, "ledger_rows", lambda environment: rows)
    monkeypatch.setattr(delivery, "verify_post_249", lambda *args, **kwargs: calls.append("boundary"))

    def run_later(directory, later, environment, *, plan):
        calls.append("later")
        assert not plan and list(later) == [path.name]
        rows[("db/migrations", "db/migrations/" + path.name)] = {
            "source": "db/migrations",
            "filename": "db/migrations/" + path.name,
            "seq": 250,
            "sha256": files[path.name],
            "stamp_method": "runner",
        }

    monkeypatch.setattr(delivery, "run_post_249", run_later)
    delivery.deliver(tmp_path, environment={})
    assert checked == [delivery.transition.RESOURCE_VERSION]
    assert calls == ["boundary", "later", "boundary"]
    delivery.deliver(tmp_path, environment={})
    assert calls == ["boundary", "later", "boundary", "boundary", "boundary"]  # read-only replay
    del rows[
        next(
            ("db/migrations", "db/migrations/" + name)
            for name in delivery.transition.release_migrations(contract["version"])
        )
    ]
    with pytest.raises(delivery.DeliveryError, match="partial C0 release"):
        delivery.deliver(tmp_path, environment={})
    assert calls == ["boundary", "later", "boundary", "boundary", "boundary"]


def test_the_delivery_refuses_to_run_without_the_applied_bytes_of_248(tmp_path, monkeypatch):
    name = next(iter(delivery.transition.RESOURCE_MIGRATION))
    image_tree(tmp_path)
    monkeypatch.setattr(delivery.transition, "ROOT", tmp_path)
    with pytest.raises(FileNotFoundError, match=name):
        delivery.transition.checked_sources(delivery.transition.RESOURCE_VERSION)
    (tmp_path / "db/migrations" / name).write_text(text(name))
    with pytest.raises(ValueError, match="migration source drift"):
        delivery.transition.checked_sources(delivery.transition.RESOURCE_VERSION)


def test_post_apply_readback_excludes_exact_later_stamps_but_refuses_predecessor_drift(monkeypatch):
    contract = {"version": delivery.transition.RESOURCE_VERSION, "predecessor_ledger_sha256": "a" * 64}
    later = [next((ROOT / "db/migrations").glob(f"{number}-*.sql")).name for number in range(250, 254)]
    queries = []
    state = {
        "api": "changed-by-later-grant",
        "ingestor": "changed-by-later-grant",
        "api_receipt": delivery.seals_after({NAME})["api"],
        "ingestor_receipt": delivery.seals_after({NAME})["ingestor"],
        "receipt_count": 2,
        "column_update": True,
        "table_update": False,
    }

    def read(sql, environment):
        queries.append(sql)
        return contract["predecessor_ledger_sha256"] if len(queries) == 1 else json.dumps(state)

    monkeypatch.setattr(delivery, "psql", read)
    delivery.verify_post_249(contract, {}, later=later)
    assert len(queries) == 2
    for name in later:
        assert f"db/migrations/{name}" in queries[0]
    assert "db/migrations/249-observed-minute-runtime-write-grant.sql" in queries[0]

    def drift(sql, environment):
        return "0" * 64

    monkeypatch.setattr(delivery, "psql", drift)
    with pytest.raises(delivery.DeliveryError, match="predecessor ledger drift"):
        delivery.verify_post_249(contract, {}, later=later)


def test_future_numbered_successor_is_not_hard_coded_to_253():
    _, files, rows = resource_inventory()
    files["254-future-owned-change.sql"] = "b" * 64
    assert delivery.post_249_inventory(files, rows) == {"254-future-owned-change.sql": "b" * 64}


def test_registered_successors_require_exact_order_bytes_and_seal_transitions():
    files = inventory()
    names = sorted(name for name in files if int(name[:3]) >= 254)
    delivery.reviewed_post_254(names, files)
    assert {name: sha for name, sha in files.items() if 250 <= int(name[:3]) <= 254} == BEFORE_255
    previous = {}
    for index, name in enumerate(names):
        current = {"mcp": None, **delivery.seals_after(names[: index + 1])}
        if index:
            prefix = names[: index + 1]
            with pytest.raises(delivery.DeliveryError, match="source drift"):
                delivery.reviewed_post_254(prefix, {**files, name: "0" * 64})
            with pytest.raises(delivery.DeliveryError, match="unreviewed"):
                delivery.reviewed_post_254(prefix[:-2] + [name], files)
            sql = text(name)
            # These older files rely on the runner for the exact predecessor stamp.
            if int(name[:3]) not in {262, 268, 269, 271, 272, 273, 278}:
                predecessor = names[index - 1]
                assert predecessor in sql and files[predecessor] in sql, name
            for duty, digest in current.items():
                if previous[duty] != digest and name not in RESEALED_AFTER_RESTORE:
                    if previous[duty] is not None:
                        assert previous[duty] in sql, (name, duty)
                    assert digest in sql, (name, duty)
        previous = current
    with pytest.raises(delivery.DeliveryError, match="unreviewed"):
        delivery.reviewed_post_254([*names, "999-unregistered.sql"], files)


def test_the_register_is_in_order_and_names_only_seals_that_move():
    """One file for the runner and both role hooks. A seal written down again without a move hides a wrong digest."""
    names = [entry["file"] for entry in delivery.REGISTER]
    assert names == sorted(set(names)) and names[0] == NAME
    before = {}
    for entry in delivery.REGISTER:
        assert set(entry) <= {"file", "sha256", "seals"} and set(entry.get("seals", {})) <= {"api", "ingestor", "mcp"}
        for digest in (entry["sha256"], *entry.get("seals", {}).values()):
            assert re.fullmatch("[0-9a-f]{64}", digest), entry["file"]
        assert entry.get("seals") != {} and not before.items() & entry.get("seals", {}).items(), entry["file"]
        before.update(entry.get("seals", {}))


def registered():
    return sorted(name for name in inventory() if int(name[:3]) >= 254)


def seals(name):
    return delivery.seals_after([other for other in registered() if other <= name])


def test_registered_migrations_run_in_one_transaction_and_hold_no_place_holder():
    spec = importlib.util.spec_from_file_location(
        "rollback_safety", ROOT / "scripts/check_migration_rollback_safety.py"
    )
    safety = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = safety
    spec.loader.exec_module(safety)
    for name in registered():
        path = public_text(int(name[:3])) if name in IMAGE_ONLY else ROOT / "db/migrations" / name
        assert not safety.classify(path).self_committing, name
        assert "PENDING" not in text(name), name
        for digest in seals(name).values():
            assert len(set(digest)) > 8, f"{name} still has a place holder for a seal"


def database(state):
    """What the hook reads before and after the runner, from a database with these seals and receipts."""
    ordinary = {
        key: state[key.removesuffix("_receipt")] for key in ("api", "ingestor", "api_receipt", "ingestor_receipt")
    }
    ordinary |= {"receipt_count": 2, "column_update": None, "table_update": False}
    granted = ("scorecard", "scorecard_exec", "band_exec", "season_exec", "zone_exec", "anchor_read", "profile_read")
    mcp = {"mcp": state["mcp"], "mcp_receipt": state["mcp"], "mcp_login": True, "mcp_arm_read": False}
    mcp |= {"mcp_experiment_read": False, **{f"outcome_{name}": True for name in granted}}

    def read(sql, environment):
        if "fn_mcp_runtime_boundary_digest" in sql:
            return json.dumps(mcp)
        return json.dumps(ordinary) if "fn_runtime_ordinary_boundary_digest" in sql else "a" * 64

    return read


def test_the_hook_accepts_the_seals_of_the_newest_stamped_migration_and_no_others(monkeypatch):
    """The hook reads the seals again after its commit and cannot go back, so a gap in its chain fails that sync."""
    contract = {"version": delivery.transition.RESOURCE_VERSION, "predecessor_ledger_sha256": "a" * 64}
    names = registered()
    for index, name in enumerate(names):
        if int(name[:3]) < delivery.OBSERVED_MINUTE_COLUMN_DROP_SEQ:
            continue
        monkeypatch.setattr(delivery, "psql", database(seals(name)))
        delivery.verify_post_249(contract, {}, later=names[: index + 1])
        for duty in seals(name):
            monkeypatch.setattr(delivery, "psql", database({**seals(name), duty: "0" * 64}))
            with pytest.raises(delivery.DeliveryError, match="boundary is not exact"):
                delivery.verify_post_249(contract, {}, later=names[: index + 1])


def test_the_resource_contract_requires_the_timescaledb_version_that_the_ledger_says():
    """The hook compares it with the live version before the runner starts, so an update counts once it is stamped."""
    files = inventory()
    rows, stamped = {}, set()
    for name, sha, version in delivery.TIMESCALE_UPDATES:
        assert files[name] == sha and f"UPDATE TO '{version}'" in text(name)
        before = delivery.resource_timescale_version(rows)
        rows[("db/migrations", "db/migrations/" + name)] = {"sha256": sha}
        assert before != delivery.resource_timescale_version(rows) == version
        drifted = {**rows, ("db/migrations", "db/migrations/" + name): {"sha256": "0" * 64}}
        with pytest.raises(delivery.DeliveryError, match="successor source drift"):
            delivery.resource_timescale_version(drifted)
        stamped.add(name)
    updates = {
        name
        for name in registered()
        if "\nALTER EXTENSION timescaledb UPDATE" in text(name)
        or "first-command ALTER EXTENSION timescaledb" in text(name)
    }
    assert updates == stamped


def recorded_qualification(name, before):
    """What scripts/qualify-migration-successor.py measured for this exact file on a copy of production."""
    record = ROOT / "tests/fixtures" / f"{Path(name).stem}-native-qualification.json"
    assert record.exists(), (
        f"{name}: run scripts/qualify-migration-successor.py with --fixture {record.relative_to(ROOT)}"
    )
    evidence = json.loads(record.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == name
    assert evidence["exact_final_migration_sha256"] == delivery.SHA256[name]
    assert evidence["qualified_successor"] == seals(name)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == seals(before)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"


def test_each_new_migration_has_its_recorded_qualification():
    names = registered()
    for before, name in itertools.pairwise(names):
        if int(name[:3]) > LAST_WITHOUT_RECORD and name not in RESEALED_AFTER_RESTORE:
            recorded_qualification(name, before)


@pytest.mark.parametrize(
    ("diagnostic", "expected"),
    [
        (" FAILED (psql exit 3) — no stamp", "psql exit 3, SQLSTATE 23505"),
        (": safety classifier failed", "runner exit 1, SQLSTATE 23505"),
    ],
)
def test_post_249_failure_reports_only_inventory_file_and_codes(tmp_path, monkeypatch, capsys, diagnostic, expected):
    name = "400-example.sql"
    (tmp_path / name).touch()
    stderr = f"ERROR:  23505: private row data\n[apply-migrations] FATAL: {name}{diagnostic}\n"
    answer = SimpleNamespace(returncode=1, stdout="private output", stderr=stderr)
    monkeypatch.setattr(delivery.subprocess, "run", lambda *args, **kwargs: answer)
    with pytest.raises(delivery.DeliveryError) as exc:
        delivery.run_post_249(tmp_path, {name: "0" * 64}, {}, plan=False)
    assert str(exc.value) == f"ledgered post-249 runner failed ({name}, {expected})"
    assert capsys.readouterr() == ("", "")
