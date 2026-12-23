"""Run the lines that restore, count, publish and save the relay counters, as the firmware has them.

The functions they call have their own tests (firmware/test/test_running_alone.cpp). Here the twelve counters go from
flash through one run of the controller and back. Each has its own number, so a line that names the wrong one shows.
"""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
KEYS = {"heat1": "h1", "heat2": "h2", "fan1": "f1", "fan2": "f2", "fog": "fg", "vent": "vt"}
STARTS = {f"persist_starts_{relay}": 100_000 + 100 * n for n, relay in enumerate(KEYS)}
SECONDS = {f"persist_{relay}_run_s": 200_000 + 100 * n for n, relay in enumerate(KEYS)}
FLASH = {**STARTS, **SECONDS}


def after(rounds):
    """The counters after so many rounds. In a round heat1 runs once, heat2 twice … the vent six times, a second each."""
    return {name: value + rounds * (n % 6 + 1) for n, (name, value) in enumerate(FLASH.items())}


@pytest.fixture(scope="module")
def controller(tmp_path_factory):
    controls = (ROOT / "firmware/greenhouse/controls.yaml").read_text()
    main = (ROOT / "firmware/greenhouse.yaml").read_text()
    settings = yaml.safe_load((ROOT / "firmware/greenhouse/globals.yaml").read_text())["globals"]
    settings = {item["id"]: item for item in settings if item["id"] in FLASH}

    def lines(text, first, end):
        start = text.index(first)
        return text[start : text.index(end, start)]

    work = tmp_path_factory.mktemp("counters")
    source, binary = work / "counters.cpp", work / "counters"
    source.write_text(
        r"""
#include <cstdio>
#include <cstdlib>
#include <string>
#include "climate_law_glue.h"
#define id(x) x
static uint32_t now_ms = 0;
static const uint32_t raw_dt_ms = 1000;
struct Relay { bool state; };
static Relay relays[6], *heat1_rly = relays, *heat2_rly = relays + 1, *fan1_rly = relays + 2, *fan2_rly = relays + 3,
    *fog_rly = relays + 4, *vent_rly = relays + 5;
struct Payload { void publish_state(const char* json) { puts(json); } };
static Payload gh_relay_counters;
static climate_law::RelayInputs law_relay_in{};
"""
        + "".join(f"static {item['type']} {name} = {item['initial_value']};\n" for name, item in settings.items())
        + "static void pass() {\n"
        + lines(controls, "RelayCounterStore& counter_store = ", "// T6 S3: the lead fan")
        + lines(controls, "law_relay_in.fan1_run_s = ", "law_relay_in.fog_hold")
        + lines(controls, "const bool relay_was_on[] = ", "/**************** 11 ")
        + r"""
  const uint32_t second = now_ms / 1000 % 2400;  // a round at the start, and one after forty minutes
  for (uint32_t i = 0; i < 6; ++i) relays[i].state = second % 2 == 1 && second <= 2 * i + 1;
"""
        + lines(controls, "// Phase 2: lifetime relay starts and run seconds", "/**************** 12 ")
        + "}\nstatic void on_shutdown() {\n"
        + lines(main, "const RelayCounterStore& s = relay_counter_store();", "gap_log_dev::shutdown();")
        + "}\nint main(int argc, char** argv) {\n  char** saved = argv + 3;\n"
        + "".join(f"  {name} = strtoul(*saved++, nullptr, 10);\n" for name in FLASH)
        + r"""
  for (int n = atoi(argv[1]); n > 0; --n) { now_ms += 1000; pass(); }
  if (std::string(argv[2]) == "shutdown") on_shutdown();
  printf("%u %u\n", unsigned(law_relay_in.fan1_run_s), unsigned(law_relay_in.fan2_run_s));
"""
        + "".join(f'  printf("%u ", unsigned({name}));\n' for name in FLASH)
        + "}\n"
    )
    command = ["c++", "-std=c++17", "-I", str(ROOT / "firmware/lib"), str(source), "-o", str(binary)]
    subprocess.run(command, check=True, timeout=60)

    def run(seconds, end):
        """One run of the controller: its payloads, the fans' seconds that pick the lead, and the flash after it."""
        saved = [value if settings[name]["restore_value"] else 0 for name, value in FLASH.items()]
        command = [str(binary), str(seconds), end, *map(str, saved)]
        out = subprocess.run(command, check=True, capture_output=True, text=True, timeout=60).stdout
        *payloads, lead, flash = out.splitlines()
        return [json.loads(p) for p in payloads], lead.split(), dict(zip(FLASH, map(int, flash.split()), strict=True))

    return run


def test_the_payload_and_the_lead_fan_go_on_from_the_saved_counters(controller):
    payloads, lead, _ = controller(15, "power cut")
    counters = after(1)
    assert payloads == [
        {"v": 2}
        | {key: counters[f"persist_starts_{relay}"] for relay, key in KEYS.items()}
        | {f"{key}s": counters[f"persist_{relay}_run_s"] for relay, key in KEYS.items()}
    ]
    assert lead == [str(counters["persist_fan1_run_s"]), str(counters["persist_fan2_run_s"])]


@pytest.mark.parametrize(
    ("seconds", "end", "rounds"),
    (
        (599, "power cut", 0),
        (600, "power cut", 1),  # the first copy, ten minutes after the start
        (4199, "power cut", 1),
        (4200, "power cut", 2),  # the next one, an hour later
        (3000, "shutdown", 2),  # an update or a planned restart loses nothing
    ),
)
def test_what_a_restart_keeps(controller, seconds, end, rounds):
    assert controller(seconds, end)[2] == after(rounds)
