"""Causal outdoor-age merge from original source events, never cached action snapshots."""

import csv
import datetime as dt
import gzip
import json
import math
from pathlib import Path

ESTIMATE = "conservative_change_observation"
DEVICE = "device_reported_original_callback"
OUTDOOR_COLUMNS = (
    "outdoor_data_age_s",
    "outdoor_observation_ts",
    "outdoor_freshness_basis",
    "outdoor_device_reported_age_s",
    "outdoor_device_event_id",
    "outdoor_device_event_sha256",
    "outdoor_device_runtime_id",
    "outdoor_device_generation",
)


def instant(value):
    timestamp = dt.datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("outdoor source timestamp must be timezone-aware")
    return timestamp


# The ledger began with this event. For older rows no export ever had more than the estimate.
FIRST_DEVICE_AGE = instant("2026-10-01T03:59:59.795572+00:00")


class OutdoorAge:
    def __init__(self):
        self.seen = set()
        self.active = None
        self.native_started = False

    def observe(self, event):
        self.active = None
        if event["event_kind"] != "weather":
            return
        key = (event["source_runtime_instance_id"], event["source_connection_generation"])
        first = key not in self.seen
        self.seen.add(key)
        # Parse exactly the one original callback object; never merge partial rows.
        try:
            payload = json.loads(event["value"])
            # Old emitter history has no exact-age capability. Once observed,
            # every subsequent missing/malformed event stays stale without proxy fallback.
            if "outdoor_data_age_s" in payload:
                self.native_started = True
            if first or int(key[1]) < 1:
                return
            age = payload["outdoor_data_age_s"]
            if isinstance(age, bool) or not isinstance(age, (int, float)) or not math.isfinite(age):
                return
            # 99999 is the device's explicit missing-input stale sentinel.
            if not 0 <= age <= 99999 or not isinstance(payload.get("outdoor_fresh"), bool):
                return
            self.active = (dict(event), float(age), payload["outdoor_fresh"])
        except (ValueError, TypeError, KeyError):
            return

    def project(self, climate):
        if not self.native_started:
            return {
                "outdoor_data_age_s": climate.get("outdoor_data_age_s", ""),
                "outdoor_observation_ts": climate.get("outdoor_observation_ts", ""),
                "outdoor_freshness_basis": ESTIMATE,
            }
        result = {
            "outdoor_data_age_s": "",
            "outdoor_observation_ts": "",
            "outdoor_freshness_basis": "native_unavailable_stale",
        }
        if self.active is None:
            return result
        event, reported, fresh = self.active
        elapsed = (instant(climate["ts"]) - instant(event["ts"])).total_seconds()
        if elapsed < 0:
            raise ValueError("future outdoor source event")
        # Ceiling never makes a fractional elapsed age younger on uint replay conversion.
        age = min(99999, math.ceil(reported + elapsed)) if fresh else 99999
        return {
            "outdoor_data_age_s": age,
            "outdoor_observation_ts": event["ts"],
            "outdoor_freshness_basis": DEVICE,
            "outdoor_device_reported_age_s": reported,
            "outdoor_device_event_id": event["event_id"],
            "outdoor_device_event_sha256": event["event_sha256"],
            "outdoor_device_runtime_id": event["source_runtime_instance_id"],
            "outdoor_device_generation": event["source_connection_generation"],
        }


class EarlierExport:
    """The outdoor columns that an earlier export has for rows older than the events: the ledger keeps 35 days (342)."""

    def __init__(self, outfile):
        self.rows, self.kept, self.lost, self.reached = {}, [], [], False
        packed = Path(f"{outfile}.gz")
        if packed.exists():
            handle = gzip.open(packed, "rt", newline="")
        elif Path(outfile).exists():
            handle = Path(outfile).open(newline="")
        else:
            return
        with handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                if row.get("outdoor_freshness_basis") not in (None, "", ESTIMATE):
                    self.rows[instant(row["ts"])] = tuple(row.get(name) or "" for name in OUTDOOR_COLUMNS)

    def fill(self, climate, outdoor):
        """The columns of one row: from the events as soon as they give an age of the device, before that from here."""
        self.reached = self.reached or outdoor["outdoor_freshness_basis"] == DEVICE
        if self.reached:
            return outdoor
        moment = instant(climate["ts"])
        if moment in self.rows:
            self.kept.append(climate["ts"])
            return dict(zip(OUTDOOR_COLUMNS, self.rows[moment], strict=True))
        if moment >= FIRST_DEVICE_AGE and outdoor["outdoor_freshness_basis"] == ESTIMATE:
            self.lost.append(climate["ts"])
        return outdoor

    def report(self):
        """One line for the rows that keep their columns, one for the rows whose device age is gone."""
        lines = []
        if self.kept:
            lines.append(
                f"  {len(self.kept)} rows from {self.kept[0]} to {self.kept[-1]} are older than the events in the "
                "database and keep the outdoor age of the earlier export"
            )
        if self.lost:
            lines.append(
                f"  LOST: the outdoor age that the device reported for {len(self.lost)} rows from {self.lost[0]} to "
                f"{self.lost[-1]}. Neither the database nor an earlier export has it; these rows hold the estimate"
            )
        return lines
