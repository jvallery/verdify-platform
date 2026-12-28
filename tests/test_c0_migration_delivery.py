"""The migrate job's delivery (scripts/c0-migration-delivery.py) without a database.

Every release runs it: it refuses before it asks the database, it never logs what the server answered, and the image
holds each file it loads. tests/test_migration_inventory.py checks the list of migrations that it admits.
"""

import json
import os
import shutil
import subprocess
import sys

import pytest
from c0_release_support import LOGINS, ROOT, delivery, fixture_contract

RUNNER = ROOT / "db/apply-migrations.sh"
transition = delivery.transition
NO_DATABASE = {
    "PATH": os.environ["PATH"],
    "DB_HOST": "/nonexistent-private-fixture-socket",
    "DB_NAME": "postgres",
    "DB_USER": "nobody",
    "DB_PASS": "synthetic",  # noqa: S106 - no server has it
}


def test_the_job_refuses_without_the_contract_and_asks_no_database(tmp_path):
    """The whole way of the image's entrypoint: a missing contract never falls back to replaying the schema."""
    source = (ROOT / "db/migrate.sh").read_text()
    # Only the image's path of the runner is changed.
    assert source.count("/usr/local/bin/apply-migrations.sh") == 2
    script = tmp_path / "migrate.sh"
    script.write_text(source.replace("/usr/local/bin/apply-migrations.sh", str(RUNNER)))
    env = NO_DATABASE | {"VERDIFY_MIGRATE_LEDGER": "1", "VERDIFY_MIGRATIONS_DIR": str(ROOT / "db/migrations")}
    result = subprocess.run(["sh", str(script)], env=env, text=True, capture_output=True, timeout=60)
    assert result.returncode != 0 and "reviewed contract and independent hash pin" in result.stderr
    assert "replaying" not in result.stdout and "could not connect" not in result.stderr


def test_the_image_holds_what_the_delivery_loads(tmp_path):
    dockerfile = (ROOT / "db/Dockerfile.migrate").read_text()
    scripts = ("c0-migration-delivery.py", "c0-boundary-transition.py", "ordinary-boundary-diff.py")
    assert f"COPY {' '.join('scripts/' + name for name in scripts)} /scripts/" in dockerfile
    assert 'ENTRYPOINT ["/usr/local/bin/migrate.sh"]' in dockerfile
    assert "COPY scripts/first-command-guard.py /scripts/first-command-guard.py" in dockerfile
    (tmp_path / "scripts").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "db/migrations").symlink_to(ROOT / "db/migrations")
    register = "migration-register.json"
    assert f"COPY scripts/{register} /scripts/{register}" in dockerfile
    for name in (*scripts, register):
        shutil.copyfile(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    command = [sys.executable, str(tmp_path / "scripts/c0-migration-delivery.py")]
    command += ["--migrations-dir", str(ROOT / "db/migrations")]
    result = subprocess.run(command, env=NO_DATABASE, capture_output=True, text=True, timeout=60)
    assert result.returncode == 2 and "reviewed contract" in result.stderr, result.stderr


def test_the_runner_hands_over_before_it_touches_the_database():
    runner = RUNNER.read_text()
    assert runner.index('exec python3 "$C0_DELIVERY"') < runner.index('q "SELECT 1"')
    assert "VERDIFY_C0_BYPASS" not in runner
    assert '[ -f "$GUARD" ] || GUARD="/scripts/first-command-guard.py"' in runner
    entrypoint = (ROOT / "db/migrate.sh").read_text()
    assert entrypoint.index("exec /usr/local/bin/apply-migrations.sh") < entrypoint.index("have_core=$")
    assert 'if [ "${VERDIFY_MIGRATE_LEDGER:-0}" = "1" ]; then' in entrypoint


def test_server_error_values_never_reach_job_log(monkeypatch, capsys, tmp_path):
    def secret_failure(*args, **kwargs):
        raise subprocess.TimeoutExpired(["psql", "sensitive-argument-canary"], 1200, output="sensitive-output-canary")

    monkeypatch.setattr(delivery, "deliver", secret_failure)
    assert delivery.main(["--migrations-dir", str(tmp_path)]) == 2
    assert "sensitive-" not in capsys.readouterr().err
    monkeypatch.setattr(
        delivery.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a, 1, "sensitive-output-canary", "ERROR:  23514: sensitive-row-canary\nCONTEXT: sensitive-context-canary"
        ),
    )
    with pytest.raises(delivery.DeliveryError) as failure:
        delivery.psql("SELECT 1", dict.fromkeys(("DB_HOST", "DB_NAME", "DB_USER", "DB_PASS"), "synthetic"))
    assert str(failure.value) == "database command refused (SQLSTATE 23514)"


def test_missing_contract_refuses_without_a_database_process(monkeypatch, tmp_path):
    monkeypatch.setattr(delivery, "inventory", lambda _: {})
    monkeypatch.setattr(delivery, "psql", lambda *args: pytest.fail("database was contacted"))
    with pytest.raises(delivery.DeliveryError, match="reviewed contract"):
        delivery.deliver(tmp_path, environment={})


@pytest.mark.parametrize(
    "change",
    [
        {"version": "unreviewed"},
        {"database": "postgres'; SELECT 'sensitive-canary'; --"},
        {"server_version_num": 150018},
        {"server_version_num": True},
        {"predecessor_ledger_sha256": "wrong"},
        {"before": {LOGINS[0]: "2" * 64}},
        {"after": dict.fromkeys(LOGINS, "2" * 64)},
        {"receipt_refresh_allowed": True},
    ],
)
def test_the_contract_admits_no_other_field_or_type(change):
    contract = fixture_contract()
    contract.update(change)
    with pytest.raises(ValueError):
        transition.validate(contract)


def test_a_changed_source_of_the_first_release_is_refused(monkeypatch):
    changed = dict(transition.MIGRATIONS)
    changed[next(iter(changed))] = "0" * 64
    monkeypatch.setattr(transition, "MIGRATIONS", changed)
    with pytest.raises(ValueError, match="migration source drift"):
        transition.checked_sources()


def test_the_contract_in_the_production_render_is_admitted():
    contract = json.loads((ROOT / "deploy/k8s/overlays/prod/c0-boundary-contract-240-248.json").read_text())
    transition.validate(contract)
    assert contract["version"] == transition.RESOURCE_VERSION
