"""Run the lighting block of the control loop, as controls.yaml has it, through starts and lost connections.

The rules lamp_command_due() and lamp_light() have their own tests (firmware/test/test_greenhouse_logic.cpp). Here
their caller runs: which lamp is told what, when and how often, and by which light. Only the clock, the sun's times,
Home Assistant, the two switches, the light meters and the text sensors are stand-ins; every setting has the value it
has after a start.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

STAND_INS = r"""
#include <cstdio>
#include <string>
#include "greenhouse_logic.h"
#include "running_alone.h"
#define ESP_LOGI(...)
#define ESP_LOGW(...)
static uint32_t now_ms = 0;
static const uint32_t dt_ms = 1000;
static const SolarTimes sv2_solar{440, 719, 998};  // December 22: from 7:20 to 16:38

struct Now { bool valid; int hour, minute; time_t timestamp; bool is_valid() const { return valid; } };
struct Clock { bool valid = true; int hour = 12, minute = 0; Now now() const { return {valid, hour, minute, 0}; } };
static Clock clock_, *sntp_time = &clock_;

struct Client { uint32_t connection_id; size_t syncing; };
struct Api {  // the ingestor is connected all the time, and switches no lamp
  Client home_assistant;
  Client recorder_snapshot(bool (*wanted)(const char*)) const {
    if (wanted("verdify-ingestor")) return {1, 0};
    return wanted("Home Assistant 2026.12.1") ? home_assistant : Client{0, 0};
  }
};
static Api api_{{0, 0}}, *ha_api = &api_;

namespace esphome { namespace switch_ {
struct Switch {  // like the real two, it shows what was asked
  const char* lamp;
  bool state;
  void turn_on() { tell(true); }
  void turn_off() { tell(false); }
  void tell(bool on) { state = on; printf("%u %s %s\n", unsigned(now_ms / 1000), lamp, on ? "on" : "off"); }
};
} }
static esphome::switch_::Switch main_{"main", false}, *grow_light_main = &main_;
static esphome::switch_::Switch grow_{"grow", false}, *grow_light_grow = &grow_;

struct Sensor { float state; void publish_state(const std::string&) {} };
static Sensor meter_{NAN}, *canopy_ppfd = &meter_;  // the meter in the house is silent
static Sensor sensor_{0.0f}, *gl_main_state_text = &sensor_, *gl_grow_state_text = &sensor_, *gl_main_reason = &sensor_,
    *gl_grow_reason = &sensor_, *gl_main_decision_epoch = &sensor_, *gl_grow_decision_epoch = &sensor_;
struct Source {
  void publish_state(const std::string& s) { printf("%u by %s\n", unsigned(now_ms / 1000), s.c_str()); }
};
static Source source_, *gl_light_source = &source_;
static bool station = true;  // the station on the roof reports
"""

SCENE = r"""
int main(int argc, char** argv) {
  for (int i = 1; i < argc; ++i) {
    const std::string step = argv[i];
    if (step == "dark") tempest_lux = 1000.0f;
    else if (step == "bright") tempest_lux = 90000.0f;
    else if (step == "house-dark") meter_.state = 4.0f;
    else if (step == "house-bright") meter_.state = 400.0f;
    else if (step == "house-silent") meter_.state = NAN;
    else if (step == "roof-silent") station = false;
    else if (step == "roof-limit-300") outdoor_staleness_max_s = 300;
    else if (step.find(':') == 2) { clock_.hour = std::stoi(step); clock_.minute = std::stoi(step.substr(3)); }
    else if (step == "person") greenhouse_occupied = true;
    else if (step == "no-clock") clock_.valid = false;
    else if (step == "main-over") gl_main_sunset_hour = 12;  // it is 12:00
    else if (step == "main-shows-on") main_.state = true;
    else if (step == "grow-shows-on") grow_.state = true;
    else if (step == "away") api_.home_assistant = {0, 0};
    else if (step == "first-exchange") api_.home_assistant = {uint32_t(i + 1), 1};
    else if (step == "connected") api_.home_assistant.syncing = 0;
    else if (step == "hold-main-off") gl_main_hold_until_ms = manual_override_deadline_ms(now_ms, 15);
    else if (step == "hold-grow-off") gl_grow_hold_until_ms = manual_override_deadline_ms(now_ms, 15);
    else for (int n = std::stoi(step); n > 0; --n) {
      now_ms += 1000;
      if (station) tempest_last_obs_ms = now_ms;
      pass();
    }
  }
}
"""


@pytest.fixture(scope="module")
def controller(tmp_path_factory):
    firmware = ROOT / "firmware/greenhouse"
    controls = (firmware / "controls.yaml").read_text()
    start = controls.index("/*** B6 ")
    block = controls[start : controls.index("// Log a concise summary at debug level.", start)]
    settings = {
        item["id"]: item
        for name in ("globals.yaml", "external_sensors.yaml")
        for item in yaml.safe_load((firmware / name).read_text())["globals"]
    }
    used = sorted(settings.keys() & set(re.findall(r"\bid\((\w+)\)", block)))
    values = "".join(f"static {settings[x]['type']} {x} = {settings[x]['initial_value']};\n" for x in used)
    # What ESPHome makes of id(): a global is its value, everything else a pointer.
    block = re.sub(r"\bid\((\w+)\)(\.?)", lambda m: m[1] + (m[2] if m[1] in settings or not m[2] else "->"), block)
    work = tmp_path_factory.mktemp("lamps")
    source, binary = work / "lamps.cpp", work / "lamps"
    source.write_text(f"{STAND_INS}{values}static void pass() {{\n{block}\n}}\n{SCENE}")
    # -Wno-narrowing: the block fills 32-bit fields from 1000UL, which has 64 bits here and 32 on the controller.
    command = ["c++", "-std=c++17", "-Wno-narrowing", "-I", str(ROOT / "firmware/lib"), str(source), "-o", str(binary)]
    subprocess.run(command, check=True, timeout=60)

    def play(scene, light=False):
        """Play the steps; a number is that many passes, one a second. Returns every call to a lamp with its second,
        or by which light the lamps go, each time that the controller says it."""
        out = subprocess.run([str(binary), *scene.split()], check=True, capture_output=True, text=True, timeout=60)
        return [line for line in out.stdout.splitlines() if (" by " in line) is light]

    return play


CONNECT = "first-exchange 4 connected"


@pytest.mark.parametrize(
    ("at_the_start", "main", "grow"),
    (
        ("dark main-shows-on grow-shows-on", "on", "on"),
        ("bright", "off", "off"),
        ("dark main-over grow-shows-on", "off", "on"),
        ("dark no-clock", "off", "off"),
    ),
)
def test_after_a_start_each_lamp_is_told_its_decision_once(controller, at_the_start, main, grow):
    # The restored switches show the decision already, so there is no change to send. Home Assistant comes after 40 s
    # and is ready 30 s after its first exchange of 4 s.
    told = controller(f"{at_the_start} 40 {CONNECT} 3600 away 60 {CONNECT} 3600")
    assert told == [f"74 main {main}", f"74 grow {grow}"]


@pytest.mark.parametrize(
    ("hold", "told_again"), (("", ["main", "grow"]), ("hold-main-off", ["grow"]), ("hold-grow-off", ["main"]))
)
def test_a_lost_command_goes_out_once_more_but_not_during_a_manual_hold(controller, hold, told_again):
    # 17 November and 7 December: the decision turned to off while Home Assistant was away, and the lamps burned on.
    lost = f"dark main-shows-on grow-shows-on {CONNECT} 600 away 20 bright 100"
    told = controller(f"{lost} {hold} {CONNECT} 3600 away 60 {CONNECT} 3600")
    assert told[:2] == ["34 main on", "34 grow on"]  # the command of the start
    assert told[2:4] == ["625 main off", "625 grow off"]  # lost
    assert told[4:] == [f"758 {lamp} off" for lamp in told_again]


@pytest.mark.parametrize(
    ("meters", "light", "lamps"),
    (
        ("house-bright dark", "house", "off"),
        ("house-dark bright", "house", "on"),
        ("bright", "roof", "off"),
        ("dark", "roof", "on"),
        ("bright roof-silent", "clock", "on"),
        # After dark only the lamps can light the meter. It does not count then, whatever the roof says.
        ("18:00 house-bright dark", "roof", "on"),
        ("18:00 house-bright roof-silent", "clock", "on"),
        ("18:00 house-dark bright", "house", "on"),
    ),
)
def test_the_lamps_go_by_the_meter_in_the_house_then_the_roof_then_the_clock(controller, meters, light, lamps):
    scene = f"{meters} {CONNECT} 40"
    assert controller(scene, light=True) == [f"1 by {light}"]
    assert controller(scene)[-2:] == [f"34 main {lamps}", f"34 grow {lamps}"]


def test_the_controller_says_a_new_light_at_once_and_repeats_it_every_five_minutes(controller):
    said = controller("house-dark dark 400 house-silent 400 roof-silent 1100 house-dark 10", light=True)
    assert said == ["1 by house", "301 by house", "401 by roof", "701 by roof"] + [
        f"{second} by {light}"
        for second, light in ((1001, "roof"), (1301, "roof"), (1401, "clock"), (1701, "clock"), (1901, "house"))
    ]
    # The setting for the oldest reading of the roof counts, here 300 s instead of 600.
    assert controller("dark roof-limit-300 10 roof-silent 400", light=True)[1:] == ["301 by roof", "311 by clock"]
    assert controller("house-dark no-clock 1000", light=True) == []


def test_the_average_and_the_verdict_of_the_evening_last_from_pass_to_pass(controller):
    # From 400 down to 4 the average needs 25 minutes and 12 seconds to fall below 175.
    assert controller(f"house-bright {CONNECT} 40 house-dark 3000")[-2:] == ["1556 main on", "1556 grow on"]
    # Dark begins at 17:08. What the meter sees then counts for the next day too.
    said = controller("17:07 house-bright dark 10 17:08 10 12:00 10", light=True)
    assert said == ["1 by house", "11 by roof"]


@pytest.mark.parametrize(
    ("meters", "main"), (("house-dark bright", "on"), ("house-bright dark", "off"), ("roof-silent", "off"))
)
def test_a_person_gets_light_when_it_is_dim_but_not_when_no_light_is_known(controller, meters, main):
    # The hours of the main lamps are over, so only the person can switch them on.
    assert f"34 main {main}" in controller(f"main-over {meters} person {CONNECT} 40")
