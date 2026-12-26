"""Report every skip and reject any test that lacks a second runner."""

import pytest


def pytest_sessionfinish(session, exitstatus):
    terminalreporter = session.config.pluginmanager.get_plugin("terminalreporter")
    for report in terminalreporter.stats.get("skipped", []):
        reason = str(report.longrepr[-1])
        terminalreporter.write_line(f"{report.nodeid}: {reason}")
        # The campaign runner also selects these tests and requires node.
        if (
            report.nodeid.startswith("tests/test_k3s_smoke_g10.py::")
            and reason == "Skipped: the web pod's program runs under node"
        ):
            continue
        terminalreporter.write_line(f"Unexpected skip: {report.nodeid}", red=True)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
