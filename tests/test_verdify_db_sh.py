"""scripts/verdify-db.sh opens a read-only session of the production database unless --write is given."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/verdify-db.sh"
POD = ["-n", "verdify-prod", "statefulset/verdify-db", "-c", "postgres", "--"]
READ_ONLY = ["env", "PGOPTIONS=-c default_transaction_read_only=on"]
PSQL = ["psql", "-U", "verdify", "-d", "verdify"]
CONNECTION = "dbname=verdify options='-c lock_timeout=8s'"


@pytest.fixture
def call(tmp_path):
    """Run the script with a kubectl that only prints its arguments, one on each line."""
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    kubectl.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}

    def run(*args, command=("bash", SCRIPT), **options):
        options = {"stdin": subprocess.DEVNULL, "capture_output": True, **options}
        return subprocess.run([*command, *args], text=True, env=env, timeout=60, **options)

    return run


@pytest.mark.parametrize("args", [["-c", "DROP TABLE x"], [], ["-XAt", "-d", "postgres", "-f", "-"]])
def test_a_session_is_read_only_unless_write_is_named(call, args):
    for prod in ([], ["prod"]):
        assert call(*prod, *args).stdout.splitlines() == ["exec", "-i", *POD, *READ_ONLY, *PSQL, *args]
        assert call(*prod, "--write", *args).stdout.splitlines() == ["exec", "-i", *POD, *PSQL, *args]


def test_the_interactive_shell_is_read_only(call):
    main, side = os.openpty()
    try:
        call("prod", stdin=side, stdout=side, capture_output=False)
        assert os.read(main, 4096).decode().split("\r\n")[:-1] == [
            "exec",
            "-it",
            *POD,
            *" ".join(READ_ONLY).split(" ", 1),
            *PSQL,
        ]
    finally:
        os.close(main)
        os.close(side)


@pytest.mark.parametrize(
    "args",
    [["-d", CONNECTION], [f"-d{CONNECTION}"], [f"--dbname={CONNECTION}"], ["postgresql:///verdify?options=-c%20a%3Db"]],
)
def test_connection_options_would_replace_the_setting_and_need_write(call, args):
    refused = call("prod", *args)
    assert refused.returncode == 2 and not refused.stdout and "--write" in refused.stderr
    assert call("prod", "--write", *args).stdout.splitlines()[-len(args) :] == args


def test_the_usage_and_the_tunnel_say_that_a_tunnel_is_not_read_only(call):
    for args in (["--help"], ["prod", "--write", "--tunnel"]):
        usage = call(*args)
        assert usage.returncode == 2 and not usage.stdout and "cannot make read only" in usage.stderr
    tunnel = call("prod", "--tunnel", "6000")
    assert tunnel.stdout.splitlines() == ["-n", "verdify-prod", "port-forward", "svc/verdify-db", "6000:5432"]
    assert "PGOPTIONS='-c default_transaction_read_only=on' psql -h localhost -p 6000" in tunnel.stderr
    assert "Password: none" in tunnel.stderr and "secret" not in tunnel.stderr


def test_a_documented_command_that_writes_names_write():
    """What a guide shows is copied, so a command that changes something has to work."""
    writes = re.compile(
        r"\b(?:INSERT INTO|DELETE FROM|UPDATE \w+ SET|ALTER|CREATE|DROP|TRUNCATE|GRANT|REVOKE)\b|\\password"
    )
    found = 0
    for path in (ROOT / "docs/runbooks").rglob("*.md"):
        for command in re.findall(r"verdify-db\.sh prod\b([^\n]*(?:\n[^\n`]*)?)", path.read_text()):
            if writes.search(command.partition("\n")[0]):
                found += 1
                assert command.startswith(" --write "), (path.name, command)
    assert found >= 5
