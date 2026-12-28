"""Run the lines of the firmware YAML that take in a value or publish one, with stand-ins for the controller.

The functions they call have their own native tests (firmware/test/). Here the YAML itself runs, so a line that calls
none of them, or hands over the wrong value, shows.
"""

import json
import math
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from verdify_schemas.tunable_registry import FIRMWARE_V2_STAGED_REG, REGISTRY

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware"


class _Loader(yaml.SafeLoader):
    """ESPHome's own tags (!secret, !lambda) read as their text."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: node.value)


def _yaml(name):
    return yaml.load((FIRMWARE / name).read_text(), Loader=_Loader)  # noqa: S506 - a SafeLoader


def _section(text, first, end):
    start = text.index(first)
    return text[start : text.index(end, start)]


def _build(tmp_path, body):
    source, binary = tmp_path / "inputs.cpp", tmp_path / "inputs"
    source.write_text(
        """
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
#include "climate_law_glue.h"
#include "irrigation_program.h"
#include "probe_validity.h"
#define id(x) x
#define ESP_LOGI(...)
#define ESP_LOGW(...)
struct Sensor { float state = NAN; };
"""
        + body
    )
    command = ["c++", "-std=c++17", "-I", str(FIRMWARE / "lib"), str(source), "-o", str(binary)]
    subprocess.run(command, check=True, timeout=120)

    def run(*args):
        command = [str(binary), *map(str, args)]
        return subprocess.run(command, check=True, capture_output=True, text=True, timeout=10).stdout.split()

    return run


# ── set_band_anchor ──────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def anchor(tmp_path_factory):
    """Store one value under one key, and return what the controller then holds (it held 7 before)."""
    services = _yaml("greenhouse.yaml")["api"]["services"]
    action = next(s for s in services if s["service"] == "set_band_anchor")["then"][0]["lambda"]
    keys = re.findall(r'anchor_key == "(\w+)"', action)
    assert sorted(keys) == sorted(FIRMWARE_V2_STAGED_REG)
    body = "".join(f"static {'int' if key == 'manual_override_timeout_min' else 'float'} {key} = 7;\n" for key in keys)
    body += "static void store(std::string anchor_key, float value) {\n" + action + "}\n"
    body += "int main(int, char** argv) {\n  store(argv[1], strtof(argv[2], nullptr));\n"
    body += "".join(f'  if (std::string(argv[1]) == "{key}") printf("%.6g", double({key}));\n' for key in keys) + "}\n"
    run = _build(tmp_path_factory.mktemp("anchor"), body)
    return lambda key, value: float(run(key, value)[0])


@pytest.mark.parametrize("name", FIRMWARE_V2_STAGED_REG)
def test_an_anchor_is_stored_only_inside_the_range_of_its_registry_row(anchor, name):
    spec = REGISTRY[name]
    for good in (spec.min, spec.max, spec.default):
        assert anchor(name, good) == pytest.approx(good, rel=1e-5), good
    for bad in ("nan", "inf", "-inf"):
        assert anchor(name, bad) == 7, bad
    below, above = anchor(name, spec.min - 0.01), anchor(name, spec.max + 0.01)
    # The timeout is brought into its range, as at every other place that sets it.
    assert (below, above) == ((1, 120) if name == "manual_override_timeout_min" else (7, 7))


# ── Control Tin and Control VPD ──────────────────────────────────────────────


@pytest.fixture(scope="module")
def control(tmp_path_factory):
    controls = (FIRMWARE / "greenhouse/controls.yaml").read_text()
    sensors = {s.get("id"): s for s in _yaml("greenhouse/sensors.yaml")["sensor"]}
    run = _build(
        tmp_path_factory.mktemp("control"),
        """
static Sensor average_temperature, average_humidity, average_vpd_kpa, dewpoint_avg, case_temperature, case_humidity;
static uint32_t last_case_ms = 0;
"""
        + "".join(
            f"static float {name}() {{ {sensors[name]['lambda']} }}\n" for name in ("control_tin", "control_vpd_kpa")
        )
        + "int main(int, char** argv) {\n"
        + '  printf("%f %f ", control_tin(), control_vpd_kpa());\n  const uint32_t now_ms = 1000000;\n'
        + "  average_temperature.state = strtof(argv[1], nullptr); average_humidity.state = strtof(argv[2], nullptr);\n"
        + "  case_temperature.state = strtof(argv[3], nullptr); case_humidity.state = strtof(argv[4], nullptr);\n"
        + "  last_case_ms = now_ms - strtoul(argv[5], nullptr, 10) * 1000u;\n"
        + _section(controls, "const bool case_fresh = ", "// G3, F5: after a boot")
        + _section(controls, "const float VPD = ", "// F8 (D-IRP-13)")
        + '  printf("%f %f %f %f", control_tin(), control_vpd_kpa(), Tin, VPD);\n}\n',
    )

    def read(*args):
        first_tin, first_vpd, *rest = map(float, run(*args))
        assert math.isnan(first_tin) and math.isnan(first_vpd)  # nothing before the first pass
        return rest

    return read


@pytest.mark.parametrize(
    ("wall_t", "wall_rh", "case_t", "case_rh", "case_age_s", "known"),
    (
        (70, 50, 90, 30, 10, "both"),
        (70, "nan", 90, 30, 10, "temperature"),  # the old text showed the case probe here
        ("nan", "nan", 90, 30, 10, "both"),  # the case probe less its offset, not its raw value
        ("nan", 50, 90, "nan", 10, "temperature"),
        ("nan", "nan", 90, 30, 900, "none"),  # an old case reading is none
    ),
)
def test_control_tin_and_vpd_are_what_the_law_reads(control, wall_t, wall_rh, case_t, case_rh, case_age_s, known):
    tin, vpd, law_tin, law_vpd = control(wall_t, wall_rh, case_t, case_rh, case_age_s)
    assert (tin, vpd) == pytest.approx((law_tin, law_vpd), nan_ok=True)
    assert (not math.isnan(tin), not math.isnan(vpd)) == (known != "none", known == "both")
    if wall_t == "nan" and known != "none":
        assert tin < case_t


# ── The weather station's messages ───────────────────────────────────────────

FAKE_JSON = r"""
struct Json {
  std::vector<std::string> items;  // of an array
  std::string text;                // of a value: a number, "null" or a word
  template <class T> bool is() const { char* e; std::strtof(text.c_str(), &e); return !text.empty() && !*e; }
  template <class T> T as() const {
    if constexpr (std::is_same<T, const char*>::value) return text == "null" ? nullptr : text.c_str();
    else return is<float>() ? std::strtof(text.c_str(), nullptr) : T(0);
  }
};
struct JsonArray {
  std::vector<Json> v;
  size_t size() const { return v.size(); }
  const Json& operator[](int i) const { return v[i]; }
};
struct Field : Json {
  JsonArray list;
  bool isNull() const { return list.v.empty(); }
  size_t size() const { return 1; }
  JsonArray operator[](int) const { return list; }
};
struct JsonObject {
  Field serial, obs;
  const Field& operator[](const char* k) const { return std::string(k) == "obs" ? obs : serial; }
};
static uint32_t now_ms = 1000;
static uint32_t millis() { return now_ms; }
"""


@pytest.fixture(scope="module")
def station(tmp_path_factory):
    """Hand over messages (seconds after the last, serial, 18 fields); return what is stored after each."""
    config = _yaml("greenhouse/external_sensors.yaml")
    action = config["udp"]["on_receive"]["then"][0]["lambda"]
    parse = _section(action, "[](JsonObject root)", "});") + "}"
    stored = [g for g in config["globals"] if g["id"].startswith("tempest_")]
    names = [g["id"] for g in stored]
    run = _build(
        tmp_path_factory.mktemp("station"),
        FAKE_JSON
        + "".join(f"static {g['type']} {g['id']} = {g['initial_value']};\n" for g in stored)
        + "int main(int argc, char** argv) {\n  auto parse = "
        + parse
        + r""";
  for (int a = 1; a + 19 < argc; a += 20) {
    now_ms += strtoul(argv[a], nullptr, 10) * 1000u;
    JsonObject root;
    root.serial.text = argv[a + 1];
    for (int i = 0; i < 18; ++i) { Json j; j.text = argv[a + 2 + i]; root.obs.list.v.push_back(j); }
    parse(root);
"""
        + "".join(f'    printf("%f ", double({name}));\n' for name in names)
        + "  }\n}\n",
    )

    def after(*messages):
        out = list(map(float, run(*(word for message in messages for word in message))))
        return [dict(zip(names, out[i : i + len(names)], strict=True)) for i in range(0, len(out), len(names))]

    return after


def message(seconds=60, serial="roof", **changes):
    # [ts, lull, avg, gust, dir, interval, pressure, temp_c, rh, lux, uv, solar, rain, type, km, count, battery, min]
    fields = dict(zip(range(18), (1, 0.5, 2, 4, 180, 3, 900, 10, 50, 40000, 3, 500, 0, 0, 0, 0, 2.6, 1), strict=True))
    at = {"lull": 1, "wind": 2, "gust": 3, "direction": 4, "temp": 7, "rh": 8, "lux": 9, "uv": 10, "solar": 11}
    fields |= {at[name]: value for name, value in changes.items()}
    return (seconds, serial, *fields.values())


def test_a_good_weather_message_is_stored(station):
    (held,) = station(message())
    assert held["tempest_temp_f"] == 50 and held["tempest_rh_pct"] == 50 and held["tempest_lux"] == 40000
    assert held["tempest_solar_w_m2"] == 500 and held["tempest_uv_index"] == 3
    assert held["tempest_wind_lull_mph"] == pytest.approx(0.5 * 2.237, rel=1e-4)
    assert held["tempest_wind_speed_mph"] == pytest.approx(2 * 2.237, rel=1e-4)
    assert held["tempest_wind_gust_mph"] == pytest.approx(4 * 2.237, rel=1e-4)
    assert held["tempest_wind_dir_deg"] == 180


@pytest.mark.parametrize(("name", "bad"), (("temp", 70), ("temp", "null"), ("rh", 130), ("rh", -5), ("rh", "null")))
def test_a_bad_temperature_or_humidity_refuses_the_whole_message(station, name, bad):
    first, second = station(message(), message(lux=100, **{name: bad}))
    assert second == first


@pytest.mark.parametrize(
    ("name", "stored", "bad"),
    (
        ("lux", "tempest_lux", 900000),
        ("uv", "tempest_uv_index", -1),
        ("solar", "tempest_solar_w_m2", 9000),
        ("lull", "tempest_wind_lull_mph", -1),
        ("wind", "tempest_wind_speed_mph", 400),
        ("gust", "tempest_wind_gust_mph", "null"),
        ("direction", "tempest_wind_dir_deg", 400),
    ),
)
def test_bad_light_or_wind_is_no_reading_and_the_rest_counts(station, name, stored, bad):
    first, second = station(message(), message(temp=20, **{name: bad}))
    assert not math.isnan(first[stored]) and math.isnan(second[stored])
    assert second["tempest_temp_f"] == 68


def test_only_one_station_counts_until_it_has_been_silent(station):
    held = station(
        message(),
        message(1, "other", temp=30),
        message(60, "null", temp=30),
        message(400, "other", temp=30),
        message(200, "other", temp=30),
        message(60, "roof", temp=5),
    )
    assert [h["tempest_temp_f"] for h in held] == [50, 50, 50, 50, 86, 86]


# ── The daily water count ────────────────────────────────────────────────────


def test_the_daily_water_count_goes_on_with_a_dead_meter(tmp_path):
    controls = (FIRMWARE / "greenhouse/controls.yaml").read_text()
    meter = next(s for s in _yaml("greenhouse/sensors.yaml")["sensor"] if s.get("id") == "water_flow_rate")
    assert meter["update_interval"] == "1s"  # the acquisition cadence used by this native harness
    acquisition = meter["total"]["on_raw_value"]["then"][0]["lambda"]
    relays = (
        "center_mister",
        "south_wall_mister",
        "south_wall_mister_fertilized",
        "west_wall_mister",
        "west_wall_mister_fertilized",
    )
    drips = ("wall_drips", "wall_drips_fertilized", "center_drips", "center_drips_fertilized")
    run = _build(
        tmp_path,
        """
namespace verdify_irr {
struct MeterEngineStub {
  bool ready = true;
  IrrRtcBlock rtc{};
  struct { IrrRtcBlock* rtc; } eng{&rtc};
  MeterEngineStub() { rtc.local_day = 1; }
};
static MeterEngineStub& irr_esp() { static MeterEngineStub g; return g; }
}
struct Relay { bool state = false; };
static Relay fog, *fog_rly = &fog;
"""
        + "".join(f"static Relay {name};\n" for name in (*relays, *drips))
        + "static double gallons = 0;\n"
        + "static void irr_add_water(float gpm, uint32_t dt) { gallons += gpm * dt / 60000.0; }\n"
        + "static void sample(float x) {\n"
        + acquisition
        + "}\n"
        + "static void pass(uint32_t dt_ms) {\n"
        + _section(controls, "const bool mister_flow_active = ", "// ── Irrigation engine inputs").rsplit("}", 1)[0]
        + "}\nint main(int, char** argv) {\n  const float flow = strtof(argv[2], nullptr);\n"
        + '  const std::string open = argv[1];\n  fog.state = open == "fog";\n'
        + "".join(f'  {name}.state = open == "{name}";\n' for name in (*relays, *drips))
        + """
  sample(0);
  if (open == "pulse_then_drip") {
    for (int i = 0; i < 120; ++i) {
      center_mister.state = i < 30;
      wall_drips.state = i >= 45 && i < 60;
      sample(i >= 90 ? 3 : i >= 50 ? 2 : i >= 30 ? 1 : 0);
      pass(1000);
    }
  } else {
    for (int i = 1; i <= 6000; ++i) {
      sample(std::floor(double(i) * flow / 60.0));
      pass(1000);
    }
  }
  printf("%f", gallons);
}
""",
    )
    for name in relays:
        assert float(run(name, 0)[0]) == pytest.approx(160, abs=0.1), name
        assert float(run(name, "nan")[0]) == pytest.approx(160, abs=0.1), name
        assert float(run(name, 0.5)[0]) == pytest.approx(50, abs=0.1), name  # a meter that reads is believed
    assert float(run("fog", 0)[0]) == pytest.approx(87, abs=0.1)
    assert json.loads(run("none", 0)[0]) == 0
    assert float(run("pulse_then_drip", 0)[0]) == pytest.approx(1)  # later drip and sink samples excluded
    for name in (*drips, "none"):
        assert float(run(name, 0.5)[0]) == 0, name
