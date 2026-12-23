"""Exercise the actual ESPHome probe lambdas with finite/stale inputs.

Only clock, sensor values and timestamp storage are adapters. Count, health and
aggregate logic is extracted verbatim from sensors.yaml, not reproduced in the
test. These cases prove field admission and diagnostic behavior, not physical
calibration, stuck/jump plausibility, safety quorum or a complete scientific
sensor panel.
"""

import hashlib
import itertools
import json
import math
import statistics
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PROBES = ("Case", "North", "West", "South", "East")
NOW = 1_000_000
WALL_VALUES = {
    "North": (70.0, 40.0, 0.5),
    "West": (80.0, 60.0, 1.0),
    "South": (90.0, 80.0, 1.5),
    "East": (100.0, 100.0, 2.0),
}
AVERAGES = (85.0, 70.0, 1.25)


@pytest.fixture(scope="module")
def native_diagnostics(tmp_path_factory, record_testsuite_property):
    source_path = ROOT / "firmware/greenhouse/sensors.yaml"
    raw = source_path.read_bytes()
    sensors = yaml.safe_load(raw)
    count = next(item["lambda"] for item in sensors["sensor"] if item.get("id") == "active_probe_count")
    health = next(item["lambda"] for item in sensors["text_sensor"] if item.get("id") == "probe_health")
    aggregates = {
        name: next(item["lambda"] for item in sensors["sensor"] if item.get("id") == name)
        for name in ("average_temperature", "average_humidity", "average_vpd_kpa")
    }
    dewpoint = next(item["lambda"] for item in sensors["sensor"] if item.get("id") == "dewpoint_avg")
    helper = ROOT / "firmware/lib/probe_validity.h"
    manifest = {
        "source": str(source_path.relative_to(ROOT)),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "count_lambda_sha256": hashlib.sha256(count.encode()).hexdigest(),
        "health_lambda_sha256": hashlib.sha256(health.encode()).hexdigest(),
        "aggregate_lambda_sha256": {
            name: hashlib.sha256(body.encode()).hexdigest() for name, body in aggregates.items()
        },
        "dewpoint_lambda_sha256": hashlib.sha256(dewpoint.encode()).hexdigest(),
        "helper_sha256": hashlib.sha256(helper.read_bytes()).hexdigest() if helper.exists() else None,
        "scope": "Actual diagnostic and aggregate lambdas; clock and sensor storage adapters only",
    }
    record_testsuite_property("diagnostic_source_sha256", manifest["source_sha256"])
    work = tmp_path_factory.mktemp("probe-diagnostics")
    (work / "source-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    source = work / "diagnostics.cpp"
    source.write_text(
        r"""
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <string>
#if __has_include("probe_validity.h")
#include "probe_validity.h"
#endif
#include "running_alone.h"  // wall_median()
using std::isnan;
#define id(x) x
struct Sensor { float state = 0.0f; };
uint32_t clock_ms;
uint32_t millis() { return clock_ms; }
uint32_t last_case_ms, last_north_ms, last_west_ms, last_south_ms, last_east_ms;
uint8_t wall_avgs_full = 0;
Sensor avg_t_state, avg_rh_state;  // the averages' published states, read by the dew point lambda
Sensor case_temperature, case_humidity;
Sensor north_wall_temperature, north_wall_humidity, vpd_north;
Sensor west_wall_temperature, west_wall_humidity, vpd_west;
Sensor south_wall_temperature, south_wall_humidity, vpd_south;
Sensor east_wall_temperature, east_wall_humidity, vpd_east;
float active_count() {
"""
        + count
        + "\n}\nstd::string probe_status() {\n"
        + health
        + "\n}\n"
        + "\n".join(f"float {name}() {{\n{body}\n}}\n" for name, body in aggregates.items())
        + "float dewpoint_avg() {\n"
        + dewpoint.replace("id(average_temperature)", "avg_t_state").replace("id(average_humidity)", "avg_rh_state")
        + "\n}\n"
        + r"""
int main(int argc, char** argv) {
  if (argc != 22 && argc != 23 && argc != 24) return 64;
  clock_ms = uint32_t(std::strtoul(argv[1], nullptr, 10));
  struct Fields { uint32_t* last; Sensor* temp; Sensor* rh; Sensor* vpd; } fields[] = {
    {&last_case_ms, &case_temperature, &case_humidity, nullptr},
    {&last_north_ms, &north_wall_temperature, &north_wall_humidity, &vpd_north},
    {&last_west_ms, &west_wall_temperature, &west_wall_humidity, &vpd_west},
    {&last_south_ms, &south_wall_temperature, &south_wall_humidity, &vpd_south},
    {&last_east_ms, &east_wall_temperature, &east_wall_humidity, &vpd_east}
  };
  for (int i = 0; i < 5; ++i) {
    const int pos = 2 + i * 4;
    *fields[i].last = uint32_t(std::strtoul(argv[pos], nullptr, 10));
    fields[i].temp->state = std::strtof(argv[pos + 1], nullptr);
    fields[i].rh->state = std::strtof(argv[pos + 2], nullptr);
    if (fields[i].vpd) fields[i].vpd->state = std::strtof(argv[pos + 3], nullptr);
  }
  if (argc == 24 && std::string(argv[22]) == "seq") {
    // A sequence of template updates: a = the three averages, d = the dew point, x<i> = wall probe i
    // (1..4) stops reporting, r<i> = it reports again. Prints the mask after each step.
    const uint32_t stamps[5] = {*fields[0].last, *fields[1].last, *fields[2].last, *fields[3].last, *fields[4].last};
    const std::string ops = argv[23];
    for (size_t k = 0; k < ops.size(); ++k) {
      const char op = ops[k];
      if (op == 'a') {
        avg_t_state.state = average_temperature();
        avg_rh_state.state = average_humidity();
        (void)average_vpd_kpa();
      } else if (op == 'd') {
        (void)dewpoint_avg();
      } else if (op == 'x' || op == 'r') {
        const int i = ops[++k] - '0';
        *fields[i].last = op == 'x' ? 0u : stamps[i];
        continue;
      } else {
        return 64;
      }
      std::cout << int(wall_avgs_full) << (k + 1 < ops.size() ? "," : "\n");
    }
    return 0;
  }
  if (argc == 23) {
    if (std::string(argv[22]) != "averages") return 64;
    std::cout << std::setprecision(9) << average_temperature() << "|"
              << average_humidity() << "|" << average_vpd_kpa() << "|" << int(wall_avgs_full) << "\n";
  } else {
    std::cout << int(active_count()) << "|" << probe_status() << "\n";
  }
}
"""
    )
    binary = work / "diagnostics"
    subprocess.run(
        ["c++", "-std=c++17", "-I", str(ROOT / "firmware/lib"), str(source), "-o", str(binary)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return binary, manifest


def observe(native_diagnostics, *, now=NOW, overrides=None):
    binary, manifest = native_diagnostics
    values = {probe: [now - 1000, 75.0, 60.0, 1.0] for probe in PROBES}
    for probe, fields in (overrides or {}).items():
        for index, value in fields.items():
            values[probe][index] = value
    result = subprocess.run(
        [str(binary), str(now), *(str(v) for probe in PROBES for v in values[probe])],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{result.stderr}\n{json.dumps(manifest, sort_keys=True)}"
    count, health = result.stdout.strip().split("|", 1)
    return int(count), health


@pytest.mark.parametrize("probe", PROBES[1:])
@pytest.mark.parametrize("field", (1, 2, 3), ids=("temperature", "humidity", "vpd"))
@pytest.mark.parametrize("invalid", ("nan", "inf", "-inf"))
def test_fresh_nonfinite_wall_field_cannot_report_four_and_ok(native_diagnostics, probe, field, invalid):
    assert observe(native_diagnostics, overrides={probe: {field: invalid}}) == (3, f"{probe} INVALID")


@pytest.mark.parametrize("field", (1, 2), ids=("temperature", "humidity"))
@pytest.mark.parametrize("invalid", ("nan", "inf", "-inf"))
def test_case_health_requires_its_two_fields_but_does_not_change_wall_count(native_diagnostics, field, invalid):
    assert observe(native_diagnostics, overrides={"Case": {field: invalid}}) == (4, "Case INVALID")


@pytest.mark.parametrize("probe", PROBES)
@pytest.mark.parametrize("age", (119_999, 120_000, 299_999, 300_000))
def test_exact_health_and_aggregate_freshness_boundaries(native_diagnostics, probe, age):
    count = 3 if age >= 300_000 and probe != "Case" else 4
    health = f"{probe} STALE" if age >= 120_000 else "OK"
    assert observe(native_diagnostics, overrides={probe: {0: NOW - age}}) == (count, health)


@pytest.mark.parametrize("probe", PROBES)
def test_missing_timestamp_precedes_nonfinite_reason(native_diagnostics, probe):
    count = 4 if probe == "Case" else 3
    assert observe(native_diagnostics, overrides={probe: {0: 0, 1: "nan"}}) == (count, f"{probe} STALE")


def test_multiple_invalid_probes_have_truthful_count_and_complete_health(native_diagnostics):
    bad = {probe: {1: "nan"} for probe in PROBES}
    assert observe(native_diagnostics, overrides=bad) == (0, ", ".join(f"{p} INVALID" for p in PROBES))


def test_steady_and_saturated_air_remain_valid_and_recover(native_diagnostics):
    assert observe(native_diagnostics) == (4, "OK")
    assert observe(native_diagnostics) == (4, "OK")
    assert observe(native_diagnostics, overrides={"South": {3: "nan"}}) == (3, "South INVALID")
    assert observe(native_diagnostics, overrides={"South": {1: 32.0, 2: 100.0, 3: 0.0}}) == (4, "OK")


def test_recent_samples_remain_fresh_across_uint32_rollover(native_diagnostics):
    before_wrap = (1 << 32) - 15
    assert observe(native_diagnostics, now=15, overrides={p: {0: before_wrap} for p in PROBES}) == (4, "OK")


def house_without(gone):
    return tuple(statistics.median(v[field] for name, v in WALL_VALUES.items() if name != gone) for field in range(3))


def observe_averages(native_diagnostics, *, now=NOW, overrides=None):
    return observe_averages_and_mask(native_diagnostics, now=now, overrides=overrides)[:3]


def observe_averages_and_mask(native_diagnostics, *, now=NOW, overrides=None):
    binary, manifest = native_diagnostics
    values = {"Case": [(now - 1000) % (1 << 32), 75.0, 60.0, 1.0]}
    values.update({probe: [(now - 1000) % (1 << 32), *fields] for probe, fields in WALL_VALUES.items()})
    for probe, fields in (overrides or {}).items():
        for index, value in fields.items():
            values[probe][index] = value
    result = subprocess.run(
        [str(binary), str(now), *(str(v) for probe in PROBES for v in values[probe]), "averages"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{result.stderr}\n{json.dumps(manifest, sort_keys=True)}"
    *averages, mask = result.stdout.strip().split("|")
    return (*(float(value) for value in averages), int(mask))


@pytest.mark.parametrize("probe", PROBES[1:])
@pytest.mark.parametrize("field", (1, 2, 3), ids=("temperature", "humidity", "vpd"))
@pytest.mark.parametrize("invalid", ("nan", "inf", "-inf"))
def test_nonfinite_contributor_does_not_contaminate_healthy_field_peers(native_diagnostics, probe, field, invalid):
    expected = list(AVERAGES)
    expected[field - 1] = statistics.median(v[field - 1] for name, v in WALL_VALUES.items() if name != probe)
    assert observe_averages(native_diagnostics, overrides={probe: {field: invalid}}) == pytest.approx(expected)


@pytest.mark.parametrize("field", (1, 2, 3), ids=("temperature", "humidity", "vpd"))
@pytest.mark.parametrize("invalid", ("nan", "inf", "-inf"))
def test_no_finite_contributor_returns_nan_only_for_that_field(native_diagnostics, field, invalid):
    actual = observe_averages(native_diagnostics, overrides={probe: {field: invalid} for probe in WALL_VALUES})
    assert math.isnan(actual[field - 1])
    for index in range(3):
        if index != field - 1:
            assert actual[index] == pytest.approx(AVERAGES[index])


@pytest.mark.parametrize("valid", [walls for n in (4, 3, 2, 1) for walls in itertools.combinations(WALL_VALUES, n)])
def test_house_reading_is_the_median_of_whichever_probes_are_valid(native_diagnostics, valid):
    # #2184: the south probe stands in heated air, 12 °F above the west one.
    walls = {
        "North": (67.2, 62.0, 0.86),
        "West": (68.4, 60.0, 0.94),
        "South": (80.4, 41.0, 2.08),
        "East": (69.0, 59.0, 0.99),
    }
    overrides = {probe: dict(enumerate(values, 1)) for probe, values in walls.items()}
    for silent in walls.keys() - set(valid):
        overrides[silent][0] = 0
    actual = observe_averages(native_diagnostics, overrides=overrides)
    assert actual == pytest.approx([statistics.median(walls[probe][field] for probe in valid) for field in range(3)])
    if len(valid) == 4:
        assert actual == pytest.approx((68.7, 59.5, 0.965))


def test_partial_probes_keep_their_other_valid_fields_in_each_aggregate(native_diagnostics):
    actual = observe_averages(
        native_diagnostics,
        overrides={"North": {1: "nan"}, "West": {2: "inf"}, "East": {3: "-inf"}},
    )
    assert actual == pytest.approx((90.0, 80.0, 1.0))


@pytest.mark.parametrize("probe", PROBES[1:])
@pytest.mark.parametrize("age", (119_999, 120_000, 299_999, 300_000))
def test_aggregate_preserves_300_second_boundary_independent_of_health_warning(native_diagnostics, probe, age):
    expected = AVERAGES
    if age >= 300_000:
        expected = house_without(probe)
    assert observe_averages(native_diagnostics, overrides={probe: {0: NOW - age}}) == pytest.approx(expected)


@pytest.mark.parametrize("probe", PROBES[1:])
def test_missing_timestamp_excludes_all_fields_from_that_probe(native_diagnostics, probe):
    assert observe_averages(native_diagnostics, overrides={probe: {0: 0}}) == pytest.approx(house_without(probe))


@pytest.mark.parametrize("age", (299_999, 300_000))
def test_aggregate_freshness_boundary_survives_uint32_rollover(native_diagnostics, age):
    now = 15
    before_wrap = (now - age) % (1 << 32)
    actual = observe_averages(native_diagnostics, now=now, overrides={p: {0: before_wrap} for p in WALL_VALUES})
    if age < 300_000:
        assert actual == pytest.approx(AVERAGES)
    else:
        assert all(math.isnan(value) for value in actual)


def test_finite_recovery_rejoins_each_independent_aggregate(native_diagnostics):
    invalid = {"South": {1: "inf", 2: "-inf", 3: "nan"}}
    assert observe_averages(native_diagnostics, overrides=invalid) == pytest.approx(house_without("South"))
    assert observe_averages(native_diagnostics) == pytest.approx(AVERAGES)


def test_fresh_steady_and_saturated_zero_vpd_inputs_remain_eligible(native_diagnostics):
    values = {probe: {1: 75.0, 2: 100.0, 3: 0.0} for probe in WALL_VALUES}
    assert observe_averages(native_diagnostics, overrides=values) == pytest.approx((75.0, 100.0, 0.0))
    values = {probe: {0: NOW - 120_000, **fields} for probe, fields in values.items()}
    assert observe_averages(native_diagnostics, overrides=values) == pytest.approx((75.0, 100.0, 0.0))


def test_wall_avgs_full_marks_each_aggregate_computed_over_all_four_walls(native_diagnostics):
    # F5 boot grace: bits 1/2/4 = temperature/humidity/VPD average over all four wall probes.
    assert observe_averages_and_mask(native_diagnostics)[3] == 7
    assert observe_averages_and_mask(native_diagnostics, overrides={"East": {0: 0}})[3] == 0
    assert observe_averages_and_mask(native_diagnostics, overrides={"North": {3: "nan"}})[3] == 3
    assert observe_averages_and_mask(native_diagnostics, overrides={"West": {1: "nan"}})[3] == 6


def observe_mask_sequence(native_diagnostics, ops):
    binary, manifest = native_diagnostics
    values = {"Case": [NOW - 1000, 75.0, 60.0, 1.0]}
    values.update({probe: [NOW - 1000, *fields] for probe, fields in WALL_VALUES.items()})
    result = subprocess.run(
        [str(binary), str(NOW), *(str(v) for probe in PROBES for v in values[probe]), "seq", ops],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{result.stderr}\n{json.dumps(manifest, sort_keys=True)}"
    return [int(v) for v in result.stdout.strip().split(",")]


def test_dewpoint_bit_needs_a_whole_temperature_and_humidity_pair(native_diagnostics):
    # SF-1: the dew point is whole (bit 8) only when computed from whole averages. Computed before the
    # averages are whole it stays clear until it is recomputed, even once they are whole.
    assert observe_mask_sequence(native_diagnostics, "ad") == [7, 15]
    assert observe_mask_sequence(native_diagnostics, "x4adr4a") == [0, 0, 7]
    assert observe_mask_sequence(native_diagnostics, "x4adr4ad") == [0, 0, 7, 15]


def test_wall_avgs_full_clears_when_a_probe_drops_out_after_being_whole(native_diagnostics):
    # The clear branch from a set state: every bit falls on the next update after a wall probe drops out.
    assert observe_mask_sequence(native_diagnostics, "adx2a") == [7, 15, 8]
    assert observe_mask_sequence(native_diagnostics, "adx2ad") == [7, 15, 8, 0]


@pytest.fixture(scope="module")
def native_registers(tmp_path_factory):
    """#2182: one register word on every air probe, through each probe's own value_type and the shared conversion,
    then the house temperature of four such walls and the law's heater requests."""
    sensors = yaml.safe_load((ROOT / "firmware/greenhouse/sensors.yaml").read_text())
    by_id = {item["id"]: item for item in sensors["sensor"] if "id" in item}
    # What ESPHome's modbus_controller hands to the filter for a one-register value_type.
    wire_type = {"S_WORD": "int16_t", "U_WORD": "uint16_t"}
    probes = [
        f"{p}_temperature" for p in ("case", "north_wall", "west_wall", "south_wall", "east_wall", "exterior_intake")
    ]
    assert all(by_id[p]["filters"] == [{"lambda": "${modbus_temp_lambda}"}] for p in probes)
    work = tmp_path_factory.mktemp("probe-registers")
    source = work / "registers.cpp"
    source.write_text(
        r"""
#include <iostream>
#include "climate_law_glue.h"
#define id(x) x
struct Sensor { float state = NAN; };
uint32_t millis() { return 1000000; }
uint32_t last_north_ms = 999000, last_west_ms = 999000, last_south_ms = 999000, last_east_ms = 999000;
uint8_t wall_avgs_full = 0;
"""
        + "Sensor "
        + ", ".join(probes)
        + ";\nfloat convert(float x) {\n"
        + sensors["substitutions"]["modbus_temp_lambda"]
        + "\n}\nfloat average_temperature() {\n"
        + by_id["average_temperature"]["lambda"]
        + "\n}\nint main(int, char** argv) {\n  const uint16_t word = uint16_t(std::strtoul(argv[1], nullptr, 10));\n"
        + "".join(f"  {p}.state = convert(float({wire_type[by_id[p]['value_type']]}(word)));\n" for p in probes)
        + "".join(f'  std::cout << {p}.state << " ";\n' for p in probes)
        + r"""
  const float T = average_temperature();
  const IndoorReading indoor = select_indoor_reading(T, 60.0f, NAN, NAN, false, NAN, NAN);
  climate_law::Inputs in{};
  in.T = indoor.temp_f;
  in.vpd = indoor.vpd_kpa;
  in.dp_f = indoor.dew_point_f;
  in.band = {62.0, 74.0, 0.7, 1.1};
  in.temp_valid = indoor.source != IndoorSource::kNone;
  in.humidity_valid = climate_law::law_humidity_valid(in.temp_valid, indoor);
  climate_law::State state;
  const climate_law::Output law = climate_law::step_checked(state, in);
  std::cout << T << " " << law.heat1 << " " << law.heat2 << "\n";
}
"""
    )
    binary = work / "registers"
    subprocess.run(
        ["c++", "-std=c++17", "-I", str(ROOT / "firmware/lib"), str(source), "-o", str(binary)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )

    def read(raw):
        out = subprocess.run([str(binary), str(raw & 0xFFFF)], capture_output=True, text=True, timeout=60, check=True)
        *temps, heat1, heat2 = out.stdout.split()
        return [float(t) for t in temps], (heat1, heat2)

    return read


@pytest.mark.parametrize(("raw", "temp_f"), ((200, 68.0), (0, 32.0), (-1, 31.82), (-10, 30.2), (-399, -39.82)))
def test_every_air_probe_reads_on_below_freezing(native_registers, raw, temp_f):
    temps, _ = native_registers(raw)
    assert temps == pytest.approx([temp_f] * 7, abs=1e-3)  # the six probes and the house


@pytest.mark.parametrize("raw", (0x7FFF, -400, -32768))
def test_the_fault_code_and_minus_forty_are_no_reading(native_registers, raw):
    temps, heaters = native_registers(raw)
    assert all(math.isnan(t) for t in temps)
    assert heaters == ("0", "0")  # no indoor temperature: the law asks for nothing


def test_a_house_below_freezing_is_still_heated(native_registers):
    assert native_registers(-10)[1] == ("1", "1")
