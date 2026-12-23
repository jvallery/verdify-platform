"""#1364: the controller's clock comes from two local NTP servers, never from an internet hostname. Their
addresses are the site's, so the firmware reads them from secrets.yaml, which the release builder fills and checks."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_sntp_servers_are_local_only():
    text = (ROOT / "firmware" / "greenhouse.yaml").read_text()
    block = re.search(r"platform: sntp\n(?:.*\n)*?    servers:\n((?:      - .*\n)+)", text)
    assert block is not None
    servers = re.findall(r"      - (.+)", block[1])
    assert servers == ["!secret controller_ntp_1", "!secret controller_ntp_2"]
    assert "pool.ntp.org" not in text.split("time:", 1)[1].split("on_time_sync", 1)[0]
