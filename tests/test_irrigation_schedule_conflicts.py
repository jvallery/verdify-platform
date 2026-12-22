"""The November starvation, midnight and all-year solar reservation checks."""

from datetime import date

from verdify_schemas.irrigation import LineSpec, ScheduleSpec, validate_schedule
from verdify_services.irrigation.conflicts import schedule_warnings


def line(id, kind="drip"):
    return LineSpec(line_id=id, kind=kind, enabled=True, schedule_member=kind == "mister", vpd_member=False)


def slot(id, line_id, kind, offset, **kwargs):
    return ScheduleSpec.model_validate(
        {
            "slot_id": id,
            "line_id": line_id,
            "enabled": True,
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            "start": {"kind": kind, **({"clock": offset} if kind == "clock" else {"offset_min": offset})},
            "on_s": 600,
            "manual": True,
            **kwargs,
        }
    )


def test_full_mist_gaps_starve_a_different_line_in_winter():
    slots = [slot(4, "L01", "sunrise", 240), slot(6, "L04", "solar_noon", -60, on_s=20, count=60, gap_s=480)]
    warnings = schedule_warnings(slots, [line("L01"), line("L04", "mister")], today=date(2026, 6, 1))
    assert any("L01" in w and "L04" in w and "2026-11" in w for w in warnings)
    repaired = [slots[0].with_changes({"start": {"kind": "solar_noon", "offset_min": -100}}), slots[1]]
    assert schedule_warnings(repaired, [line("L01"), line("L04", "mister")], today=date(2026, 6, 1)) == []


def test_flush_and_midnight_belong_to_the_same_shared_reservation():
    slots = [slot(4, "L01", "clock", "00:05"), slot(5, "L02", "clock", "23:55", prewet_s=120, flush_s=240)]
    assert schedule_warnings(slots, [line("L01"), line("L02", "fert_drip")], today=date(2027, 1, 1))
    slots[1] = slots[1].with_changes({"enabled": False})
    assert schedule_warnings(slots, [line("L01"), line("L02", "fert_drip")], today=date(2027, 1, 1)) == []


def test_reducing_an_existing_same_line_conflict_is_not_refused():
    a, b = slot(4, "L01", "clock", "10:00"), slot(5, "L01", "clock", "10:10")
    assert validate_schedule(b, [a, b], [line("L01")], today=date(2027, 1, 1)).code == "too_close"
    improved = b.with_changes({"start": {"kind": "clock", "clock": "10:20"}})
    assert validate_schedule(improved, [a, b], [line("L01")], today=date(2027, 1, 1)) is None
    fewer_days = b.with_changes({"days": ["mon"]})
    assert validate_schedule(fewer_days, [a, b], [line("L01")], today=date(2027, 1, 1)) is None


def test_disabled_line_and_nonmember_do_not_hold_water():
    slots = [slot(4, "L01", "clock", "12:00"), slot(6, "L04", "clock", "12:00", on_s=20, count=60, gap_s=480)]
    assert (
        schedule_warnings(
            slots, [line("L01"), line("L04", "mister").model_copy(update={"enabled": False})], today=date(2027, 1, 1)
        )
        == []
    )
