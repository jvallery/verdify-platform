"""The two light meters in the house: the PAR quantum sensor on the probe bus, and the older analog lux meter.

The lamps go by the PAR meter (#1184, #2369), and nothing else does. While it is silent the controller skips its
polls, the sensor reads unavailable after its timeout, the lamps go by the roof station, and the post-OTA sensor
sweep warns instead of failing, so a silent meter never rolls back a flash.

The analog meter's reading loses nothing to the converter's floor.
"""

import math
import re
from pathlib import Path

import pytest

from verdify_schemas.telemetry import ClimateRow
from verdify_services.series import METRICS

ROOT = Path(__file__).resolve().parents[1]
HARDWARE = (ROOT / "firmware/greenhouse/hardware.yaml").read_text()
SENSORS = (ROOT / "firmware/greenhouse/sensors.yaml").read_text()
SWEEP = (ROOT / "scripts/sensor-health-sweep.sh").read_text()


def _controllers() -> list[dict[str, str]]:
    block = HARDWARE[HARDWARE.index("\nmodbus_controller:\n") : HARDWARE.index("\nswitch:\n")]
    entries = re.split(r"\n  - id: ", block)[1:]
    out = []
    for entry in entries:
        lines = entry.splitlines()
        fields = {"id": lines[0].strip()}
        for line in lines[1:]:
            match = re.match(r"    (\w+): (\S+)", line)
            if match:
                fields[match.group(1)] = match.group(2)
        out.append(fields)
    return out


def _sensor(entity_id: str) -> str:
    start = SENSORS.index(f"    id: {entity_id}\n")
    end = SENSORS.find("\n  - platform:", start)
    return SENSORS[start:end]


def test_par_probe_holds_address_10_alone_on_the_probe_bus():
    controllers = _controllers()
    par = [c for c in controllers if c["id"] == "par_probe"]
    assert len(par) == 1
    assert par[0]["address"] == "10"
    assert par[0]["modbus_id"] == "modbus_main"
    assert par[0]["update_interval"] == "10s"
    # A silent meter is retried about every 2 minutes and never crowds the bus.
    assert par[0]["offline_skip_updates"] == "12"
    on_bus = [c["address"] for c in controllers if c.get("modbus_id") == "modbus_main"]
    assert on_bus.count("10") == 1
    assert len(on_bus) == len(set(on_bus))


def test_canopy_ppfd_reads_the_par_probe_and_times_out_when_absent():
    sensor = _sensor("canopy_ppfd")
    assert 'name: "Canopy PPFD"' in sensor
    assert "modbus_controller_id: par_probe" in sensor
    assert "register_type: holding" in sensor
    assert "address: 0x0000" in sensor
    assert "value_type: U_WORD" in sensor
    assert 'unit_of_measurement: "µmol/m²/s"' in sensor
    assert "- timeout: 300s" in sensor


def test_only_the_lamps_go_by_the_par_meter():
    controls = (ROOT / "firmware/greenhouse/controls.yaml").read_text()
    lamps = controls[controls.index("/*** B6 ") : controls.index("// Log a concise summary at debug level.")]
    assert lamps.count("id(canopy_ppfd)") == controls.count("canopy_ppfd") == 1
    for path in [
        ROOT / "firmware/greenhouse/tunables.yaml",
        ROOT / "firmware/greenhouse/globals.yaml",
        *sorted((ROOT / "firmware/lib").glob("*.h")),
    ]:
        assert "canopy_ppfd" not in path.read_text(), path
        assert "par_probe" not in path.read_text(), path


def test_sensor_sweep_names_address_10_and_only_warns():
    case = SWEEP[SWEEP.index('case "$addr" in') :]
    case = case[: case.index("esac")]
    arm = case[case.index("10)") : case.index(";;", case.index("10)"))]
    assert "par_probe" in arm
    assert "warn " in arm
    assert "fail " not in arm
    assert "continue" in arm
    assert "addresses 1-10" in SWEEP


def _published_lux(volts: float) -> float:
    """What "Light (lx)" publishes for a pin voltage: the arithmetic of its lambda, run as Python."""
    body = _sensor("greenhouse_light_lux").split("lambda: |-\n", 1)[1].split("    filters:\n", 1)[0]
    code = re.sub(r"//.*", "", body).replace("id(lux_raw_v).state", "volts")
    code = re.sub(r"(\d\.\d+)f\b", r"\1", code)
    code = re.sub(r"\b(?:const )?float (\w+) =", r"\1 =", code)
    code = re.sub(r"\bif \(([^()]+)\) ", r"if \1: ", code)
    scope: dict = {}
    lines = [line.strip() for line in code.split(";") if line.strip()]
    exec("def lux(volts):\n" + "".join(f"    {line}\n" for line in lines), scope)  # noqa: S102
    return scope["lux"](volts)


def test_the_analog_light_meter_loses_nothing_to_the_converter_floor():
    """ESP-IDF reports raw count 0 as 142 mV at 12 dB. That is the lowest value the input can show, not an offset of the
    meter: the firmware that subtracted it stored every reading 2,820 lx too low."""
    pin, lux = _sensor("lux_raw_v"), _sensor("greenhouse_light_lux")
    assert "attenuation: 12db" in pin  # another attenuation has another floor
    assert "filters:" not in pin and re.findall(r"^      - (\w+):", lux, re.M) == ["clamp"]  # nor taken off by a filter
    assert _published_lux(0.142) == 0  # raw count 0: 2,820 lx or less
    assert _published_lux(0.143) == pytest.approx(2840, abs=1)  # the first value above it
    assert _published_lux(1.775) == pytest.approx(35250, abs=1)  # the highest reading so far, April 28, 2026
    assert _published_lux(3.3) == pytest.approx(65535)  # 5 V at the input
    assert math.isnan(_published_lux(math.nan))  # no voltage yet, no reading


def test_a_reading_that_no_light_can_give_is_not_stored(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "ingestor"))
    import entity_map

    column = entity_map.ESPHOME_FEEDBACK_MAP["canopy_ppfd"]
    assert column in ClimateRow.model_fields and METRICS[f"climate.{column}"].raw.column == column
    for reading, stored in ((0.0, 0.0), ("812", 812.0), (2500.0, 2500.0)):
        assert entity_map.normalize_feedback_value(column, reading) == stored
    for reading in (math.nan, math.inf, 2600.0, -1.0, None, "unavailable"):
        assert entity_map.normalize_feedback_value(column, reading) is None, reading
    with pytest.raises(ValueError):
        ClimateRow.model_validate({"ts": "2026-11-07T12:00:00+00:00", column: -1.0})
