"""Advisory annual shared-engine reservations (#2162).

The firmware owns one scheduled run, including pulse gaps, prewet and flush.
These are nominal reservations, not predictions of occupancy or weather holds.
Warnings never veto a repair, including a repair that leaves a smaller conflict.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, timedelta

from verdify_schemas.irrigation import WEEKDAYS, LineSpec, ScheduleSpec, occurrence_start


def schedule_warnings(slots: Sequence[ScheduleSpec], lines: Sequence[LineSpec], *, today: date) -> list[str]:
    """Report every pair's conflicting dates over 366 days, including midnight.

    Disabled lines/slots and ineligible mister memberships cannot reserve water.
    Conditional fallback slots are included conservatively, explicitly labelled.
    The one-day padding catches long runs crossing either end of the horizon.
    """
    by_line = {line.line_id: line for line in lines}
    occurrences: list[tuple[float, float, ScheduleSpec, date]] = []
    last = today + timedelta(days=366)
    for slot in slots:
        line = by_line.get(slot.line_id)
        if not slot.enabled or line is None or not line.enabled:
            continue
        if line.kind == "mister" and not (line.vpd_member if slot.degraded_only else line.schedule_member):
            continue
        # Use at least the engine's default re-fire floor, including short configured gaps.
        span = slot.prewet_s + slot.on_s * slot.count + max(slot.gap_s, 45) * (slot.count - 1) + slot.flush_s
        for offset in range(-1, 367):
            day = today + timedelta(days=offset)
            if WEEKDAYS[day.weekday()] not in slot.days:
                continue
            start = occurrence_start(slot.start, day)
            if line.paused_until is not None and start < line.paused_until:
                continue
            occurrences.append((start.timestamp(), start.timestamp() + span, slot, day))
    occurrences.sort(key=lambda row: (row[0], row[2].slot_id or 0))
    hits: dict[tuple[str, int | None, str, int | None, bool], set[date]] = defaultdict(set)
    active: list[tuple[float, float, ScheduleSpec, date]] = []
    for start, end, slot, day in occurrences:
        active = [other for other in active if other[1] > start]
        for _, _, other, other_day in active:
            if not (today <= day < last or today <= other_day < last):
                continue
            key = (other.line_id, other.slot_id, slot.line_id, slot.slot_id, other.degraded_only or slot.degraded_only)
            hits[key].add(day)
        active.append((start, end, slot, day))
    messages = []
    for (left, left_id, right, right_id, conditional), days in sorted(hits.items(), key=lambda item: str(item[0])):
        ordered = sorted(days)
        # Compact contiguous dates without obscuring non-contiguous weekdays.
        ranges: list[str] = []
        first = previous = ordered[0]
        for day in ordered[1:] + [ordered[-1] + timedelta(days=2)]:
            if day != previous + timedelta(days=1):
                ranges.append(str(first) if first == previous else f"{first}–{previous}")
                first = day
            previous = day
        messages.append(
            f"Shared water conflict: {left} slot {left_id or 'new'} and {right} slot {right_id or 'new'}; "
            f"{len(days)} dates: {', '.join(ranges)}. Full pulse gaps, prewet and flush reserve the engine."
            + (" Conditional sensor-fault backup included." if conditional else "")
        )
    return messages
