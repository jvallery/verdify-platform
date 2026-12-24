"""The daily review's prompt (climate refactor 5.1, plan section 7).

Pure functions: the ingestor's review task builds the context from the database and renders it here, and
``scripts/planner-dry.py`` renders the same prompt from a fixture with no database and no API call. Iris (Hermes) is
a reviewer: it reads the record and stores ONE review with ``review_write``. It writes no climate value. A review may
propose a band edit and quote its simulated price from the price list below (plan section 5.7); only the owner applies
a band edit, in the dashboard's band editor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

REVIEW_PROMPT_VERSION = "review-v5"

# The trigger matrix keeps two entries (plan section 8.3): the daily review and the manual request.
DAILY_REVIEW = "DAILY_REVIEW"
MANUAL = "MANUAL"
REVIEW_EVENT_TYPES = {"daily": DAILY_REVIEW, "manual": MANUAL}

# The two weeks the furnace and fan figures stand beside: the first full days after the first controller update
# (1b062c2f), which changes the reading the law steers by. The change that puts a new law on the controller, or that
# follows a change of the band, moves them; the new weeks may still lie ahead.
REFERENCE_PERIOD = (date(2026, 12, 26), date(2027, 1, 8))

# Plan section 5.7: the simulated price of each band edit, as the difference from the law on today's band.
# Each cell is "model A / model B" (the two thermal models of section 5.1). Year and winter tables.
PRICE_LIST_COLUMNS = (
    "Band edit",
    "Therms/day",
    "kWh/day",
    "Gallons/day",
    "Starts/day",
    "Run hours/day",
    "Both in own band (points)",
    "Nights dried (of 100)",
)
PRICE_LIST_YEAR: tuple[tuple[str, ...], ...] = (
    ("Whole temperature band 2 F lower", "-0.46 / -0.43", "-1.4 / -0.9", "-5 / +13", "+1.2 / +2.7", "+2.1 / +3.7", "-6.1 / -8.9", "-10 / -14"),
    ("Whole temperature band 2 F higher", "+0.62 / +0.58", "+1.8 / +1.1", "+11 / -6", "+0.9 / +1.5", "-0.2 / -2.3", "+3.6 / +6.5", "+9 / +11"),
    ("Band at sunrise 2 F lower", "-0.15 / -0.17", "-0.3 / -0.2", "-5 / -1", "-1.5 / -0.5", "+0.5 / +0.7", "-2.4 / -3.3", "-4 / -7"),
    ("Band at solar noon 2 F lower", "-0.08 / -0.08", "-0.5 / -0.4", "+1 / +6", "+1.0 / +0.4", "+0.4 / +0.8", "-0.4 / -0.5", "-1 / +1"),
    ("Band at sunset 2 F lower", "-0.13 / -0.06", "-0.3 / -0.1", "-1 / +7", "+0.9 / +2.9", "+0.1 / +1.3", "-0.5 / -0.5", "0 / +2"),
    ("Band at solar midnight 2 F lower", "-0.02 / -0.07", "-0.3 / -0.2", "+1 / +2", "+0.7 / +0.1", "+1.3 / +1.2", "-2.8 / -4.5", "-3 / -8"),
    ("Low edge only, solar noon 2 F lower", "-0.08 / -0.08", "-0.8 / -0.8", "-5 / -3", "-1.7 / -0.6", "-0.8 / -0.5", "+0.2 / +0.5", "0 / +1"),
    ("Low edge only, sunset 2 F lower", "-0.13 / -0.06", "-0.5 / -0.4", "-4 / -1", "-1.1 / +2.3", "-0.4 / +0.1", "-0.3 / +0.2", "0 / +2"),
    ("Low edge only, noon and sunset 2 F lower", "-0.23 / -0.15", "-1.3 / -1.1", "-9 / -4", "-2.6 / +1.6", "-1.3 / -0.4", "+0.1 / +0.4", "+1 / +3"),
    ("Low edge only, noon and sunset 4 F lower", "-0.38 / -0.22", "-2.3 / -2.0", "-16 / -6", "-4.1 / +4.1", "-2.1 / -0.2", "-0.2 / +0.8", "+3 / +5"),
    ("Low edge only, sunrise and midnight 2 F higher", "+0.31 / +0.31", "+0.9 / +0.4", "+10 / +4", "+3.7 / +0.1", "+0.7 / -0.6", "+2.1 / +4.5", "+8 / +13"),
    ("High edge only, noon and sunset 2 F higher", "0.00 / 0.00", "-0.3 / -0.5", "-7 / -14", "-3.0 / +1.8", "-0.8 / -1.6", "+0.4 / +1.2", "+1 / 0"),
    ("VPD high edge 0.10 kPa higher, all day", "-0.09 / -0.04", "-0.6 / -0.1", "-20 / -11", "-4.5 / -4.5", "-0.3 / 0.0", "-0.2 / 0.0", "-1 / 0"),
    ("VPD high edge 0.10 kPa higher, noon and sunset", "-0.05 / -0.03", "-0.5 / -0.1", "-14 / -8", "-2.6 / -3.9", "-0.4 / 0.0", "+0.2 / +0.5", "-1 / 0"),
    ("VPD high edge 0.30 kPa higher, sunrise and midnight", "-0.06 / -0.01", "0.0 / -0.1", "-9 / -6", "-2.3 / -0.6", "+0.5 / +0.2", "-1.3 / -0.8", "0 / 0"),
)  # fmt: skip
PRICE_LIST_WINTER: tuple[tuple[str, ...], ...] = (
    ("Whole temperature band 2 F lower", "-0.73 / -0.64", "-2.1 / -1.1", "-23 / -6", "-5.2 / +1.4", "-1.0 / +1.0", "-4.3 / -7.6", "-13 / -23"),
    ("Whole temperature band 2 F higher", "+0.98 / +0.84", "+2.5 / +1.2", "+29 / +15", "+7.3 / -0.3", "+2.7 / +0.1", "+1.8 / +5.0", "+10 / +14"),
    ("Band at sunrise 2 F lower", "-0.24 / -0.24", "-0.1 / +0.2", "-8 / -2", "-2.5 / -1.5", "-0.1 / +0.4", "-1.8 / -3.8", "-6 / -11"),
    ("Band at solar noon 2 F lower", "-0.12 / -0.09", "-1.2 / -0.7", "-8 / -2", "-1.8 / +0.3", "-0.9 / -0.3", "+0.5 / +0.8", "-1 / +1"),
    ("Band at sunset 2 F lower", "-0.21 / -0.09", "-0.5 / -0.4", "-7 / -2", "-1.4 / +4.3", "-0.4 / +0.5", "-0.4 / +0.3", "+1 / +3"),
    ("Band at solar midnight 2 F lower", "-0.05 / -0.13", "-0.5 / -0.3", "0 / 0", "+0.2 / -0.9", "+0.6 / +0.8", "-2.1 / -4.4", "-4 / -13"),
    ("Low edge only, solar noon 2 F lower", "-0.12 / -0.10", "-1.3 / -0.9", "-9 / -4", "-2.4 / -0.8", "-1.2 / -0.6", "+0.6 / +1.0", "-1 / +1"),
    ("Low edge only, sunset 2 F lower", "-0.21 / -0.09", "-0.6 / -0.5", "-7 / -3", "-1.8 / +3.8", "-0.6 / +0.3", "-0.3 / +0.4", "+1 / +3"),
    ("Low edge only, noon and sunset 2 F lower", "-0.34 / -0.20", "-1.9 / -1.4", "-15 / -7", "-4.1 / +2.8", "-1.9 / -0.4", "+0.3 / +1.0", "+2 / +4"),
    ("Low edge only, noon and sunset 4 F lower", "-0.58 / -0.27", "-3.3 / -2.3", "-27 / -9", "-6.2 / +6.7", "-3.1 / +0.1", "+0.2 / +1.7", "+5 / +7"),
    ("Low edge only, sunrise and midnight 2 F higher", "+0.51 / +0.45", "+0.6 / -0.3", "+15 / +5", "+5.1 / -0.2", "+0.6 / -1.1", "+2.7 / +6.4", "+10 / +17"),
    ("High edge only, noon and sunset 2 F higher", "0.00 / 0.00", "-0.1 / -0.1", "0 / -1", "-0.3 / -0.8", "-0.1 / -0.3", "0.0 / +0.1", "0 / 0"),
    ("VPD high edge 0.10 kPa higher, all day", "-0.16 / -0.07", "-1.0 / -0.1", "-28 / -8", "-6.8 / -2.5", "-1.2 / -0.3", "+0.4 / +0.2", "0 / -1"),
    ("VPD high edge 0.10 kPa higher, noon and sunset", "-0.09 / -0.06", "-0.8 / -0.1", "-21 / -7", "-5.0 / -2.4", "-0.9 / -0.2", "+0.3 / +0.2", "0 / -1"),
    ("VPD high edge 0.30 kPa higher, sunrise and midnight", "-0.11 / -0.01", "-0.1 / 0.0", "-11 / -1", "-2.5 / -0.2", "-0.4 / -0.1", "+0.1 / +0.1", "+1 / 0"),
)  # fmt: skip

_ROLE = """You are Iris, the daily reviewer of the Verdify greenhouse (Longmont, Colorado; orchids and tropicals).

The controller runs the climate law on its own. No agent writes a climate value, and you change nothing in the
greenhouse: your tools read, and review_write stores your review. Your job is to read the record and write ONE short
review.

What to do on this wake-up:
1. Read the record below. Use your read tools only where the record leaves a question open. What they give as current
   is the state now, not the state on the reviewed day.
2. Write the review: plain text, at most 4000 characters, numbers with units. The first paragraph holds only what needs
   the owner: the line "Needs you:", then one line for each open item, in the order given:
   "- <what is wrong, its cause if the record names it, what to do>: <age>."
   Copy the age as it stands. Items with the same cause and the same age share a line. An acknowledged item is still
   open: keep its line and say that it was acknowledged.
   When nothing is open, the whole first paragraph is "Nothing needs you."
   After an empty line comes the day: what happened, against the band, the seven days before and the reference period;
   what the relay starts, run hours, electricity, gas and water say; when drying was wanted and refused, and why;
   anything wrong that no open item names. When a plant check was entered on the reviewed day, compare it with that
   week's climate and water.
3. If, and only if, the record supports it, propose ONE band edit: the new values of the band rows it changes and
   the price-list row(s) below that price it, quoted as written, with the season (year or winter). Say what the
   owner gives up for what. Never propose an edit the price list does not price. The owner applies it in the band
   editor or does not; you do not apply it. Read your earlier proposals below first: the owner has seen them, so do not
   repeat one that is not in force, and when yours goes the other way than one of them, name it and say which figures
   have changed since.
4. Store the review with review_write(trigger_id=<the run id below>, summary=..., band_proposal=... or omitted).
   Call it exactly once. A wake-up that ends without review_write is recorded as a failed review.

How to read the record:
- heat1, the electric heater, is the primary heater: its long run time is intended. heat2, the gas furnace, is the
  backup.
- The reference period had the law and the band of today. Cold alone makes the furnace run more: name outdoor_f with
  every comparison.
- kwh_metered_24h is the power meter's figure for the whole day, and meter_coverage_pct the part of the day that the
  meter covered; under 70 % there is no figure. Quote both. therms_est comes from the furnace's run time, and water_gal
  is all metered water. The scorecard's kwh is a model's estimate, and its water_gal leaves out the water that it cannot
  match to a run: quote the record's figures.
- night_dried_out says how dry the air stood from midnight to 06:00 of that day, not that a drying run did it. The
  drying runs of that night are in scorecard(target_date=<the day before>, include_realized_dryout=true); with the day
  itself it judges the night that begins that evening.
- Above about 85 F outdoors the house cannot hold the band. That is the building's limit, not the law's.
- irrigation_status shows each watering line now, irrigation_history its runs. One missed run can stand in the
  open items, the history and the schedule: count it once. A line that shows no fault can still have missed its run."""


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _table(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    lines = [columns, ["---"] * len(columns), *rows]
    return "\n".join("|" + "|".join(_fmt(cell) for cell in line) + "|" for line in lines)


# The daily record columns shown, in order: v_daily_record's, and the day's outdoor mean, reservoir and controller.
RECORD_COLUMNS = (
    "date",
    "outdoor_f",
    "both_in_band_pct",
    "temp_in_band_pct",
    "vpd_in_band_pct",
    "night_dried_out",
    "starts_climate",
    "run_h_climate",
    "heat1_starts",
    "heat1_run_h",
    "heat2_starts",
    "heat2_run_h",
    "fan1_run_h",
    "fan2_run_h",
    "fog_starts",
    "fog_run_h",
    "kwh_metered_24h",
    "meter_coverage_pct",
    "therms_est",
    "water_gal",
    "drying_h",
    "drying_runs",
    "furnace_starts_after_drying",
    "lost_off_h",
    "reservoir_ph",
    "reservoir_ec_us_cm",
    "controller_memory_low_since_start_kb",
    "controller_restarts",
)
BAND_EDGES = ("band_temp_low", "band_temp_high", "band_vpd_low", "band_vpd_high")
BAND_ANCHORS = ("sr", "sm", "ss", "mid")


def _mean_row(label: str, rows: Sequence[Mapping[str, Any]]) -> list[Any]:
    """The mean of every record column with numbers."""
    row: list[Any] = [label]
    for column in RECORD_COLUMNS[1:]:
        values = [float(r[column]) for r in rows if r.get(column) is not None and not isinstance(r[column], bool)]
        row.append(round(sum(values) / len(values), 2) if values else None)
    return row


def _record_text(record: Sequence[Mapping[str, Any]], reference: Sequence[Mapping[str, Any]]) -> str:
    rows = [[row.get(c) for c in RECORD_COLUMNS] for row in record]
    if record[0].get("complete") is False:
        rows[0][0] = f"{rows[0][0]} so far"
    if record[1:]:
        rows.append(_mean_row(f"mean of the {len(record) - 1} days before", record[1:]))
    if reference:
        label = "reference: mean of the {} days from {} to {}".format(len(reference), *REFERENCE_PERIOD)
        rows.append(_mean_row(label, reference))
    return _table(RECORD_COLUMNS, rows)


def _age(days: int) -> str:
    return "since today" if days < 1 else "1 day" if days == 1 else f"{days} days"


def _open_items_text(
    alerts: Sequence[Mapping[str, Any]], lasted: Mapping[tuple[str, str], tuple[int | None, str]]
) -> str:
    """Every alert nobody has closed, by severity, then age. A warning or a critical one is an item for the owner,
    information is not. ``lasted``: the days of a trouble that can be older than its alert, by alert type and subject."""

    def age(alert: Mapping[str, Any]) -> tuple[int, str]:
        days, words = lasted.get((alert["alert_type"], alert["subject"]), (None, ""))
        return (days, f"{_age(days)} {words}") if days else (alert["days"], _age(alert["days"]))

    def order(alert: Mapping[str, Any]) -> tuple[int, int]:
        return ("critical", "warning", "info").index(alert["severity"]), -age(alert)[0]

    items, information = [], []
    for alert in sorted(alerts, key=order):
        times = alert["times"] or 1
        row = (
            alert["severity"],
            alert["subject"],
            age(alert)[1],
            f"{times} times since {alert['first_day']}" if times > 1 else f"{alert['days_of_7']} of the last 7 days",
            "yes" if alert["acknowledged"] else "no",
            alert["message"],
        )
        (information if alert["severity"] == "info" else items).append(row)
    columns = ("severity", "subject", "age", "raised", "acknowledged", "message")
    text = _table(columns, items) if items else "Nothing is open."
    if information:
        text += "\n\nFor information only, not an open item:\n\n" + _table(columns, information)
    return text


def price_list_text() -> str:
    """Plan section 5.7 as two tables."""
    return (
        "Each cell is model A / model B, as the difference from the law on today's band.\n\nYear:\n\n"
        + _table(PRICE_LIST_COLUMNS, PRICE_LIST_YEAR)
        + "\n\nWinter (December to February):\n\n"
        + _table(PRICE_LIST_COLUMNS, PRICE_LIST_WINTER)
    )


def _watering_need_text(need: tuple[int, int] | None) -> str:
    """The one line about a wall schedule that has not matched the pots' need for two weeks; else nothing."""
    if not need:
        return ""
    return (
        f"\n\nThe wall pots have needed another number of runs than the schedule for two weeks: {need[0]} a week needed, "
        f"{need[1]} scheduled (soil probes and water meter). Name it once as a proposal; change no schedule for it."
    )


def render_context(context: Mapping[str, Any]) -> str:
    """The record as text. ``context`` keys: open (the alerts nobody has closed), lines (one row for each watering line),
    watering_need (the wall runs a week needed and scheduled, only when they have differed for two weeks),
    reservoir (its range, the last day in it and the days since), record (rows of RECORD_COLUMNS, newest first),
    reference (the same for REFERENCE_PERIOD), band (param -> value), proposals (day and anchors of the reviewer's
    earlier band proposals, newest first; None when the read failed), drying (dr -> minutes wanted and refused; None when
    the law did not report), forecast (rows of day, min_f, max_f, min_rh), plant_checks (rows of planting_id, name, day,
    alive, new_growth, trend; absent when the read failed)."""
    parts = []
    lines = context.get("lines") or []
    reservoir = context.get("reservoir") or {}
    lasted = {
        ("irrigation_run_missed", f"irrigation.{line['line_id']}"): (line["dry_days"], "without water")
        for line in lines
    }
    lasted["reservoir_out_of_range", "device.hydro_probe"] = (reservoir.get("days"), "out of range")
    alerts = context.get("open")
    parts.append(
        "## Open items\n\n"
        + ("Not available. Take them from the alerts tool." if alerts is None else _open_items_text(alerts, lasted))
    )
    parts.append(
        "## Watering lines\n\n"
        + (
            _table(
                ("line", "last metered water", "days without water", "misses in a row", "why the newest was missed"),
                [
                    (
                        f"{line['line_id']} {line['name']}" + ("" if line["scheduled"] else ", no schedule"),
                        line["last_water"] or "never",
                        line["dry_days"],
                        line["misses"],
                        line["why"],
                    )
                    for line in lines
                ],
            )
            if lines
            else "Not available."
        )
        + _watering_need_text(context.get("watering_need"))
    )
    columns = ("range", "last_day", "days")
    parts.append(
        "## The reservoir\n\n"
        + (
            _table(("its range", "last day in range", "days since"), [[reservoir[c] for c in columns]])
            if reservoir
            else "Not available."
        )
    )
    record = context.get("record") or []
    parts.append(
        "## The daily record (newest first)\n\n"
        + (_record_text(record, context.get("reference") or []) if record else "No rows.")
    )
    band = context.get("band") or {}
    parts.append(
        "## The band in force (a value's name is edge_anchor, as in band_temp_low_sr)\n\n"
        + (
            _table(
                ("edge", *BAND_ANCHORS),
                [[edge, *(band.get(f"{edge}_{anchor}") for anchor in BAND_ANCHORS)] for edge in BAND_EDGES],
            )
            if band
            else "Not available."
        )
    )
    parts.append("## Your earlier band proposals (newest first)\n\n" + _proposals_text(context.get("proposals"), band))
    drying = context.get("drying")
    if drying is None:
        parts.append("## The law's drying record\n\nNot reported (the controller did not report the law's state).")
    else:
        refused = sorted(((why, minutes) for why, minutes in drying.items() if why != "none"), key=lambda row: -row[1])
        rows = [
            ("wanted in all", sum(drying.values())),
            ("allowed", drying.get("none", 0.0)),
            *((f"refused: {why}", minutes) for why, minutes in refused),
        ]
        parts.append(
            "## The law's drying record (minutes with drying wanted)\n\n"
            + (
                _table(("the law's answer", "minutes"), rows)
                + "\n\nHow long drying ran is drying_h in the daily record: quote that. The minutes here are counted from "
                "the law's reports, almost a minute apart, and need not equal it."
                if drying
                else "Drying was not wanted."
            )
        )
    forecast = context.get("forecast") or []
    parts.append(
        "## Forecast, next 72 h (local days)\n\n"
        + (_table(("day", "min_f", "max_f", "min_rh"), forecast) if forecast else "Not available.")
    )
    checks = context.get("plant_checks")
    columns = ("planting_id", "name", "day", "alive", "new_growth", "trend")
    parts.append(
        "## Weekly plant checks (the newest two of each planting, newest first; trend is against the week before)\n\n"
        + (_table(columns, checks) if checks else "Not available." if checks is None else "None yet.")
    )
    return "\n\n".join(parts)


def _proposals_text(proposals: Sequence[Mapping[str, Any]] | None, band: Mapping[str, Any]) -> str:
    """Each earlier proposal with the values in force now, so that the next one knows what the owner has seen."""
    if not proposals:
        return "Not available." if proposals is None else "None."
    rows = []
    for proposal in proposals:
        anchors = proposal["anchors"]
        known = [name for name in anchors if name in band]
        if any(abs(band[name] - anchors[name]) >= 0.005 for name in known):
            in_force = "no"
        else:
            in_force = "yes" if len(known) == len(anchors) else "-"
        values = ", ".join(
            f"{name} {_fmt(value)}" + (f" (now {_fmt(band[name])})" if name in band else "")
            for name, value in anchors.items()
        )
        rows.append((proposal["day"], in_force, values))
    return _table(("review of", "in force", "proposed"), rows)


def build_review_prompt(*, run_id: str, kind: str, review_date: date, context: Mapping[str, Any]) -> str:
    """The whole message Hermes receives for one review."""
    event = REVIEW_EVENT_TYPES[kind]
    header = (
        f"# {event}: review of {review_date.isoformat()} (America/Denver)\n\n"
        f"Run id (pass as trigger_id to review_write): {run_id}\n"
        f"Prompt version: {REVIEW_PROMPT_VERSION}"
    )
    return "\n\n".join(
        (
            header,
            _ROLE,
            render_context(context),
            "## The band price list (plan section 5.7)\n\n" + price_list_text(),
            f"---\nAudit: trigger_id={run_id}. End with review_write.",
        )
    )
