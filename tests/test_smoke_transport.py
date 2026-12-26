"""Inspect the smoke query command without opening a connection."""

from unittest.mock import patch

import conftest
import pytest


@pytest.mark.parametrize("backend", ["direct", "docker", "kube"])
def test_query_starts_read_only(monkeypatch, backend):
    monkeypatch.setenv("VERDIFY_DB_QUERY_MODE", backend)
    monkeypatch.setenv("VERDIFY_DB_BACKEND", backend)
    with patch("conftest.shutil.which", return_value="psql"), patch("conftest.subprocess.run") as run:
        run.return_value.returncode = 0
        conftest.db_query("SELECT 1")
    command = run.call_args.args[0]
    assert "psql" in command
    assert command[-8:] == [
        "-X",
        "-q",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "SET default_transaction_read_only = on",
        "-c",
        "SELECT 1",
    ]


def test_campaign_refuses_another_host_before_loading(monkeypatch):
    monkeypatch.setenv("VERDIFY_ISOLATED_TEST_DSN", "postgresql://elsewhere.invalid/verdify_test_other")
    with patch("campaign_schema.load") as load, pytest.raises(ValueError, match="loopback"):
        conftest.campaign_dsn.__wrapped__()
    load.assert_not_called()
