"""The solar functions of the database compute the sun's day; none of them assumes a fixed noon.

They are read from the schema that production has. Its site constants are coarser there, so this file looks at the
method only. tests/test_dashboard_db_solar_and_soil.py checks the times that the functions return.
"""

import re

from campaign_schema import FIXTURE


def body(name):
    return re.search(rf"CREATE FUNCTION public\.{name}\([^)]*\).*?AS \$(\w*)\$(.*?)\$\1\$;", FIXTURE.read_text(), re.S)[
        2
    ]


def test_the_altitude_follows_true_solar_time():
    text = body("fn_solar_altitude")
    assert "local_hour - 13.0" not in text
    for part in ("true_solar_time", "eqtime", "0.040849", "4.0 * lon_deg", "America/Denver"):
        assert part in text, part


def test_sunrise_and_sunset_are_computed_for_the_zenith_of_the_horizon():
    for name in ("fn_solar_sunrise_hour", "fn_solar_sunset_hour"):
        text = body(name)
        assert "fn_solar_altitude" not in text
        for part in ("90.833", "utc_offset_min", "doy - 1.0 + 0.5", "720.0 - 4.0", "America/Denver"):
            assert part in text, part
