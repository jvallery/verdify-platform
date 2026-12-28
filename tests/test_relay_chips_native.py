"""Run the lines of controls.yaml that send the relay chips their outputs again, against a fake driver.

relay_chip_step() has its own tests (firmware/test/test_running_alone.cpp). Here the order in the control pass, the
chip and relay that each line names, and the repeated setup are the firmware's own text.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLS = (ROOT / "firmware/greenhouse/controls.yaml").read_text()
HARDWARE = (ROOT / "firmware/greenhouse/hardware.yaml").read_text()


def lines(first, end):
    start = CONTROLS.index(first)
    return CONTROLS[start : CONTROLS.index(end, start)]


READ = lines("const bool relay_chip_failed[kRelayChips]", "// The drivers switch,")
SEND = lines("            static RelayChip relay_chips[kRelayChips];", "          /**************** 14 ").rstrip()[:-1]


def test_the_chips_are_read_first_and_sent_last():
    order = [
        CONTROLS.index(text)
        for text in (
            "const bool relay_chip_failed[kRelayChips]",
            "set_relay(R[0]",
            "direct_wet_relay_watchdog();",
            "static RelayChip relay_chips[kRelayChips];",
        )
    ]
    assert order == sorted(order)


def test_each_chip_is_named_with_a_relay_of_its_own():
    pairs = re.findall(r"send_again\(id\((\w+)\), id\((\w+)\)\)", SEND)
    assert [chip for chip, _ in pairs] == ["pcf_out_1", "pcf_out_2"]
    for chip, relay in pairs:
        if relay == "west_wall_mister":
            # The public switch now gates ON before forwarding to the GPIO.
            wrapper = HARDWARE[HARDWARE.index(f"id: {relay}\n") :]
            assert f"id({relay}_output).turn_off();" in wrapper
            relay += "_output"
        block = HARDWARE[HARDWARE.index(f"id: {relay}\n") :]
        assert re.search(r"pcf8574: (\w+)", block).group(1) == chip
    assert re.search(r"id: pcf_out_1\n\s+address: 0x21\n\s+- id: pcf_out_2\n\s+address: 0x25\n", HARDWARE)


def test_a_failed_write_a_failed_setup_and_the_report(tmp_path):
    source, binary = tmp_path / "chips.cpp", tmp_path / "chips"
    source.write_text(
        r"""
#include <cassert>
#include <cstdio>
#include <string>
#include "running_alone.h"
#define ESP_LOGE(...)
namespace esphome::i2c { enum ErrorCode { ERROR_OK, ERROR_TIMEOUT }; }
struct Chip {
  bool silent = false, failed = false, warning = false;
  int setups = 0, writes = 0;
  bool is_failed() { return failed; }
  bool status_has_warning() { return warning; }
  esphome::i2c::ErrorCode read(uint8_t *, size_t) { return silent ? esphome::i2c::ERROR_TIMEOUT : esphome::i2c::ERROR_OK; }
  void reset_to_construction_state() { failed = false; }
  void setup() { assert(!failed); setups++; failed = silent; }
  void write() { if (failed) return; writes++; warning = silent; }
};
static Chip c1, c2;
namespace esphome::switch_ { struct Switch { Chip *chip; bool state; void control(bool on) { assert(on == state); chip->write(); } }; }
static esphome::switch_::Switch s1{&c1, false}, s2{&c2, true};
struct Text { std::string last; int n = 0; void publish_state(const char *t) { last = t; n++; } };
static Text gh_relay_chips;
static int8_t relay_chips_down = -1;
struct Pointers { Chip *pcf_out_1 = &c1, *pcf_out_2 = &c2; esphome::switch_::Switch *west_wall_mister = &s1, *fan1_rly = &s2; } p;
static void pass(uint32_t now_ms) {
"""
        + re.sub(r"id\((pcf_out_\d)\)\.", r"p.\1->", READ)
        + re.sub(
            r"id\((\w+)\)",
            lambda m: ("p." if m[1] in ("west_wall_mister", "fan1_rly") or "pcf" in m[1] else "") + m[1],
            SEND,
        )
        + r"""
}
int main() {
  uint32_t t = 1000;
  pass(t);
  assert(c1.writes == 1 && c2.writes == 1 && relay_chips_down == 0 && gh_relay_chips.n == 1);
  c2.silent = true; c2.write();             // a command to 0x25 is lost
  pass(t += 1000); assert(c2.writes == 3 && c1.writes == 1);
  c2.silent = false;
  pass(t += 1000); assert(c2.writes == 4 && !c2.warning);
  pass(t += 1000); assert(c2.writes == 4);
  c1.failed = c1.silent = true;             // 0x21 missed its setup and stays silent
  for (int i = 0; i < 31; i++) pass(t += 1000);
  assert(relay_chips_down == 1 && c1.setups == 0 && c1.writes == 1);
  assert(gh_relay_chips.last == "{\"v\":1,\"down\":[\"0x21\"],\"failed_passes\":[31,2]}");
  c1.silent = false;
  pass(t += 1000); assert(c1.setups == 1 && !c1.failed && c1.writes == 2);
  pass(t += 1000); assert(relay_chips_down == 0 && gh_relay_chips.n == 3);
}
"""
    )
    include = ["-I", str(ROOT / "firmware/lib")]
    subprocess.run(["c++", "-std=c++17", *include, str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
