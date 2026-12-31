"""Alert coverage, host releases 2 and 3 (RULINGS N3c, Q4; contracts/alert-coverage.md).

Each check is one bounded read and one pure function. Every alert here is a warning (it does not page) except
relay_chip_down, case_sensor_only, outdoor_none_indoor_degraded, reviewer_wrote_climate and the third esp32_reboot
within an hour (critical, they page) and relay_counters_backstep (info). A failing check logs, skips its
alert and keeps its open rows open; it never ends the monitor pass. Old or missing evidence opens nothing and closes
nothing: ``_UNPROVEN`` says when a check that raises nothing has not seen a recovery either.
"""

from __future__ import annotations

import json
import logging
import statistics
import time
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import shared

log = logging.getLogger("ingestor.alerts.coverage")

_READ_FAILED = object()


async def _read(conn, sql: str, *args, many: bool = False):
    try:
        return await (conn.fetch(sql, *args) if many else conn.fetchrow(sql, *args))
    except Exception as e:  # noqa: BLE001 - one failing read must not end the pass
        log.warning("coverage alert read failed: %s", e)
        return _READ_FAILED


def _warning(alert_type: str, sensor_id: str, category: str, message: str, details: dict, metric=None, threshold=None):
    return _alert("warning", alert_type, sensor_id, category, message, details, metric, threshold)


def _alert(severity, alert_type, sensor_id, category, message, details, metric=None, threshold=None):
    return {
        "alert_type": alert_type,
        "severity": severity,
        "category": category,
        "sensor_id": sensor_id,
        "zone": None,
        "message": message,
        "details": details,
        "metric_value": metric,
        "threshold_value": threshold,
    }


def _critical(alert_type: str, sensor_id: str, category: str, message: str, details: dict, metric=None, threshold=None):
    return {**_warning(alert_type, sensor_id, category, message, details, metric, threshold), "severity": "critical"}


# ── Gap 2: a forbidden relay pair held 5 minutes ─────────────────────────────
# The furnace (heat2) with the vent open, or an exhaust fan with the vent closed, held 5 minutes (2 minutes would have
# opened one row in 14 days: fan2 ran 3 min before the vent opened, 2026-11-05). Latest state per relay; the pair
# has held since the later of the two edges.
FORBIDDEN_PAIR_HELD_S = 300.0
_PAIR_RELAYS = ["fan1", "fan2", "heat2", "vent"]
FORBIDDEN_PAIR_SQL = """
SELECT DISTINCT ON (equipment) equipment, state, EXTRACT(EPOCH FROM now() - ts)::double precision AS age_s
  FROM equipment_state
 WHERE equipment = ANY($1::text[]) AND ts > now() - interval '7 days'
 ORDER BY equipment, ts DESC
"""


def forbidden_pair_alert(rows: Sequence[Mapping]) -> dict | None:
    s = {r["equipment"]: (bool(r["state"]), float(r["age_s"])) for r in rows}
    if "vent" not in s:
        return None
    vent_open, vent_age = s["vent"]
    pairs = []
    if vent_open and s.get("heat2", (False, 0.0))[0]:
        pairs.append(("heat2", "vent open", min(vent_age, s["heat2"][1])))
    if not vent_open:
        for fan in ("fan1", "fan2"):
            if s.get(fan, (False, 0.0))[0]:
                pairs.append((fan, "vent closed", min(vent_age, s[fan][1])))
    held = [p for p in pairs if p[2] >= FORBIDDEN_PAIR_HELD_S]
    if not held:
        return None
    names = ", ".join(f"{relay} with the {vent}" for relay, vent, _ in held)
    return _warning(
        "relay_pair_forbidden",
        "equipment.relay_pair",
        "equipment",
        f"Forbidden relay pair held: {names}",
        {
            "pairs": [f"{relay}+{vent.replace(' ', '_')}" for relay, vent, _ in held],
            "held_s": round(max(p[2] for p in held), 1),
        },
        round(max(p[2] for p in held), 1),
        FORBIDDEN_PAIR_HELD_S,
    )


# ── A relay chip that does not answer ────────────────────────────────────────
# The controller judges it (no setup or write taken for 30 s) and publishes it on the change and every
# 300 s. No row opens for a build that does not publish it, nor on a reading older than 600 s.
RELAY_CHIPS_FRESH_S = 600.0
RELAY_CHIPS_SQL = """
SELECT value, EXTRACT(EPOCH FROM now() - ts)::double precision AS age_s
  FROM system_state WHERE entity = 'relay_chips' AND ts > now() - interval '1 hour'
 ORDER BY ts DESC LIMIT 1
"""
RELAY_CHIP_DUTIES = {
    "0x21": "eight watering valves",
    "0x25": "the heaters, fans, vent, fogger, fertilized wall drip and fertilizer valve",
}


def relay_chip_alert(row: Mapping | None) -> dict | None:
    if not row or float(row["age_s"]) > RELAY_CHIPS_FRESH_S or (chips := _law(row["value"])) is None:
        return None
    down = [chip for chip in chips.get("down") or [] if chip in RELAY_CHIP_DUTIES]
    if not down:
        return None
    # Critical, it pages: what these relays do now is unknown, and no protection limit can switch them.
    return _critical(
        "relay_chip_down",
        "equipment.relay_chips",
        "equipment",
        "A relay chip does not answer the controller, so it cannot switch "
        + " and ".join(RELAY_CHIP_DUTIES[chip] for chip in down),
        {"down": down, "failed_passes": list(chips["failed_passes"])},
        float(len(down)),
        None,
    )


# ── Gap 3: no outdoor source for 15 minutes ──────────────────────────────────
OUTDOOR_NONE_AFTER_S = 900.0
OUTDOOR_SOURCE_SQL = """
WITH r AS (
    SELECT ts, value FROM system_state WHERE entity = 'outdoor_source' AND ts > now() - interval '2 hours'
), ok AS (SELECT max(ts) AS t FROM r WHERE value <> 'none')
SELECT (SELECT value FROM r ORDER BY ts DESC LIMIT 1) AS current,
       EXTRACT(EPOCH FROM now() - (SELECT max(ts) FROM r))::double precision AS newest_age_s,
       EXTRACT(EPOCH FROM now() - (SELECT min(r.ts) FROM r, ok
                                    WHERE r.value = 'none' AND r.ts > COALESCE(ok.t, '-infinity')))::double precision
           AS none_age_s
"""


def outdoor_source_alert(row: Mapping | None) -> dict | None:
    if not row or row["current"] != "none" or row["none_age_s"] is None or row["newest_age_s"] is None:
        return None
    if row["newest_age_s"] > 600 or row["none_age_s"] < OUTDOOR_NONE_AFTER_S:
        return None
    return _warning(
        "outdoor_source_none",
        "system.outdoor_source",
        "sensor",
        "No outdoor reading: neither the weather station nor the intake probe is valid",
        {"none_s": round(float(row["none_age_s"]), 1)},
        round(float(row["none_age_s"]), 1),
        OUTDOOR_NONE_AFTER_S,
    )


# ── Gap 6: running on the case sensor only ───────────────────────────────────
CASE_ONLY_SQL = """
SELECT count(*)::int AS rows,
       count(*) FILTER (WHERE COALESCE(temp_north, temp_south, temp_east, temp_west) IS NOT NULL)::int AS wall_rows,
       count(temp_case)::int AS case_rows
  FROM climate WHERE ts > now() - interval '10 minutes'
"""


def case_only_alert(row: Mapping | None) -> dict | None:
    if not row or row["rows"] < 3 or row["wall_rows"] > 0 or row["case_rows"] == 0:
        return None
    # Critical, it pages (ruling AA1): the owner's safeguard 2 of the last-resort thermometer note.
    return _critical(
        "case_sensor_only",
        "climate.wall_probes",
        "sensor",
        "Every wall probe silent for 10 minutes: the controller runs on the case sensor only",
        {"rows": int(row["rows"]), "case_rows": int(row["case_rows"])},
        0.0,
        None,
    )


# ── Gap 16: a boot left the boot grace or the furnace wait stuck ─────────────
BOOT_STUCK_UPTIME_S = 300.0
BOOT_STUCK_SQL = """
SELECT (SELECT value FROM system_state WHERE entity = 'mode_reason' AND ts > now() - interval '7 days'
         ORDER BY ts DESC LIMIT 1) AS mode_reason,
       (SELECT uptime_s FROM diagnostics WHERE ts > now() - interval '10 minutes' AND uptime_s IS NOT NULL
         ORDER BY ts DESC LIMIT 1) AS uptime_s
"""


def boot_stuck_alert(row: Mapping | None) -> dict | None:
    if not row or row["mode_reason"] != "init" or row["uptime_s"] is None:
        return None
    if float(row["uptime_s"]) <= BOOT_STUCK_UPTIME_S:
        return None
    return _warning(
        "boot_stuck",
        "system.mode_reason",
        "system",
        f"Controller still in its boot state {int(row['uptime_s'])} s after starting",
        {"uptime_s": float(row["uptime_s"])},
        float(row["uptime_s"]),
        BOOT_STUCK_UPTIME_S,
    )


# ── Gap 5: the greenhouse power meters silent ────────────────────────────────
# Liveness, not usable samples: any sample not 'unavailable'. The meters report on change, so an idle circuit can
# go 35 min without an 'ok' sample (92 gaps over 15 min in 14 days); any-quality gaps peaked at 20 min (0 over 30).
POWER_STALE_AFTER_S = 1800.0
POWER_METER_SQL = """
SELECT EXTRACT(EPOCH FROM now() - max(ch0_source_ts) FILTER (WHERE ch0_quality IS DISTINCT FROM 'unavailable'))::double precision AS ch0_age_s,
       EXTRACT(EPOCH FROM now() - max(ch1_source_ts) FILTER (WHERE ch1_quality IS DISTINCT FROM 'unavailable'))::double precision AS ch1_age_s
  FROM energy WHERE ts > now() - interval '6 hours'
"""


def power_meter_alert(row: Mapping | None) -> dict | None:
    if not row:
        return None
    stale = {
        ch: (None if row[f"{ch}_age_s"] is None else round(float(row[f"{ch}_age_s"]), 1))
        for ch in ("ch0", "ch1")
        if row[f"{ch}_age_s"] is None or float(row[f"{ch}_age_s"]) > POWER_STALE_AFTER_S
    }
    if not stale:
        return None
    return _warning(
        "power_meter_stale",
        "energy.greenhouse_meters",
        "sensor",
        f"Greenhouse power meter channel(s) {', '.join(sorted(stale))} without a sample for 30 minutes "
        "(heat_no_power cannot judge the heater meanwhile)",
        {"channels": sorted(stale), "age_s": stale},
        None,
        POWER_STALE_AFTER_S,
    )


# ── The fans and the fogger against the power they draw (#2187) ──────────────
# All three hang on the meter's first channel: 0 W with all off, 100 W and more with any of them on. A reading counts
# from 30 s after their last change: the meter follows within a second, and the fogger runs for only 2 minutes, so 90 s
# would lose two of its three readings. It counts only between two controller rows within 2 minutes of it: with the link
# down the relay rows are old.
FAN_FOG_NAMES = {"fan1": "fan 1", "fan2": "fan 2", "fog": "the fogger"}
FAN_FOG_LIMIT_W = 50.0
FAN_FOG_SETTLE = timedelta(seconds=30)
FAN_FOG_SQL = """
SELECT ts, equipment, state, NULL::double precision AS watts
  FROM equipment_state
 WHERE equipment = ANY($1::text[]) AND ts > now() - interval '7 days'
UNION ALL
SELECT ts, NULL, NULL, abs(ch0_power_w)
  FROM energy e
 WHERE ts > now() - interval '7 days' AND ch0_quality = 'ok' AND ch0_power_w IS NOT NULL
   AND EXISTS (SELECT 1 FROM climate c WHERE c.ts > now() - interval '7 days'
                  AND c.ts > e.ts - interval '2 minutes' AND c.ts <= e.ts)
   AND EXISTS (SELECT 1 FROM climate c WHERE c.ts > now() - interval '7 days'
                  AND c.ts > e.ts AND c.ts <= e.ts + interval '2 minutes')
 ORDER BY ts
"""


def fan_fog_power_alert(rows: Sequence[Mapping]) -> dict | None:
    """Raised when the last two readings with the same ones of the three on are both wrong. The fans take turns, so the
    good runs of one would otherwise hide that the other is dead."""
    on: set[str] = set()
    changed = None
    last: dict[str, list[float]] = {}
    for row in rows:
        relay = row["equipment"]
        if relay is not None:
            if row["state"] != (relay in on):
                on ^= {relay}
                changed = row["ts"]
        elif changed is not None and row["ts"] - changed >= FAN_FOG_SETTLE:
            running = " and ".join(name for key, name in FAN_FOG_NAMES.items() if key in on) or "nothing"
            last[running] = [*last.get(running, [])[-1:], round(row["watts"], 1)]
    wrong = {
        running: watts
        for running, watts in last.items()
        if len(watts) == 2 and (min(watts) > FAN_FOG_LIMIT_W if running == "nothing" else max(watts) < FAN_FOG_LIMIT_W)
    }
    if not wrong:
        return None
    return _warning(
        "fan_fog_power_mismatch",
        "equipment.fans_fog",
        "equipment",
        "The meter of the fans and the fogger does not fit their commands: "
        + "; ".join(f"{a:.0f} W and then {b:.0f} W with {relays} on" for relays, (a, b) in wrong.items()),
        {"watts": wrong},
        None,
        FAN_FOG_LIMIT_W,
    )


# ── The fogger without water (#2187) ─────────────────────────────────────────
# The shared meter counts whole gallons and can report two minutes late. Give a two-minute run two more minutes
# to settle. For longer runs check the last ten settled minutes so a single early gallon cannot mask a stall.
# At 0.29 gal/min two minutes can pass without a whole gallon. Require seven consecutive flat minutes
# (two expected gallons); four eligible runs suffice. Other water in the same minutes is normal on a long run, so a
# rise is never a warning, whoever used it. A flat counter is one all the same: then nobody used water (#2437).
FOG_WATER_MIN_GAL = 1.0
FOG_WATER_SQL = """
WITH edge AS (
    SELECT ts, state, lag(state) OVER (ORDER BY ts) AS prior
      FROM equipment_state WHERE equipment = 'fog' AND ts > now() - interval '7 days'
), span AS (
    SELECT ts AS since, lead(ts) OVER (ORDER BY ts) AS until, state
      FROM edge WHERE state IS DISTINCT FROM prior
), runs AS (
    SELECT since, least(until, now() - interval '2 minutes') AS stop
      FROM span WHERE state AND since <= now() - interval '4 minutes'
        AND (until IS NULL OR until >= since + interval '2 minutes')
     ORDER BY since DESC LIMIT 4
), windows AS (
    SELECT since, greatest(since, stop - interval '10 minutes') AS start_at, stop FROM runs
), measured AS (
SELECT since, (since AT TIME ZONE 'America/Denver')::date AS day,
       EXTRACT(EPOCH FROM stop - start_at)::double precision / 60 AS minutes,
       CASE WHEN first_ts <= start_at AND last_ts >= stop AND NOT interrupted THEN gallons END AS gallons
  FROM windows
 CROSS JOIN LATERAL (
       SELECT min(ts) AS first_ts, max(ts) AS last_ts,
              bool_or(gal < prev OR ts - prev_ts > interval '2 minutes') AS interrupted,
              (array_agg(gal ORDER BY ts DESC))[1] - (array_agg(gal ORDER BY ts DESC)
                  FILTER (WHERE ts <= start_at))[1] AS gallons
         FROM (SELECT ts, water_total_gal AS gal, lag(ts) OVER t AS prev_ts, lag(water_total_gal) OVER t AS prev
                 FROM climate WHERE water_total_gal IS NOT NULL AND ts >= now() - interval '8 days'
                  AND ts BETWEEN start_at - interval '2 minutes' AND stop + interval '2 minutes'
               WINDOW t AS (ORDER BY ts)) readings) m
), streaks AS (
    SELECT *, count(*) FILTER (WHERE gallons IS DISTINCT FROM 0) OVER (ORDER BY since) AS streak
      FROM measured
)
SELECT day, CASE WHEN gallons = 0 THEN sum(minutes) FILTER (WHERE gallons = 0)
               OVER (PARTITION BY streak ORDER BY since) ELSE minutes END AS minutes, gallons
  FROM streaks ORDER BY since DESC LIMIT 1
"""


def fog_without_water_alert(row: Mapping | None) -> dict | None:
    if not row:
        return None
    gallons = row["gallons"]
    if gallons == 0 and row["minutes"] < 7:
        return None
    if gallons is not None and gallons >= FOG_WATER_MIN_GAL:
        return None
    result = "the meter counted less than a gallon" if gallons is not None else "water use cannot be measured"
    return _warning(
        "fog_without_water",
        "equipment.fog",
        "equipment",
        f"Fog through {row['day']}: {result} over {row['minutes']:.1f} minutes",
        {"day": row["day"].isoformat(), "minutes": round(row["minutes"], 1), "gallons": gallons},
        gallons,
        FOG_WATER_MIN_GAL,
    )


# ── Lamps that do not follow (#2190) ─────────────────────────────────────────
# The controller sends a lamp command through Home Assistant and does not compare the lamp with it. The ingestor reads both
# circuits back from there every 5 minutes. A circuit has not followed when no reading since the command agrees with it
# and the newest came 15 minutes after it or later. One that followed and was then switched by a person is no fault; a
# hand switch before the first reading looks like a lost command. With no reading at all for 3 hours, Home Assistant does
# not answer, refuses the sign-in or cannot reach the switch. Replayed from 3 November to 23 December 2026: the lost
# commands of 17 November, 28 November and 7 December, nothing else; the longest gap in the readings was 116 minutes.
LAMP_NAMES = {"grow_light_main": "main lights", "grow_light_grow": "grow lights"}
LAMP_FOLLOW_MIN = 15.0
LAMP_UNREAD_MIN = 180.0
LAMPS_SQL = """
WITH s AS (
    SELECT equipment, ts, state, lag(state) OVER (PARTITION BY equipment ORDER BY ts) AS prev
      FROM equipment_state
     WHERE equipment = ANY($1::text[]) AND ts > now() - interval '2 days'
), command AS (
    SELECT DISTINCT ON (equipment) replace(equipment, '_intent', '') AS lamp, ts, state
      FROM s WHERE equipment LIKE '%_intent' AND state IS DISTINCT FROM prev
     ORDER BY equipment, ts DESC
)
SELECT l.lamp, c.state AS wanted_on, to_char(c.ts AT TIME ZONE 'America/Denver', 'HH24:MI') AS told_at,
       to_char(max(r.ts) AT TIME ZONE 'America/Denver', 'Dy HH24:MI') AS read_at,
       EXTRACT(EPOCH FROM max(r.ts) - c.ts)::double precision / 60 AS waited_min,
       EXTRACT(EPOCH FROM now() - max(r.ts))::double precision / 60 AS read_age_min,
       bool_or(r.ts >= c.ts AND r.state = c.state) AS followed
  FROM unnest($1::text[]) AS l(lamp) LEFT JOIN command c USING (lamp) LEFT JOIN s r ON r.equipment = l.lamp
 WHERE l.lamp NOT LIKE '%_intent'
 GROUP BY l.lamp, c.state, c.ts
 ORDER BY l.lamp DESC
"""


def lamps_alert(rows: Sequence[Mapping]) -> dict | None:
    wrong, unread, said = {}, [], []
    for r in rows:
        name = LAMP_NAMES[r["lamp"]]
        if r["read_age_min"] is None or r["read_age_min"] >= LAMP_UNREAD_MIN:
            unread.append(name)
            said.append(f"{name}: no reading " + (f"since {r['read_at']}" if r["read_at"] else "for two days"))
        elif r["followed"] is False and r["waited_min"] >= LAMP_FOLLOW_MIN:
            wrong[name] = "off" if r["wanted_on"] else "on"
            told = "on" if r["wanted_on"] else "off"
            said.append(f"{name}: told {told} at {r['told_at']}, still {wrong[name]}")
    if not said:
        return None
    return _warning(
        "lamps_not_following",
        "equipment.grow_lights",
        "equipment",
        ("Lamps do not follow the controller (" if wrong else "Lamps do not report (") + "; ".join(said) + ")",
        {"still": wrong, "unread": unread},
    )


# ── Gap 8: yesterday's daily record or compliance row missing or partial after 06:00 local ──
# A row stored before the local day was over covers only a part of it. The refresh job stores yesterday on every run,
# so such a row is still there after 06:00 only when the refresh failed.
DAILY_RECORD_SQL = """
WITH clock AS (SELECT now() AT TIME ZONE 'America/Denver' AS local),
     bounds AS (SELECT local::time >= time '06:00' AS after_six, local::date - 1 AS day,
                       local::date::timestamp AT TIME ZONE 'America/Denver' AS day_end FROM clock)
SELECT b.after_six, b.day,
       r.date IS NOT NULL AS record, COALESCE(r.computed_at < b.day_end, false) AS record_partial,
       c.date IS NOT NULL AS compliance, COALESCE(c.computed_at < b.day_end, false) AS compliance_partial
  FROM bounds b
  LEFT JOIN daily_record r ON r.date = b.day
  LEFT JOIN daily_band_compliance c ON c.date = b.day
"""


def daily_record_alert(row: Mapping | None) -> dict | None:
    if not row or not row["after_six"]:
        return None
    absent = [name for name in ("record", "compliance") if not row[name]]
    partial = [name for name in ("record", "compliance") if row[name] and row[f"{name}_partial"]]
    if not absent and not partial:
        return None
    said = [f"daily {' and '.join(absent)} not written"] if absent else []
    if partial:
        said.append(f"daily {' and '.join(partial)} stored before the day was over and not renewed")
    return _warning(
        "daily_record_missing",
        "system.daily_record",
        "system",
        f"Yesterday's ({row['day']}) " + "; ".join(said),
        # A partial row counts as missing here: there is no row of the whole day. The message tells them apart.
        {"day": row["day"].isoformat(), "missing": [n for n in ("record", "compliance") if n in absent + partial]},
        None,
        None,
    )


# ── Gap 7: house temperature outside the band beyond a limit ─────────────────
# 90 % of the last 60 minutes' rows more than 3 F outside the served temperature band (house_band_drift reads VPD).
TEMP_BAND_MARGIN_F = 3.0
TEMP_BAND_MIN_ROWS = 30
TEMP_BAND_SQL = """
WITH b AS (SELECT fn_crop_band_value('house', 'temp_low', now()) AS lo,
                  fn_crop_band_value('house', 'temp_high', now()) AS hi),
r AS (SELECT temp_avg FROM climate WHERE ts > now() - interval '60 minutes' AND temp_avg IS NOT NULL)
SELECT b.lo, b.hi, count(r.*)::int AS total,
       count(*) FILTER (WHERE r.temp_avg < b.lo - $1)::int AS cold,
       count(*) FILTER (WHERE r.temp_avg > b.hi + $1)::int AS hot,
       avg(r.temp_avg) AS mean_f
  FROM b LEFT JOIN r ON true
 GROUP BY b.lo, b.hi
"""


def temp_band_alert(row: Mapping | None) -> dict | None:
    if not row or row["lo"] is None or row["hi"] is None or row["total"] < TEMP_BAND_MIN_ROWS:
        return None
    total = row["total"]
    side = "cold" if row["cold"] >= row["hot"] else "hot"
    frac = row[side] / total
    if frac < 0.9:
        return None
    return _warning(
        "house_temp_band_drift",
        "climate.temp_avg",
        "climate",
        f"House {'below' if side == 'cold' else 'above'} its temperature band by more than {TEMP_BAND_MARGIN_F:g} F "
        f"for most of the last hour (mean {float(row['mean_f']):.1f} F, band {float(row['lo']):.1f} to "
        f"{float(row['hi']):.1f} F)",
        {
            "side": side,
            "fraction": round(frac, 2),
            "band_low": round(float(row["lo"]), 2),
            "band_high": round(float(row["hi"]), 2),
        },
        round(float(row["mean_f"]), 2),
        TEMP_BAND_MARGIN_F,
    )


# ── Gap 1: relay starts per hour above the rollback criteria ─────────────────
RELAY_START_LIMITS = {"heat1": 12, "heat2": 12, "fan1": 12, "fan2": 12, "vent": 12, "fog": 15}
RELAY_STARTS_SQL = """
SELECT equipment, count(*)::int AS starts
  FROM (SELECT equipment, ts, state, lag(state) OVER (PARTITION BY equipment ORDER BY ts) AS prev
          FROM equipment_state
         WHERE equipment = ANY($1::text[]) AND ts > now() - interval '70 minutes') s
 WHERE state AND prev = false AND ts > now() - interval '60 minutes'
 GROUP BY equipment
UNION ALL
SELECT 'climate_rows', count(*)::int FROM climate WHERE ts > now() - interval '60 minutes'
"""
RELAY_STARTS_MIN_CLIMATE_ROWS = 45  # of about 60: with fewer the controller was silent for a part of the hour


def relay_starts_alert(rows: Sequence[Mapping]) -> dict | None:
    over = {
        r["equipment"]: int(r["starts"])
        for r in rows
        if int(r["starts"]) > RELAY_START_LIMITS.get(r["equipment"], 10**6)
    }
    if not over:
        return None
    return _warning(
        "relay_starts_high",
        "equipment.relay_starts",
        "equipment",
        "Relay starts in the last hour above the rollback criteria: "
        + ", ".join(f"{k} {v} (limit {RELAY_START_LIMITS[k]})" for k, v in sorted(over.items())),
        {"starts": over},
        float(max(over.values())),
        None,
    )


COVERAGE_TYPES = (
    "relay_chip_down",
    "relay_pair_forbidden",
    "outdoor_source_none",
    "case_sensor_only",
    "boot_stuck",
    "power_meter_stale",
    "fan_fog_power_mismatch",
    "fog_without_water",
    "lamps_not_following",
    "daily_record_missing",
    "house_temp_band_drift",
    "relay_starts_high",
)

_CHECKS = (
    ("relay_chip_down", RELAY_CHIPS_SQL, (), False, relay_chip_alert),
    ("relay_pair_forbidden", FORBIDDEN_PAIR_SQL, (_PAIR_RELAYS,), True, forbidden_pair_alert),
    ("outdoor_source_none", OUTDOOR_SOURCE_SQL, (), False, outdoor_source_alert),
    ("case_sensor_only", CASE_ONLY_SQL, (), False, case_only_alert),
    ("boot_stuck", BOOT_STUCK_SQL, (), False, boot_stuck_alert),
    ("power_meter_stale", POWER_METER_SQL, (), False, power_meter_alert),
    ("fan_fog_power_mismatch", FAN_FOG_SQL, (list(FAN_FOG_NAMES),), True, fan_fog_power_alert),
    ("fog_without_water", FOG_WATER_SQL, (), False, fog_without_water_alert),
    ("lamps_not_following", LAMPS_SQL, ([*LAMP_NAMES, *(f"{k}_intent" for k in LAMP_NAMES)],), True, lamps_alert),
    ("daily_record_missing", DAILY_RECORD_SQL, (), False, daily_record_alert),
    ("house_temp_band_drift", TEMP_BAND_SQL, (TEMP_BAND_MARGIN_F,), False, temp_band_alert),
    ("relay_starts_high", RELAY_STARTS_SQL, (sorted(RELAY_START_LIMITS),), True, relay_starts_alert),
)


# ── What is no recovery ──────────────────────────────────────────────────────
# A check raises nothing when all is well, and also when it cannot tell. For each type here: True when the reading that
# raised nothing does not show a recovery, so an open row stays open until one does. A type that is not here reads
# evidence that does not go away in silence, or counts events in a past window.


def _relay_chip_unproven(row: Mapping | None) -> bool:
    if not row or float(row["age_s"]) > RELAY_CHIPS_FRESH_S:
        return True
    chips = _law(row["value"])
    return chips is None or chips.get("down") != []


def _temp_band_unproven(row: Mapping | None) -> bool:
    return not row or row["lo"] is None or row["hi"] is None or row["total"] < TEMP_BAND_MIN_ROWS


def _relay_starts_unproven(rows: Sequence[Mapping]) -> bool:
    seen = {r["equipment"]: r["starts"] for r in rows}
    return seen.get("climate_rows", 0) < RELAY_STARTS_MIN_CLIMATE_ROWS


def _law_state_unproven(row: Mapping | None) -> bool:
    if not row:
        return True
    if row["law_age_s"] is not None and float(row["law_age_s"]) <= LAW_STALE_AFTER_S:
        return False
    return not (row["fw_now"] is not None and row["fw_now"] != row["fw_law"] and row["fw_now_before_law"])


def _wetting_unproven(row: Mapping | None) -> bool:
    return not row or (bool(row["running"]) and (row["vlo"] is None or row["total"] < 3))


def _probes_unproven(rows: Sequence[Mapping]) -> bool:
    # Of every probe: one that was far off and then went silent has not come back to the others.
    judged = [r for r in rows if sum(r[p] is not None for p in WALL_PROBES) >= 3]
    needed = max(PROBE_MIN_ROWS, 0.9 * len(judged))
    return any(sum(r[p] is not None for r in judged) < needed for p in WALL_PROBES)


def _fog_water_unproven(row: Mapping | None) -> bool:
    return not row or (row["gallons"] is not None and row["gallons"] < FOG_WATER_MIN_GAL)


def _outdoor_unproven(row: Mapping | None, fault: str) -> bool:
    return not row or not _outdoor_known(row) or row["current"] == fault


def _outdoor_blind_unproven(row: Mapping | None) -> bool:
    if not _outdoor_unproven(row, "none"):
        return False
    # The other half of the alert: four wall probes counted, and a wall reading stored.
    return not row or row["diag_rows"] - row["diag_unknown"] - row["diag_short"] <= 0 or row["wall_rows"] == 0


def _furnace_unproven(row: Mapping | None) -> bool:
    if not row or not row["known"] or row["lo"] is None or row["house"] is None or row["house_rows"] < 3:
        return True
    return float(row["on_fraction"]) >= FURNACE_WHOLE_HOUR and row["outdoor"] is None


_UNPROVEN = {
    "relay_chip_down": _relay_chip_unproven,
    "relay_pair_forbidden": lambda rows: all(r["equipment"] != "vent" for r in rows),
    "outdoor_source_none": lambda row: _outdoor_unproven(row, "none"),
    "case_sensor_only": lambda row: not row or row["wall_rows"] == 0,
    "boot_stuck": lambda row: not row or row["mode_reason"] in (None, "init"),
    "fan_fog_power_mismatch": lambda rows: all(r["watts"] is None for r in rows),
    "fog_without_water": _fog_water_unproven,
    "drying_meter_fault": lambda rows: {r["entity"] for r in rows} != {"climate_drying_meter", "climate_law_state"},
    "house_temp_band_drift": _temp_band_unproven,
    "relay_starts_high": _relay_starts_unproven,
    "law_state_stale": _law_state_unproven,
    "wetting_below_vpd_band": _wetting_unproven,
    "probes_disagree": _probes_unproven,
    "outdoor_none_indoor_degraded": _outdoor_blind_unproven,
    "outdoor_intake_only": lambda row: _outdoor_unproven(row, "intake"),
    "furnace_saturated": _furnace_unproven,
}

# These readings come every 300 s from a build that has them. After a change to a build without one the open row would
# wait for ever, so it closes once the build is known not to publish it: another version than at the last reading,
# started after that reading, and reporting for at least two of those periods.
_READING_OF = {
    "relay_chip_down": "relay_chips",
    "outdoor_source_none": "outdoor_source",
    "outdoor_none_indoor_degraded": "outdoor_source",
    "outdoor_intake_only": "outdoor_source",
}
NOT_PUBLISHED_SQL = """
WITH reading AS (
    SELECT max(ts) AS ts FROM system_state WHERE entity = $1 AND ts > now() - interval '8 days'
), boot AS (
    SELECT ts - make_interval(secs => uptime_s) AS ts, uptime_s FROM diagnostics
     WHERE ts > now() - interval '2 minutes' AND uptime_s IS NOT NULL ORDER BY ts DESC LIMIT 1
)
SELECT COALESCE(
       reading.ts < boot.ts AND boot.uptime_s >= 600
       AND (SELECT min(d.ts) FROM diagnostics d WHERE d.ts > now() - interval '15 minutes')
           <= now() - interval '10 minutes'
       AND (SELECT d.firmware_version FROM diagnostics d
             WHERE d.ts >= boot.ts AND d.ts > now() - interval '7 days' AND d.firmware_version IS NOT NULL
             ORDER BY d.ts DESC LIMIT 1)
        <> (SELECT d.firmware_version FROM diagnostics d
             WHERE d.ts <= reading.ts AND d.ts > now() - interval '9 days' AND d.firmware_version IS NOT NULL
             ORDER BY d.ts DESC LIMIT 1), false) AS not_published
  FROM reading, boot
"""


async def _without_unpublished(conn, unproven: set[str]) -> set[str]:
    """``unproven`` without the types whose reading the running build is known not to publish."""
    gone = set()
    for entity in sorted({_READING_OF[t] for t in unproven if t in _READING_OF}):
        if entity in shared.payload_rejected_since:
            continue  # it does publish: the report arrived and was not stored
        row = await _read(conn, NOT_PUBLISHED_SQL, entity)
        if row is not _READ_FAILED and row and row["not_published"]:
            gone.add(entity)
    return {t for t in unproven if _READING_OF.get(t) not in gone}


def _judge(alerts, failed, unproven, alert_type, got, judge, *extra, many=False):
    """Keep one failed evaluation from discarding completed checks or skipping later ones."""
    if got is _READ_FAILED:
        failed.add(alert_type)
        return
    try:
        result = judge(got, *extra)
        envelopes = list(result) if many else ([] if result is None else [result])
        if not envelopes and alert_type in _UNPROVEN and _UNPROVEN[alert_type](got):
            unproven.add(alert_type)
    except Exception as e:
        failed.add(alert_type)
        log.warning("coverage alert evaluation for %s failed: %s", alert_type, e)
        return
    alerts.extend(envelopes)


async def coverage_cycle(conn) -> tuple[list[dict], frozenset[str], frozenset[str]]:
    """Every coverage check once: the envelopes, the types whose read or evaluation failed, and the types whose
    evidence is old or missing. An open row of the last two stays open; only the first of them is a failed pass."""
    alerts, failed, unproven = [], set(), set()
    for alert_type, sql, args, many, judge in _CHECKS:
        got = await _read(conn, sql, *args, many=many)
        _judge(alerts, failed, unproven, alert_type, got, judge)
    h3_alerts, h3_failed, h3_unproven = await coverage_cycle_h3(conn)
    unproven = await _without_unpublished(conn, unproven | h3_unproven)
    return alerts + h3_alerts, frozenset(failed) | h3_failed, frozenset(unproven)


# ══ Host release 3 (RULINGS Q4: gap 9 critical; 4, 11 to 14, 18 warnings; 19 info) ══════════════════════════════
# Gap 15 (WiFi weak) is the Prometheus rule VerdifyControllerWifiWeak on verdify_controller_wifi_rssi_dbm, with the
# threshold of contracts/controller-hardware-budget.md (RULINGS V4); it needs no alert_log type.


def _law(value) -> dict | None:
    """A climate_law_state, climate_drying_meter or relay_counters payload of a known version, else None."""
    try:
        payload = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None
    return payload if isinstance(payload, dict) and payload.get("v") in (1, 2) else None


def restarted_between(earlier: datetime, later: datetime, boots: Sequence[Mapping]) -> bool:
    """True when a diagnostics row up to 2 min after ``later`` reports an uptime shorter than the time since
    ``earlier``: the controller booted in between, so its since-boot counters started again from 0."""
    for row in boots:
        ts, uptime = row["ts"], row["uptime_s"]
        if uptime is None or ts <= earlier or ts > later + timedelta(seconds=120):
            continue
        if float(uptime) < (ts - earlier).total_seconds():
            return True
    return False


def counter_backsteps(rows: Sequence[Mapping], keys: Sequence[str], boots: Sequence[Mapping]) -> dict[str, list]:
    """Keys whose value fell between consecutive rows with no restart between them: {key: [before, after]}."""
    out: dict[str, list] = {}
    ordered = [(r["ts"], _law(r["value"])) for r in sorted(rows, key=lambda r: r["ts"])]
    ordered = [(ts, payload) for ts, payload in ordered if payload is not None]
    for (t1, a), (t2, b) in zip(ordered, ordered[1:], strict=False):
        for key in keys:
            x, y = a.get(key), b.get(key)
            if isinstance(x, int | float) and isinstance(y, int | float) and y < x:
                if not restarted_between(t1, t2, boots):
                    out.setdefault(key, [x, y])
    return out


_BOOTS_SQL = """
SELECT ts, uptime_s FROM diagnostics WHERE ts > now() - interval '35 minutes' AND uptime_s IS NOT NULL ORDER BY ts
"""


# ── Gap 9: the reviewer wrote a climate value (CRITICAL, pages) ──────────────
# contracts/reviewer.md "Retired setpoint_changes sources": after the H3 sync no code writes source 'plan' or 'iris'.
# The cutover is the first ingestor_counters row in system_state, which only release 3 ingestor code writes (its
# liveness pass), plus a 10 minute grace: a plan row the release 2 dispatcher wrote before its pod stopped is never
# judged. The ingestor runtime role reads system_state and setpoint_changes; it cannot read schema_migrations
# (ALERTS-1). Before the first counters row nothing is judged. The marker is searched over 8 days, past the 7 days
# rows stay in view, so the read stays bounded on the (entity, ts) index.
REVIEWER_CUTOVER_ENTITY = "ingestor_counters"
REVIEWER_CUTOVER_GRACE = "10 minutes"
REVIEWER_WRITE_SQL = f"""
WITH cut AS (
    SELECT min(ts) + interval '{REVIEWER_CUTOVER_GRACE}' AS t FROM system_state
     WHERE entity = '{REVIEWER_CUTOVER_ENTITY}' AND ts > now() - interval '8 days'
)
SELECT (SELECT t FROM cut) AS cutover, count(c.ts)::int AS n, max(c.ts) AS newest,
       array_remove(array_agg(DISTINCT c.parameter), NULL) AS parameters,
       array_remove(array_agg(DISTINCT c.source), NULL) AS sources
  FROM cut JOIN setpoint_changes c
    ON c.source IN ('plan', 'iris') AND c.ts > cut.t AND c.ts > now() - interval '7 days'
"""


def reviewer_write_alert(row: Mapping | None) -> dict | None:
    if not row or row["cutover"] is None or not row["n"]:
        return None
    parameters = sorted(row["parameters"] or [])[:20]
    return _alert(
        "critical",
        "reviewer_wrote_climate",
        "setpoint.reviewer_write",
        "system",
        f"A retired writer wrote {row['n']} climate setting row(s) after the H3 cutover "
        f"(sources {', '.join(sorted(row['sources'] or []))}; {', '.join(parameters)}): the daily reviewer must "
        "never set a climate value",
        {
            "rows": int(row["n"]),
            "sources": sorted(row["sources"] or []),
            "parameters": parameters,
            "newest": row["newest"].isoformat(),
            "cutover": row["cutover"].isoformat(),
        },
        float(row["n"]),
        0.0,
    )


# ── Gap 4: the law's state record stale while the controller is connected ────
# Gated on the law firmware having been installed (a climate_law_state row in the last 7 days), on the controller
# being connected (a diagnostics row in 2 min) and on the 60 s boot grace being over (uptime past 240 s). The build
# running now is judged when it is the one that published the newest law record, or when it is new: first reported
# after that record. Only a build the controller reported before the newest law record and that is not the law build
# is left alone: a rollback to a build without the law (release 3 review ALERTS-4; #1734 C-2, so a new build that
# never publishes a law record raises). The rollback lookback is 30 days of diagnostics.
LAW_STALE_AFTER_S = 180.0
LAW_STATE_SQL = """
WITH law AS (
  SELECT max(s.ts) AS ts FROM system_state s
   WHERE s.entity = 'climate_law_state' AND s.ts > now() - interval '7 days'
), fw AS (
  SELECT (SELECT d.firmware_version FROM diagnostics d
           WHERE d.ts > now() - interval '7 days' AND d.firmware_version IS NOT NULL
           ORDER BY d.ts DESC LIMIT 1) AS fw_now,
         (SELECT d.firmware_version FROM diagnostics d, law
           WHERE d.firmware_version IS NOT NULL AND d.ts > now() - interval '8 days' AND d.ts <= law.ts
           ORDER BY d.ts DESC LIMIT 1) AS fw_law
)
SELECT (SELECT EXTRACT(EPOCH FROM now() - law.ts)::double precision FROM law) AS law_age_s,
       (SELECT EXTRACT(EPOCH FROM now() - d.ts)::double precision FROM diagnostics d
         WHERE d.ts > now() - interval '10 minutes' ORDER BY d.ts DESC LIMIT 1) AS diag_age_s,
       (SELECT d.uptime_s FROM diagnostics d
         WHERE d.ts > now() - interval '10 minutes' AND d.uptime_s IS NOT NULL ORDER BY d.ts DESC LIMIT 1) AS uptime_s,
       fw.fw_now,
       fw.fw_law,
       CASE WHEN fw.fw_now IS NOT NULL AND fw.fw_now IS DISTINCT FROM fw.fw_law THEN
         EXISTS (SELECT 1 FROM diagnostics d, law
                  WHERE d.firmware_version = fw.fw_now AND d.ts > now() - interval '30 days' AND d.ts <= law.ts)
       END AS fw_now_before_law
  FROM fw
"""


def law_state_alert(row: Mapping | None) -> dict | None:
    if not row or row["law_age_s"] is None or row["diag_age_s"] is None or row["uptime_s"] is None:
        return None
    if row["fw_now"] is None:
        return None  # no version reported: nothing says which build runs
    if row["fw_now"] != row["fw_law"] and row["fw_now_before_law"]:
        return None  # a build reported before the newest law record, not the law build: a rollback
    age = float(row["law_age_s"])
    if age <= LAW_STALE_AFTER_S or float(row["diag_age_s"]) > 120 or float(row["uptime_s"]) <= 240:
        return None
    return _warning(
        "law_state_stale",
        "system.climate_law_state",
        "system",
        f"No climate law state record for {int(age)} s while the controller is connected",
        {"age_s": round(age, 1), "uptime_s": float(row["uptime_s"])},
        round(age, 1),
        LAW_STALE_AFTER_S,
    )


# ── Gap 11: fog or misters running while house VPD is below the band ────────
WETTING_RELAYS = ["fog", "mister_south", "mister_west", "mister_center"]
WETTING_HELD_S = 300.0
WETTING_SQL = """
WITH b AS (SELECT fn_crop_band_value('house', 'vpd_low', now()) AS vlo),
r AS (SELECT vpd_avg FROM climate WHERE ts > now() - interval '5 minutes' AND vpd_avg IS NOT NULL),
s AS (SELECT DISTINCT ON (equipment) equipment, state, EXTRACT(EPOCH FROM now() - ts)::double precision AS age_s
        FROM equipment_state WHERE equipment = ANY($1::text[]) AND ts > now() - interval '7 days'
       ORDER BY equipment, ts DESC)
SELECT b.vlo, (SELECT count(*) FROM r)::int AS total, (SELECT count(*) FROM r WHERE r.vpd_avg < b.vlo)::int AS below,
       (SELECT max(r.vpd_avg) FROM r) AS vpd_max,
       (SELECT array_agg(s.equipment ORDER BY s.equipment) FROM s WHERE s.state AND s.age_s >= $2) AS running
  FROM b
"""


def wetting_alert(row: Mapping | None) -> dict | None:
    if not row or row["vlo"] is None or not row["running"] or row["total"] < 3 or row["below"] < row["total"]:
        return None
    return _warning(
        "wetting_below_vpd_band",
        "equipment.wetting",
        "climate",
        f"{', '.join(row['running'])} running for 5 minutes while house VPD (at most {float(row['vpd_max']):.2f} kPa) "
        f"is below the band's low edge {float(row['vlo']):.2f} kPa",
        {"relays": list(row["running"]), "vpd_max": float(row["vpd_max"]), "vpd_low": float(row["vlo"])},
        float(row["vpd_max"]),
        float(row["vlo"]),
    )


# ── Gap 12: the drying meter stepping back, or not growing during a drying run ─
DRYING_KEYS = ("s", "g", "wh", "rw")
LAW_RUN_BIT = 1 << 8  # climate_law_state l bit8: a drying run is on
DRYING_STALL_S = 600.0
DRYING_SQL = """
SELECT entity, ts, value FROM system_state
 WHERE entity IN ('climate_drying_meter', 'climate_law_state') AND ts > now() - interval '30 minutes'
 ORDER BY ts
"""


def drying_meter_alert(rows: Sequence[Mapping], boots: Sequence[Mapping]) -> dict | None:
    meter = [r for r in rows if r["entity"] == "climate_drying_meter"]
    law = [(r["ts"], _law(r["value"])) for r in rows if r["entity"] == "climate_law_state"]
    back = counter_backsteps(meter, DRYING_KEYS, boots)
    stalled = None
    if law and meter:
        newest = max(ts for ts, _ in law)
        recent = [p for ts, p in law if ts > newest - timedelta(minutes=15)]
        running = len(recent) >= 10 and all(
            p is not None and isinstance(p.get("l"), int) and p["l"] & LAW_RUN_BIT for p in recent
        )
        window = [r for r in meter if r["ts"] > newest - timedelta(minutes=15)]
        values = [(r["ts"], (_law(r["value"]) or {}).get("s")) for r in window]
        values = [(ts, s) for ts, s in values if isinstance(s, int | float)]
        if running and len(values) >= 2 and (values[-1][0] - values[0][0]).total_seconds() >= DRYING_STALL_S:
            if values[-1][1] <= values[0][1] and not restarted_between(values[0][0], values[-1][0], boots):
                stalled = (values[-1][0] - values[0][0]).total_seconds()
    if not back and stalled is None:
        return None
    parts = []
    if back:
        parts.append("stepped back with no restart (" + ", ".join(sorted(back)) + ")")
    if stalled is not None:
        parts.append(f"did not grow for {int(stalled)} s of a drying run")
    return _warning(
        "drying_meter_fault",
        "system.climate_drying_meter",
        "system",
        "Drying meter " + " and ".join(parts),
        {"backsteps": back, "stalled_s": stalled},
        stalled,
        DRYING_STALL_S,
    )


# ── Gap 19: relay counters stepping back with no restart (info) ──────────────
RELAY_COUNTER_KEYS = ("h1", "h2", "f1", "f2", "fg", "vt", "f1s", "f2s", "h1s", "h2s", "fgs", "vts")
RELAY_COUNTERS_SQL = """
SELECT ts, value FROM system_state WHERE entity = 'relay_counters' AND ts > now() - interval '30 minutes' ORDER BY ts
"""


def relay_counters_alert(rows: Sequence[Mapping], boots: Sequence[Mapping]) -> dict | None:
    back = counter_backsteps(rows, RELAY_COUNTER_KEYS, boots)
    if not back:
        return None
    return _alert(
        "info",
        "relay_counters_backstep",
        "equipment.relay_counters",
        "equipment",
        "Relay counters stepped back with no restart: " + ", ".join(sorted(back)),
        {"backsteps": back},
        None,
        None,
    )


# ── Gap 13: yesterday's utilities against the 30-day baseline; drying refused for cost all day ─
UTILITY_FACTOR = 1.5
UTILITY_MIN_DAYS = 10
METER_COVERAGE_MIN_PCT = 70.0
UTILITY_COLUMNS = {"electric_kwh": "kwh_metered_24h", "gas_therm": "therms_est", "water_gal": "water_gal"}
UTILITY_SQL = """
SELECT (now() AT TIME ZONE 'America/Denver')::time >= time '06:00' AS after_six,
       (now() AT TIME ZONE 'America/Denver')::date - 1 AS yesterday, date, kwh_metered_24h, therms_est, water_gal, meter_coverage_pct
  FROM daily_record
 WHERE date BETWEEN (now() AT TIME ZONE 'America/Denver')::date - 31 AND (now() AT TIME ZONE 'America/Denver')::date - 1
 ORDER BY date
"""


def _p95(values: Sequence[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


def utility_alert(rows: Sequence[Mapping]) -> dict | None:
    if not rows or not rows[-1]["after_six"]:
        return None
    day, base = rows[-1], rows[:-1]
    if day["date"] != day["yesterday"]:
        return None  # yesterday's record is missing: daily_record_missing speaks for it
    over: dict[str, list[float]] = {}
    for utility, column in UTILITY_COLUMNS.items():
        history = [float(r[column]) for r in base if r[column] is not None]
        if day[column] is None or len(history) < UTILITY_MIN_DAYS:
            continue
        limit = _p95(history) * UTILITY_FACTOR
        if float(day[column]) > limit > 0:
            over[utility] = [round(float(day[column]), 3), round(limit, 3)]
    coverage = None if day["meter_coverage_pct"] is None else float(day["meter_coverage_pct"])
    low = coverage is not None and coverage < METER_COVERAGE_MIN_PCT
    if not over and not low:
        return None
    parts = [f"{u} {v} above {lim}" for u, (v, lim) in sorted(over.items())]
    if low:
        parts.append(f"power meter covered {coverage:.0f} % of the day")
    return _warning(
        "utility_out_of_baseline",
        "system.daily_record",
        "system",
        f"Yesterday ({day['date']}): " + "; ".join(parts),
        {"day": day["date"].isoformat(), "over": over, "meter_coverage_pct": coverage},
        None,
        None,
    )


LAW_DRY_BIT = 1 << 6  # climate_law_state l bit6: drying wanted (VPD below the drying line)
DRYING_REFUSED_MIN_ROWS = 60
DRYING_REFUSED_SQL = """
SELECT (now() AT TIME ZONE 'America/Denver')::date - 1 AS day,
       count(*) FILTER (WHERE (value::jsonb ->> 'l')::int & 64 <> 0)::int AS wanted,
       count(*) FILTER (WHERE (value::jsonb ->> 'l')::int & 64 <> 0 AND value::jsonb ->> 'dr' = 'cost')::int AS cost
  FROM system_state
 WHERE entity = 'climate_law_state'
   AND ts >= ((now() AT TIME ZONE 'America/Denver')::date - 1)::timestamp AT TIME ZONE 'America/Denver'
   AND ts < ((now() AT TIME ZONE 'America/Denver')::date)::timestamp AT TIME ZONE 'America/Denver'
   AND value LIKE '{"v":1,%'
"""


def drying_refused_alert(row: Mapping | None) -> dict | None:
    if not row or row["wanted"] < DRYING_REFUSED_MIN_ROWS or row["cost"] < row["wanted"]:
        return None
    return _warning(
        "drying_refused_all_day",
        "system.climate_law_state",
        "climate",
        f"Yesterday ({row['day']}) the drying cost limit refused every one of {row['wanted']} wanted-drying records",
        {"day": row["day"].isoformat(), "wanted": int(row["wanted"]), "cost": int(row["cost"])},
        float(row["cost"]),
        None,
    )


# ── Gap 14: a wall probe far from the middle value for two hours ─────────────
# Since the first controller update (1b062c2f) the controller holds the house on the middle value of its four wall
# probes (#2184), so one probe that differs no longer steers anything. The warning is for a probe that drifts, fails or
# has come loose: over 12 F from the middle value in 90 % of two hours.
# The south probe hangs in the sun and in the furnace's warm air. From November 17 to December 28, 2026 it read up to
# 20.1 F over the middle value by day and 15.0 F by night, and never 2 F under it. On clear days of about the same sun it was over 12 F
# for 116 to 186 minutes a day in mid-December and 275 to 373 on December 26 to 28, and on December 26 that opened a
# false warning. So with the sun up, and only when it reads warm, it may differ by 24 F. That replay's worst two hours
# are then 56 % far off. A south probe that reads warm by less than that shows after sunset, one that reads cold at once (#2187).
PROBE_OFF_MEDIAN_F = 12.0
SOUTH_SUN_OFF_MEDIAN_F = 24.0
PROBE_MIN_ROWS = 80
WALL_PROBES = ("temp_north", "temp_south", "temp_east", "temp_west")
PROBES_SQL = """
SELECT temp_north, temp_south, temp_east, temp_west, solar_altitude_deg
  FROM climate WHERE ts > now() - interval '2 hours'
"""


def _probe_limit(probe: str, above: bool, sun_altitude: float | None) -> float:
    """How far a wall probe may be from the middle value; an unknown sun altitude counts as night."""
    in_the_sun = probe == "temp_south" and above and sun_altitude is not None and sun_altitude > 0
    return SOUTH_SUN_OFF_MEDIAN_F if in_the_sun else PROBE_OFF_MEDIAN_F


def probes_alert(rows: Sequence[Mapping]) -> dict | None:
    judged, far, spread = 0, {}, 0.0
    for row in rows:
        values = {p: float(row[p]) for p in WALL_PROBES if row[p] is not None}
        if len(values) < 3:
            continue
        judged += 1
        middle = statistics.median(values.values())
        spread = max(spread, max(values.values()) - min(values.values()))
        for p, v in values.items():
            if abs(v - middle) > _probe_limit(p, v > middle, row["solar_altitude_deg"]):
                far.setdefault(p, []).append(abs(v - middle))
    off = {p: distances for p, distances in far.items() if len(distances) >= 0.9 * judged}
    if judged < PROBE_MIN_ROWS or not off:
        return None
    farthest = max(max(distances) for distances in off.values())
    return _warning(
        "probes_disagree",
        "climate.wall_probes",
        "sensor",
        f"{', '.join(sorted(off))}: over {PROBE_OFF_MEDIAN_F:.0f} F from the middle value of the wall probes for "
        f"2 hours (up to {farthest:.1f} F)",
        {
            "rows": judged,
            "disagreeing": max(len(distances) for distances in off.values()),
            "max_spread_f": round(spread, 2),
            "off_median": sorted(off),
        },
        round(farthest, 2),
        PROBE_OFF_MEDIAN_F,
    )


# ── Gap 18: an owner-held value changed by something else ────────────────────
# The newest desired row for a setting (not an esp32 observation, not a smoke sentinel) is the owner's ('manual'),
# the controller confirmed it more than 15 minutes ago, and the readbacks have differed from it for 15 minutes: the
# newest readback differs and the first differing readback since the last matching one (or the confirmation) is over
# 15 minutes old. Readbacks are stored on change, so no count of rows in a window is required (release 3 review
# ALERTS-3).
# Held values older than 30 days are not watched (the dispatcher re-writes manual values in force). The four legacy
# band scalars are left out (unused under the on-chip band, K1).
OWNER_HELD_SQL = """
WITH held AS (
    SELECT DISTINCT ON (c.parameter) c.parameter, c.value, c.source, c.confirmed_at
      FROM setpoint_changes c
     WHERE c.ts > now() - interval '30 days' AND c.source <> 'esp32' AND c.source NOT LIKE 'smoke%'
       AND c.parameter NOT IN ('temp_low', 'temp_high', 'vpd_low', 'vpd_high')
       AND c.parameter IN (SELECT DISTINCT parameter FROM setpoint_changes
                            WHERE source = 'manual' AND ts > now() - interval '30 days')
     ORDER BY c.parameter, c.ts DESC
), judged AS (
    SELECT h.parameter, h.value AS held, d.first_differ, d.device
      FROM held h
     CROSS JOIN LATERAL (
            SELECT max(s.ts) AS last_same FROM setpoint_snapshot s
             WHERE s.parameter = h.parameter AND s.ts >= h.confirmed_at
               AND abs(s.value - h.value) <= greatest(0.001, abs(h.value) * 0.001)) m
     CROSS JOIN LATERAL (
            SELECT min(s.ts) AS first_differ, (array_agg(s.value ORDER BY s.ts DESC))[1] AS device
              FROM setpoint_snapshot s
             WHERE s.parameter = h.parameter AND s.ts >= h.confirmed_at AND s.ts > COALESCE(m.last_same, '-infinity')) d
     WHERE h.source = 'manual' AND h.confirmed_at < now() - interval '15 minutes'
)
SELECT parameter, held, device FROM judged
 WHERE first_differ < now() - interval '15 minutes' ORDER BY parameter LIMIT 20
"""


def owner_held_alert(rows: Sequence[Mapping]) -> dict | None:
    if not rows:
        return None
    changed = {r["parameter"]: [float(r["held"]), float(r["device"])] for r in rows}
    return _warning(
        "owner_value_changed",
        "setpoint.owner_held",
        "system",
        "Owner-held setting(s) changed on the controller by something else for 15 minutes: "
        + ", ".join(f"{k} held {v[0]:g}, reads {v[1]:g}" for k, v in sorted(changed.items())),
        {"changed": changed},
        float(len(changed)),
        None,
    )


# ── Safeguard 2 of contracts/last-resort-thermometer.md (RULINGS AA1; host release 3) ─────────────────────────────
# The note's table (section 4): "Outdoor source none | `Outdoor Source` = `none` | none | **page** when combined with
# any indoor degradation; warning alone", and the first failure it pairs with: "Indoor running on the case probe only
# (walls lost) | `sensor_degraded_active` true; each wall probe's columns go stale | ... | **page** on
# `sensor_degraded_active` for 10 min, or two or more wall probes stale". "Any indoor degradation" is read here as
# fewer than the full set of wall probes valid (Active Probe Count below 4, the firmware's count of fresh wall probes
# behind Avg Temp, on every diagnostics row of the 10 minutes) or the case probe alone (no wall probe value in the
# 10 minutes of climate rows). `sensor_degraded_active` is stored since release 3 (diagnostics.sensor_degraded_active)
# and pages on its own through monitoring-stack's VerdifyControllerSensorDegraded (critical, 1 for 10 minutes), so it
# is not judged again here. The page needs both held 10 minutes; the
# warning alone (outdoor_source_none) and the case-only page (case_sensor_only, HOST-LAW) stay as they are.
# No row opens while a reading is absent or unknown: the newest outdoor_source row must be at most 600 s old (it is
# stored on every receipt, every 300 s) with a value the contract names, and every diagnostics row of the window must
# carry a probe count (a reconnect or a build before phase 2 publishes nothing, so nothing opens).
OUTDOOR_SOURCES = ("station", "intake", "none")
OUTDOOR_FRESH_S = 600.0
BLIND_HELD_S = 600.0
OUTDOOR_BLIND_SQL = """
WITH r AS (
    SELECT ts, value FROM system_state WHERE entity = 'outdoor_source' AND ts > now() - interval '2 hours'
), ok AS (SELECT max(ts) AS t FROM r WHERE value <> 'none'),
d AS (SELECT count(*)::int AS diag_rows,
             count(*) FILTER (WHERE active_probe_count IS NULL)::int AS diag_unknown,
             count(*) FILTER (WHERE active_probe_count < 4)::int AS diag_short,
             min(active_probe_count)::int AS fewest
        FROM diagnostics WHERE ts > now() - interval '10 minutes'),
c AS (SELECT count(*)::int AS rows,
             count(*) FILTER (WHERE COALESCE(temp_north, temp_south, temp_east, temp_west) IS NOT NULL)::int AS wall_rows,
             count(temp_case)::int AS case_rows
        FROM climate WHERE ts > now() - interval '10 minutes')
SELECT (SELECT value FROM r ORDER BY ts DESC LIMIT 1) AS current,
       EXTRACT(EPOCH FROM now() - (SELECT max(ts) FROM r))::double precision AS newest_age_s,
       EXTRACT(EPOCH FROM now() - (SELECT min(r.ts) FROM r, ok
                                    WHERE r.value = 'none' AND r.ts > COALESCE(ok.t, '-infinity')))::double precision
           AS none_age_s,
       d.diag_rows, d.diag_unknown, d.diag_short, d.fewest, c.rows, c.wall_rows, c.case_rows
  FROM d, c
"""


def _outdoor_known(row: Mapping) -> bool:
    return (
        row["current"] in OUTDOOR_SOURCES
        and row["newest_age_s"] is not None
        and float(row["newest_age_s"]) <= OUTDOOR_FRESH_S
    )


def outdoor_blind_alert(row: Mapping | None) -> dict | None:
    if not row or not _outdoor_known(row) or row["current"] != "none" or row["none_age_s"] is None:
        return None
    if float(row["none_age_s"]) < BLIND_HELD_S:
        return None
    walls_short = row["diag_rows"] >= 3 and row["diag_unknown"] == 0 and row["diag_short"] == row["diag_rows"]
    case_only = row["rows"] >= 3 and row["wall_rows"] == 0 and row["case_rows"] > 0
    if not (walls_short or case_only):
        return None
    fewest = None if row["diag_unknown"] or row["fewest"] is None else int(row["fewest"])
    which = "case probe only" if case_only else f"{fewest} of 4 wall probes valid"
    return _alert(
        "critical",
        "outdoor_none_indoor_degraded",
        "system.outdoor_source",
        "sensor",
        "No outdoor reading and the indoor probes degraded for 10 minutes: one more failure leaves the controller "
        + f"blind ({which})",
        {"none_s": round(float(row["none_age_s"]), 1), "fewest_wall_probes": fewest, "case_only": case_only},
        round(float(row["none_age_s"]), 1),
        BLIND_HELD_S,
    )


# The note's table: "Outdoor on the intake probe only (station lost) | `Outdoor Source` = `intake` | none | warning
# after 30 min (the station or WiFi path is down, so only the bus is left)".
INTAKE_ONLY_AFTER_S = 1800.0
INTAKE_ONLY_SQL = """
WITH r AS (
    SELECT ts, value FROM system_state WHERE entity = 'outdoor_source' AND ts > now() - interval '2 hours'
), other AS (SELECT max(ts) AS t FROM r WHERE value <> 'intake')
SELECT (SELECT value FROM r ORDER BY ts DESC LIMIT 1) AS current,
       EXTRACT(EPOCH FROM now() - (SELECT max(ts) FROM r))::double precision AS newest_age_s,
       EXTRACT(EPOCH FROM now() - (SELECT min(r.ts) FROM r, other
                                    WHERE r.value = 'intake' AND r.ts > COALESCE(other.t, '-infinity')))::double precision
           AS intake_age_s
"""


def intake_only_alert(row: Mapping | None) -> dict | None:
    if not row or not _outdoor_known(row) or row["current"] != "intake" or row["intake_age_s"] is None:
        return None
    if float(row["intake_age_s"]) < INTAKE_ONLY_AFTER_S:
        return None
    return _warning(
        "outdoor_intake_only",
        "system.outdoor_source",
        "sensor",
        "Weather station broadcast missing for 30 minutes: the outdoor reading comes from the intake probe only, on "
        "the same sensor bus as every indoor probe",
        {"intake_s": round(float(row["intake_age_s"]), 1)},
        round(float(row["intake_age_s"]), 1),
        INTAKE_ONLY_AFTER_S,
    )


# The note's third row ("Bus watchdog restarts | uptime resets, logs | none | warning on two restarts within an
# hour") is not built: the host cannot tell a sensor-bus watchdog restart from any other software restart. Every
# restart path (the bus watchdog, the doubly blind restart, an OTA, the restart button) goes through
# esp_restart()/App.safe_reboot(), so Reset Reason reads "Software reset" for all of them, and the watchdog's
# ESP_LOGE line is written just before the restart and is not stored (esp32_logs holds WARN lines only). The missing
# reading is a restart cause the controller keeps across the restart and publishes after boot. Note also that the
# firmware cannot make two bus restarts within one hour: the plain rule waits 3,600 s, the doubly blind rule 10 min
# for the first and 60 min for each next one (lib/running_alone.h).


# ── vp#1670: the gas furnace cannot hold the band (RULINGS AA6; host release 3) ──────────────────────────────────
# https://github.com/jvallery/verdify-platform/issues/1670 . One warning when heat2 (the gas furnace, the backup
# behind the electric heat1) was on for at least 90 % of the last hour and the house's 10-minute mean is more than 1 F
# below the served band's low edge. heat2 rows are stored on change, so the state at the start of the hour comes
# from the newest row before it (within 7 days, else unknown and nothing opens), and the controller must be
# reporting (3 or more climate rows in 10 minutes), so a dark controller's last "on" does not count as running.
# Backtest (2026-11-16, 5-minute ticks): 2026-01-23 to 01-26, 199 of 1,153 ticks in 9 episodes; the 30 days to
# 2026-11-16, none of 8,641.
# vp#2368: the second way to open it finds a furnace that gives no heat on a mild day, while the electric heater still
# holds the house: heat2 on for the whole hour, above 25 F outdoors on average. With a flame that does not happen: of
# 1,505 runs above 20 F outdoors from 2026-11-17 to 12-23 the longest took 46 minutes. It counts only while the weather
# station gave the outdoor temperature for the whole hour: when the station falls silent, the controller sends its last
# value again every minute, and that one can be hours old.
FURNACE_ON_FRACTION = 0.9
FURNACE_BELOW_BAND_F = 1.0
FURNACE_WHOLE_HOUR = 0.999
FURNACE_MILD_OUTDOOR_F = 25.0
FURNACE_SQL = """
WITH prior AS (
    SELECT state FROM equipment_state
     WHERE equipment = 'heat2' AND ts <= now() - interval '1 hour' AND ts > now() - interval '7 days'
     ORDER BY ts DESC LIMIT 1
), ev AS (
    SELECT now() - interval '1 hour' AS ts, state FROM prior
    UNION ALL
    SELECT ts, state FROM equipment_state WHERE equipment = 'heat2' AND ts > now() - interval '1 hour'
), iv AS (SELECT ts, state, COALESCE(lead(ts) OVER (ORDER BY ts), now()) AS nxt FROM ev),
h AS (SELECT avg(temp_avg) AS house, count(*)::int AS house_rows
        FROM climate WHERE ts > now() - interval '10 minutes' AND temp_avg IS NOT NULL)
SELECT EXISTS (SELECT 1 FROM prior) AS known,
       (COALESCE((SELECT sum(EXTRACT(EPOCH FROM nxt - ts)) FROM iv WHERE state), 0) / 3600.0)::double precision
           AS on_fraction,
       fn_crop_band_value('house', 'temp_low', now()) AS lo, h.house, h.house_rows,
       (SELECT avg(outdoor_temp_f) FROM climate
         WHERE ts > now() - interval '1 hour'
           AND (SELECT bool_and(value = 'station') FROM system_state
                 WHERE entity = 'outdoor_source' AND ts > now() - interval '1 hour')) AS outdoor
  FROM h
"""


def furnace_alert(row: Mapping | None) -> dict | None:
    if not row or not row["known"] or row["lo"] is None or row["house"] is None or row["house_rows"] < 3:
        return None
    frac, house, lo = float(row["on_fraction"]), float(row["house"]), float(row["lo"])
    outdoor = None if row["outdoor"] is None else float(row["outdoor"])
    details = {"on_fraction": round(min(frac, 1.0), 3), "house_f": round(house, 2), "band_low_f": round(lo, 2)}
    if outdoor is not None:
        details["outdoor_f"] = round(outdoor, 2)
    if frac >= FURNACE_ON_FRACTION and house < lo - FURNACE_BELOW_BAND_F:
        text = (
            f"Gas furnace on {frac:.0%} of the last hour and the house still {lo - house:.1f} F below the band's low "
            f"edge ({house:.1f} F, band low {lo:.1f} F)"
        )
        metric, threshold = round(lo - house, 2), FURNACE_BELOW_BAND_F
    elif frac >= FURNACE_WHOLE_HOUR and outdoor is not None and outdoor > FURNACE_MILD_OUTDOOR_F:
        text = (
            f"Gas furnace on for the whole last hour although it was {outdoor:.0f} F outdoors: it gives little or no "
            f"heat ({house:.1f} F in the house)"
        )
        metric, threshold = round(outdoor, 2), FURNACE_MILD_OUTDOOR_F
    else:
        return None
    return _warning("furnace_saturated", "equipment.heat2", "equipment", text, details, metric, threshold)


# ── Controller restarts (RULINGS AF8, verification finding OBS-F3; host release 3) ──────────────────────────────────
# The controller counts its own restarts (restart_count). Each step of the count is one restart, however long the
# controller was silent before the row that reports it. The count starts again when its storage is erased and stays 0
# while it cannot be stored. Such a restart counts as one, and where the count stays the same, a running time shorter
# than before or than the silence shows it. The firmware version is the newest non-NULL one before the boot (from 24 h
# before the silence) and the first after it (to 30 min after the row): the same version before and after is an
# unplanned restart, whatever the reset reason (the bus watchdog and the restart button both report
# "Software reset"); a changed version is a flash and stays quiet. A restart whose version after the boot is not stored
# yet, or with none stored before it, is not judged (the next pass judges it once the version arrives).
REBOOT_WINDOW_MIN = 60
REBOOT_CRITICAL_COUNT = 3
REBOOT_SQL = """
WITH d AS (
    (SELECT ts, uptime_s, restart_count
       FROM diagnostics
      WHERE uptime_s IS NOT NULL AND restart_count IS NOT NULL AND ts <= now() - make_interval(mins => $1)
      ORDER BY ts DESC LIMIT 1)
    UNION ALL
    SELECT ts, uptime_s, restart_count
      FROM diagnostics
     WHERE uptime_s IS NOT NULL AND restart_count IS NOT NULL AND ts > now() - make_interval(mins => $1)
), r AS (
    SELECT ts, ts - make_interval(secs => uptime_s) AS boot_ts, uptime_s, restart_count,
           lag(ts) OVER w AS prev_ts, lag(uptime_s) OVER w AS prev_up, lag(restart_count) OVER w AS prev_count
      FROM d
    WINDOW w AS (ORDER BY ts)
)
SELECT r.ts, r.boot_ts, r.uptime_s,
       CASE WHEN r.prev_count > 0 AND r.restart_count > r.prev_count
            THEN r.restart_count - r.prev_count ELSE 1 END AS restarts,
       (SELECT firmware_version FROM diagnostics
         WHERE firmware_version IS NOT NULL AND ts < r.boot_ts AND ts > r.prev_ts - interval '24 hours'
         ORDER BY ts DESC LIMIT 1) AS fw_before,
       (SELECT firmware_version FROM diagnostics
         WHERE firmware_version IS NOT NULL AND ts >= r.boot_ts AND ts <= r.ts + interval '30 minutes'
         ORDER BY ts LIMIT 1) AS fw_after,
       (SELECT reset_reason FROM diagnostics
         WHERE reset_reason IS NOT NULL AND ts >= r.boot_ts AND ts <= r.ts + interval '30 minutes'
         ORDER BY ts LIMIT 1) AS reset_reason
  FROM r
 WHERE r.restart_count <> r.prev_count OR r.uptime_s < r.prev_up OR r.boot_ts > r.prev_ts + interval '30 seconds'
 ORDER BY r.ts
"""


def reboot_alert(rows: Sequence[Mapping]) -> dict | None:
    unplanned = [r for r in rows if r["fw_before"] and r["fw_after"] and r["fw_before"] == r["fw_after"]]
    if not unplanned:
        return None
    newest = unplanned[-1]
    count = sum(r["restarts"] for r in unplanned)
    reason = newest["reset_reason"] or "unknown"
    severity = "critical" if count >= REBOOT_CRITICAL_COUNT else "warning"
    return _alert(
        severity,
        "esp32_reboot",
        "diag.uptime_s",
        "system",
        f"Controller restarted without a flash ({reason}); {count} reported in the last {REBOOT_WINDOW_MIN} minutes on "
        f"{newest['fw_after']}",
        {
            "uptime_s": max(float(newest["uptime_s"]), 0.0),
            "reset_reason": reason,
            "restarts_60m": count,
            "firmware_version": newest["fw_after"],
        },
        float(count),
        float(REBOOT_CRITICAL_COUNT),
    )


async def reboot_check(conn) -> tuple[dict | None, frozenset[str]]:
    """The esp32_reboot envelope for alert_monitor block 6, and the types to keep open because the read failed."""
    rows = await _read(conn, REBOOT_SQL, REBOOT_WINDOW_MIN, many=True)
    if rows is _READ_FAILED:
        return None, frozenset({"esp32_reboot"})
    return reboot_alert(rows), frozenset()


# ── band_device_db_divergence, law-record branch (verification OBS-46/47; decision 6, plan 9) ─────────────────────
# Once the law runs, the band the controller enforces is climate_law_state `b` (temp low, temp high F; VPD low,
# high kPa), and the third flash removes the target entities the older branches read. Each of the newest three law
# records of the last 10 minutes is compared with fn_band_setpoints at its own time; the warning opens when all three
# are off by more than 1.0 F or 0.10 kPa (the OBS-47 tolerance), so one record at a curve knot does not open it.
# No climate_law_state row (every build before the law flash) or a newest record over 180 s old: this branch is
# silent and returns law_present False, and the target and edge branches judge as before.
LAW_BAND_TEMP_F = 1.0
LAW_BAND_VPD_KPA = 0.10
LAW_BAND_RECORDS = 3
LAW_BAND_FRESH_S = 180.0
LAW_BAND_SQL = """
SELECT s.ts, s.value, EXTRACT(EPOCH FROM now() - s.ts)::double precision AS age_s,
       b.temp_low, b.temp_high, b.vpd_low, b.vpd_high
  FROM (SELECT ts, value FROM system_state
         WHERE entity = 'climate_law_state' AND ts > now() - interval '10 minutes'
         ORDER BY ts DESC LIMIT 3) s
  CROSS JOIN LATERAL fn_band_setpoints(s.ts) b
 ORDER BY s.ts DESC
"""


def law_band_alert(rows: Sequence[Mapping]) -> tuple[dict | None, bool]:
    """(the law-branch band_device_db_divergence warning or None, whether a fresh law record exists)."""
    diffs = []
    for row in rows:
        law = _law(row["value"])
        band = law.get("b") if law else None
        edges = (row["temp_low"], row["temp_high"], row["vpd_low"], row["vpd_high"])
        if not isinstance(band, (list, tuple)) or len(band) != 4 or any(e is None for e in edges):
            continue
        try:
            t = max(abs(float(band[0]) - float(edges[0])), abs(float(band[1]) - float(edges[1])))
            v = max(abs(float(band[2]) - float(edges[2])), abs(float(band[3]) - float(edges[3])))
        except (TypeError, ValueError):
            continue
        diffs.append((t, v, float(row["age_s"])))
    if not diffs or diffs[0][2] > LAW_BAND_FRESH_S:
        return None, False
    off = [d for d in diffs if d[0] > LAW_BAND_TEMP_F or d[1] > LAW_BAND_VPD_KPA]
    if len(diffs) < LAW_BAND_RECORDS or len(off) < LAW_BAND_RECORDS:
        return None, True
    temp_d, vpd_d = max(d[0] for d in off), max(d[1] for d in off)
    return (
        _warning(
            "band_device_db_divergence",
            None,
            "climate",
            f"Band the controller enforces (law record) differs from the database band: max ΔT {temp_d:.2f} °F / "
            f"ΔVPD {vpd_d:.3f} kPa on the last {LAW_BAND_RECORDS} records (a clock fault or an unsynced band)",
            {
                "max_temp_abs_diff": round(temp_d, 3),
                "max_vpd_abs_diff": round(vpd_d, 3),
                "device_age_s": round(max(diffs[0][2], 0.0), 1),
            },
            round(max(temp_d / LAW_BAND_TEMP_F, vpd_d / LAW_BAND_VPD_KPA), 3),
            1.0,
        )
        | {"zone": "house"},
        True,
    )


# ── relay_counter_mismatch (RULINGS AF7): the controller's own relay counters against the stored edges ──────────────
# v_relay_counter_reconciliation_daily (migration 315) holds, per local day and relay, the starts (fans: and run
# seconds) summed from relay_counters deltas beside daily_relay_record's figures from the stored edges. The daily
# record stays the source; this only says the two disagree. Yesterday's complete rows only, so each relay warns at
# most once a day and the row closes at the next local midnight. Tolerance: the live data from the phase 2 flash
# (2026-11-16 19:48Z to 21:58Z: fog 3 and 3, heat1 1 and 1, the rest 0 and 0, fan run 0 and 0) agreed exactly; the
# allowance covers a start or a run that straddles midnight against the counters' sample cadence (about 25 min)
# and a restart's lost increments. A boot needs no allowance of its own: the ingestor stores the OFF edge at the boot
# and one ON edge for every relay first reported ON after it (#1734), so the stored edges show that start. A day
# whose record was computed before the day ended reads 'record_early' (317) and, like every other comparison but
# 'complete', is not judged. A day with fewer than 2 counter rows is not judged.
COUNTER_STARTS_ABS = 2
COUNTER_RUN_S_ABS = 1800
COUNTER_REL = 0.10
COUNTER_MIN_ROWS = 2
COUNTER_RECONCILE_SQL = """
SELECT date, equipment, counter_starts, record_starts, starts_difference,
       counter_run_s, record_run_s, run_s_difference, counter_rows
  FROM v_relay_counter_reconciliation_daily
 WHERE greenhouse_id = 'vallery' AND comparison = 'complete'
   AND date = (now() AT TIME ZONE 'America/Denver')::date - 1
 ORDER BY equipment
"""


# The view computes every day since 2026-11-16 to answer for yesterday: 5 s, and longer each day. Yesterday's complete
# rows no longer change with the five-minute cycle, so they are read once an hour. Until they are there (the record is
# computed some time after midnight), and after a failed read, each cycle asks.
COUNTER_REREAD_S = 3600
_counter_rows: tuple[date, float, list] | None = None


async def _yesterdays_counters(conn, clock=time.monotonic):
    global _counter_rows
    today = datetime.now(ZoneInfo("America/Denver")).date()
    if _counter_rows and _counter_rows[0] == today and clock() - _counter_rows[1] < COUNTER_REREAD_S:
        return _counter_rows[2]
    rows = await _read(conn, COUNTER_RECONCILE_SQL, many=True)
    _counter_rows = (today, clock(), rows) if rows is not _READ_FAILED and rows else None
    return rows


def counter_mismatch_alerts(rows: Sequence[Mapping]) -> list[dict]:
    """One relay_counter_mismatch warning per relay whose counter figures for yesterday are outside the tolerance."""
    out = []
    for r in rows:
        if r["counter_rows"] is None or int(r["counter_rows"]) < COUNTER_MIN_ROWS or r["record_starts"] is None:
            continue
        rec_starts = int(r["record_starts"])
        d_starts = abs(int(r["starts_difference"] or 0))
        starts_tol = max(COUNTER_STARTS_ABS, COUNTER_REL * rec_starts)
        d_run = abs(float(r["run_s_difference"])) if r["run_s_difference"] is not None else 0.0
        run_tol = max(COUNTER_RUN_S_ABS, COUNTER_REL * float(r["record_run_s"] or 0))
        if d_starts <= starts_tol and d_run <= run_tol:
            continue
        day, eq = str(r["date"]), str(r["equipment"])
        run = (
            f"; run {int(r['counter_run_s'])} s against {round(float(r['record_run_s'] or 0))} s"
            if r["counter_run_s"] is not None
            else ""
        )
        out.append(
            _warning(
                "relay_counter_mismatch",
                f"equipment.{eq}.counters.{day}",
                "equipment",
                f"{eq} on {day}: the controller counted {int(r['counter_starts'])} starts, the stored edges "
                f"{rec_starts}{run} (missed or extra relay events in the record)",
                {
                    "day": day,
                    "equipment": eq,
                    "counter_starts": int(r["counter_starts"]),
                    "record_starts": rec_starts,
                    "counter_run_s": int(r["counter_run_s"]) if r["counter_run_s"] is not None else None,
                    "record_run_s": round(float(r["record_run_s"]), 1) if r["record_run_s"] is not None else None,
                },
                round(max(d_starts / starts_tol, d_run / run_tol), 3),
                1.0,
            )
        )
    return out


H3_TYPES = (
    "reviewer_wrote_climate",
    "law_state_stale",
    "wetting_below_vpd_band",
    "drying_meter_fault",
    "relay_counters_backstep",
    "utility_out_of_baseline",
    "drying_refused_all_day",
    "probes_disagree",
    "owner_value_changed",
    "outdoor_none_indoor_degraded",
    "outdoor_intake_only",
    "furnace_saturated",
    "relay_counter_mismatch",
)


async def coverage_cycle_h3(conn) -> tuple[list[dict], frozenset[str], frozenset[str]]:
    """The host release 3 checks; the counter checks share one read of the controller's boots."""
    alerts, failed, unproven = [], set(), set()

    def judge(alert_type, got, fn, *extra):
        _judge(alerts, failed, unproven, alert_type, got, fn, *extra)

    judge("reviewer_wrote_climate", await _read(conn, REVIEWER_WRITE_SQL), reviewer_write_alert)
    judge("law_state_stale", await _read(conn, LAW_STATE_SQL), law_state_alert)
    judge("wetting_below_vpd_band", await _read(conn, WETTING_SQL, WETTING_RELAYS, WETTING_HELD_S), wetting_alert)
    boots = await _read(conn, _BOOTS_SQL, many=True)
    for alert_type, sql, fn in (
        ("drying_meter_fault", DRYING_SQL, drying_meter_alert),
        ("relay_counters_backstep", RELAY_COUNTERS_SQL, relay_counters_alert),
    ):
        if boots is _READ_FAILED:
            failed.add(alert_type)
            continue
        judge(alert_type, await _read(conn, sql, many=True), fn, boots)
    judge("utility_out_of_baseline", await _read(conn, UTILITY_SQL, many=True), utility_alert)
    judge("drying_refused_all_day", await _read(conn, DRYING_REFUSED_SQL), drying_refused_alert)
    judge("probes_disagree", await _read(conn, PROBES_SQL, many=True), probes_alert)
    judge("owner_value_changed", await _read(conn, OWNER_HELD_SQL, many=True), owner_held_alert)
    judge("outdoor_none_indoor_degraded", await _read(conn, OUTDOOR_BLIND_SQL), outdoor_blind_alert)
    judge("outdoor_intake_only", await _read(conn, INTAKE_ONLY_SQL), intake_only_alert)
    judge("furnace_saturated", await _read(conn, FURNACE_SQL), furnace_alert)
    try:
        counters = await _yesterdays_counters(conn)
    except Exception as e:
        failed.add("relay_counter_mismatch")
        log.warning("coverage alert reconciliation read failed: %s", e)
    else:
        _judge(alerts, failed, unproven, "relay_counter_mismatch", counters, counter_mismatch_alerts, many=True)
    return alerts, frozenset(failed), frozenset(unproven)


# ── soil_dryout: hysteresis and offline probes (contracts/alert-coverage.md, Noise) ──
SOIL_DRYOUT_RESOLVE_ABOVE_WILT = 1.0
SOIL_OPEN_ROWS_SQL = """
SELECT alert_type, sensor_id FROM alert_log
 WHERE alert_type IN ('soil_dryout', 'soil_sensor_offline', 'sensor_offline')
   AND resolved_at IS NULL AND disposition IN ('open', 'acknowledged')
"""


def soil_probe_offline(open_rows: Sequence[Mapping], probe_sensor_id: str, col: str) -> bool:
    """True when the probe (``soil.south_1``) or its column has an open offline row: no dryout judgement then."""
    names = {probe_sensor_id, f"{probe_sensor_id}.{col}", f"climate.{col}"}
    return any(r["alert_type"] != "soil_dryout" and r["sensor_id"] in names for r in open_rows)


def soil_dryout_hold(
    open_rows: Sequence[Mapping], key_sensor_id: str, latest_pct: float | None, wilt_pct: float
) -> bool:
    """An open soil_dryout row stays open until the probe reads at least 1 point above wilt (no flap at the line)."""
    is_open = any(r["alert_type"] == "soil_dryout" and r["sensor_id"] == key_sensor_id for r in open_rows)
    return is_open and latest_pct is not None and latest_pct < wilt_pct + SOIL_DRYOUT_RESOLVE_ABOVE_WILT
