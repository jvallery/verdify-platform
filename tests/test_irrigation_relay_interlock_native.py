"""Fault-inject the real wet-switch actions and adapter, without ESP32 or live I/O.

The stand-in driver keeps three distinct things: switch publications, the PCF's
cached output byte, and the byte delivered to hardware. Every attempted write is
audited, so an ON followed immediately by an OFF cannot hide an unsafe pulse.
Only the focused main below runs; the existing native main supplies fixtures but
is renamed and never called.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from verdify_schemas.irrigation import parse_irr_events, parse_irr_state

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware"
CLEAN = (
    "wall_drips",
    "center_mister",
    "center_drips",
    "south_wall_mister",
    "west_wall_mister",
    "fog_rly",
)
MASTER = "fertilizer_master_valve"
WRAPPERS = (*CLEAN, MASTER)
GLOBALS = {"irr_grant_mask", "relay_chips_down", "last_off_west_ms", "last_off_south_ms", "last_off_center_ms"}
MISTER_ZONES = ("south", "west", "center")
CLIMATE_GLOBALS = (
    *(f"last_fire_{zone}_ms" for zone in MISTER_ZONES),
    *(f"cnt_mister_{zone}_today" for zone in MISTER_ZONES),
    "cnt_mister_fairness_overrides_today",
    "mister_pulse_zone",
    "mister_selected_zone",
    "mister_vpd_at_start",
)


def _ids(text, plain=GLOBALS):
    """Perform ESPHome's id() reference/pointer conversion on the live lambdas."""
    return re.sub(
        r"\bid\((\w+)\)(\.?)",
        lambda m: m[1] + (m[2] if m[1] in plain or not m[2] else "->"),
        text,
    )


def _function(text, name):
    """Extract one complete inline function; its body remains production code."""
    start = text.index("inline ", text.rfind("\n", 0, text.index(f" {name}(")))
    opening = text.index("{", start)
    depth = 1
    end = opening + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


STAND_INS = r"""
#define main original_native_main
#include "test_irrigation_program.cpp"
#undef main
#include <cassert>
#include <functional>
#include <string>
#include <vector>
#define ESP_LOGE(...)
#define ESP_LOGW(...)
#define ESP_LOGI(...)
static uint32_t fake_ms = 100000;
static uint32_t millis() { return fake_ms; }
namespace esphome {
inline uint32_t millis() { return fake_ms; }
namespace i2c { enum ErrorCode { ERROR_OK, ERROR_TIMEOUT }; }
struct Component {
  bool failed = false, warning = false;
  bool is_failed() const { return failed; }
  bool status_has_warning() const { return warning; }
};
}
struct Chip;
static void audit();
struct Chip : esphome::Component {
  uint8_t cached = 0, physical = 0;  // logical ON bits: electrical inversion is below this boundary
  bool silent = false;
  int lose_writes = 0, writes = 0, setups = 0;
  int on_attempts[8] = {}, rises[8] = {};
  std::vector<uint8_t> attempted;
  void write() {
    if (failed) return;  // PCF setup failure suppresses writes, but retains its cache
    ++writes;
    attempted.push_back(cached);
    for (int bit = 0; bit < 8; ++bit) if (cached & (1 << bit)) ++on_attempts[bit];
    warning = silent || lose_writes > 0;
    if (lose_writes > 0) --lose_writes;
    if (!warning) {
      for (int bit = 0; bit < 8; ++bit)
        if ((cached & (1 << bit)) && !(physical & (1 << bit))) ++rises[bit];
      physical = cached;
    }
    audit();
  }
  void pin_write(int pin, bool on) {
    cached = on ? uint8_t(cached | (1 << pin)) : uint8_t(cached & ~(1 << pin));
    write();
  }
  esphome::i2c::ErrorCode read(uint8_t*, size_t) {
    return silent ? esphome::i2c::ERROR_TIMEOUT : esphome::i2c::ERROR_OK;
  }
  void reset_to_construction_state() { failed = warning = false; }
  void setup() { ++setups; write(); }
};
static Chip chip1, chip2;
static Chip *pcf_out_1 = &chip1, *pcf_out_2 = &chip2;
namespace esphome::switch_ {
struct Switch {
  Chip* chip = nullptr;
  int pin = -1;
  bool state = false;
  std::function<void()> on, off, on_edge, off_edge;
  void publish_state(bool value) {
    const bool changed = state != value;
    state = value;
    if (changed && value && on_edge) on_edge();
    if (changed && !value && off_edge) off_edge();
  }
  void control(bool value) {
    if (chip != nullptr) {
      chip->pin_write(pin, value);
      publish_state(value);  // GPIO publishes even when the hardware write was lost
    } else if (value) {
      assert(on); on();
    } else {
      assert(off); off();
    }
  }
  void turn_on() { control(true); }
  void turn_off() { control(false); }
};
}
static uint16_t irr_grant_mask = 0;
static int8_t relay_chips_down = -1;
static uint32_t last_off_west_ms = 0, last_off_south_ms = 0, last_off_center_ms = 0;
// Includes fog on chip 2. Check after EVERY bus write, not only after an engine tick.
static void audit() {
  const bool clean = (chip1.physical & 0xB9) != 0 || (chip2.physical & 0x40) != 0;
  assert(!clean || !(chip2.physical & 0x02));
}
"""

ADAPTER_STAND_INS = r"""
namespace verdify_irr {
struct IrrEspBindings {
  esphome::switch_::Switch* relay[kLineCount]{};
  uint16_t* grant_mask = &irr_grant_mask;
  esphome::Component* relay_chip[2]{&chip1, &chip2};
  int8_t* relay_chips_down = &::relay_chips_down;
  int* cnt_drip_wall_today = nullptr;
  int* cnt_drip_center_today = nullptr;
};
struct IrrEsp {
  IrrEngine& eng;
  IrrOutputs& out;
  IrrEspBindings b{};
  uint16_t held = 0;
};
namespace detail {
// The adapter's relay/health/apply functions below are extracted verbatim. Only
// unrelated ESPHome text-sensor delivery and counter mirroring are stand-ins.
static void esp_publish(IrrEsp& g) {
  char text[kTextBufLen];
  IrrStateExtras extras{};
  irr_format_state(g.out.state, extras, text, sizeof(text));
  printf("STATE\t%s\n", text);
  irr_format_events(*g.eng.rtc, text, sizeof(text));
  printf("EVENTS\t%s\n", text);
}
static void esp_mirror(IrrEsp&) {}
"""

CLIMATE_STAND_INS = r"""
static int manifold_closes = 0;
static bool irr_vpd_grant(uint8_t, uint32_t) { return true; }
namespace climate_law {
static int opened = 0;
static void mister_opened(int&, int, uint32_t) { ++opened; }
static int mister_fairness_zone(int zone) { return zone; }
}
"""

PULSE_INPUTS = r"""
  auto close_climate_misters = []() { ++manifold_closes; };
  const int z = legacy_zone, mister_in = legacy_zone;
  const uint8_t zone_line = legacy_zone == 1 ? kL07 : legacy_zone == 2 ? kL09 : kL04;
  const uint32_t now_ms = fake_ms;
  const float avg_vpd = 2.0f;
  struct { uint32_t pulse_ms = 30000; } mister_cmd;
  int mister_law = 0;
  uint32_t mister_since_fire_ms[4] = {};
"""

SCENES = r"""
static esphome::switch_::Switch* clean[] = {
  wall_drips, center_mister, center_drips, south_wall_mister, west_wall_mister, fog_rly
};
static esphome::switch_::Switch* raw_clean[] = {
  wall_drips_output, center_mister_output, center_drips_output, south_wall_mister_output,
  west_wall_mister_output, fog_output
};
static void recover_chip(Chip* chip) {
  // Execute controls.yaml's actual setup/retry lambda through its normal relay.
  retry(chip, chip == &chip1 ? west_wall_mister : fan1_rly);
}
static bool physical_on(esphome::switch_::Switch* raw) {
  return (raw->chip->physical & (1 << raw->pin)) != 0;
}
static bool cached_on(esphome::switch_::Switch* raw) {
  return (raw->chip->cached & (1 << raw->pin)) != 0;
}
static int attempts(esphome::switch_::Switch* raw) {
  return raw->chip->on_attempts[raw->pin];
}
static void hardware_scene(const std::string& scene, int index) {
  irr_grant_mask = kGrantableMask;
  relay_chips_down = 0;
  auto* sw = index == 6 ? fertilizer_master_valve : clean[index];
  auto* raw = index == 6 ? fertilizer_master_output : raw_clean[index];
  if (scene == "healthy") {
    sw->turn_on();
    assert(sw->state && raw->state && cached_on(raw) && physical_on(raw));
    sw->turn_off();
    assert(!sw->state && !raw->state && !cached_on(raw) && !physical_on(raw));
    const int writes = raw->chip->writes;
    sw->turn_off();
    assert(raw->chip->writes == writes + 1);  // repeated OFF must actually write
  } else if (scene == "unknown") {
    relay_chips_down = -1;
    sw->turn_on();
    assert(!sw->state && !cached_on(raw) && attempts(raw) == 0);
  } else if (scene == "ungranted") {
    irr_grant_mask = 0;
    sw->turn_on();
    if (sw == fog_rly) assert(sw->state);  // fog is climate-owned
    else assert(!sw->state && !cached_on(raw) && attempts(raw) == 0);
  } else if (scene == "master_status" || scene == "clean_status") {
    // A setup failure, a transient write warning and the delayed down latch each veto ON.
    Chip* fault = scene == "master_status" ? &chip2 : &chip1;
    for (int kind = 0; kind < 3; ++kind) {
      fault->failed = kind == 0;
      fault->warning = kind == 1;
      relay_chips_down = kind == 2 ? (fault == &chip2 ? 2 : 1) : 0;
      sw->turn_on();
      assert(!sw->state && !cached_on(raw) && attempts(raw) == 0);
    }
  } else if (scene == "lost_clean_off") {
    sw->turn_on();
    assert(physical_on(raw));
    raw->chip->silent = true;
    sw->turn_off();
    assert(!sw->state && !cached_on(raw) && physical_on(raw));
    fertilizer_master_valve->turn_on();
    assert(!fertilizer_master_valve->state && attempts(fertilizer_master_output) == 0);
    raw->chip->silent = false;
    // Exercise setup recovery too: it writes the cached byte before the selected relay.
    raw->chip->failed = true;
    recover_chip(raw->chip);
    assert(raw->chip->setups == 1 && !physical_on(raw));
    fertilizer_master_valve->turn_on();
    assert(fertilizer_master_valve->state && physical_on(fertilizer_master_output));
  } else if (scene == "lost_master_off") {
    fertilizer_master_valve->turn_on();
    chip2.silent = true;
    fertilizer_master_valve->turn_off();
    assert(!fertilizer_master_valve->state && physical_on(fertilizer_master_output));
    sw->turn_on();
    assert(!sw->state && !cached_on(raw) && attempts(raw) == 0);
    chip2.silent = false;
    recover_chip(&chip2);  // fan rewrite must carry the cached master OFF
    assert(!physical_on(fertilizer_master_output));
    sw->turn_on();
    assert(sw->state && physical_on(raw));
  } else if (scene == "opposing_on") {
    sw->turn_on();
    fertilizer_master_valve->turn_on();
    assert(!fertilizer_master_valve->state && attempts(fertilizer_master_output) == 0);
    sw->turn_off();
    fertilizer_master_valve->turn_on();
    const int before = attempts(raw);
    sw->turn_on();
    assert(!sw->state && attempts(raw) == before);
  } else if (scene == "failed_on") {
    raw->chip->lose_writes = 1;
    sw->turn_on();
    assert(!sw->state && !raw->state && !cached_on(raw) && !physical_on(raw));
    assert(attempts(raw) == 1);  // the ON really was attempted and lost
    raw->chip->failed = true;
    recover_chip(raw->chip);
    assert(!cached_on(raw) && !physical_on(raw) && attempts(raw) == 1);
  } else assert(false);
}

// The climate loop's own starts, from controls.yaml: a mister pulse and the relay driver.
static void climate_scene(const std::string& scene, int index) {
  relay_chips_down = 0;
  const bool refused = scene == "refused";
  const int zone = index;  // 1 south, 2 west, 3 center
  esphome::switch_::Switch* mister = zone == 1 ? south_wall_mister : zone == 2 ? west_wall_mister : center_mister;
  int* counts[] = {nullptr, &cnt_mister_south_today, &cnt_mister_west_today, &cnt_mister_center_today};
  irr_grant_mask = kGrantableMask;
  if (refused) chip2.warning = true;  // the master valve's state is not known
  mister_pulse(zone);
  assert(mister->state == !refused);
  assert(*counts[zone] == (refused ? 0 : 1) && cnt_mister_fairness_overrides_today == (refused ? 0 : 1));
  assert(climate_law::opened == (refused ? 0 : 1));
  assert(mister_pulse_zone == (refused ? 0 : zone));
  assert(manifold_closes == (refused ? 2 : 1));  // before every pulse, and to hand back a refused grant
  chip2.warning = false;
  mister->turn_off();

  RelayMeta fog{fog_rly};
  if (refused) chip2.warning = true;
  for (uint32_t now_ms = 1000; now_ms <= 5000; now_ms += 1000) drive_relay(fog, true, now_ms);
  chip2.warning = false;
  drive_relay(fog, false, 6000);
  assert(fog.runtime_ms == (refused ? 0u : 5000u));
}

struct Harness {
  Sim sim;
  IrrEsp g{sim.eng, sim.out};
  IrrProgram program = irr_rom_default();
  int wall_starts = 0, center_starts = 0;
  Harness(uint8_t line = kL02, bool schedule = true) {
    irr_grant_mask = 0;
    relay_chips_down = 0;
    program.enabled_mask = kWetMask;
    for (auto& entry : program.lines) entry.daily_cap_min = entry.vpd_reserve_min = 0;
    if (schedule) add_slot(program, 5, line, 1, 20, 1, 0, 10, 30);
    sim.epoch = at(0, 55);
    sim.boot(true, &program);
    sim.in.mister_min_off_s = 0;
    esphome::switch_::Switch* relays[kLineCount] = {
      wall_drips, wall_drips_fertilized, fertilizer_master_valve, center_mister,
      center_drips, center_drips_fertilized, south_wall_mister,
      south_wall_mister_fertilized, west_wall_mister, west_wall_mister_fertilized, fog_rly
    };
    for (uint8_t i = 0; i < kLineCount; ++i) g.b.relay[i] = relays[i];
    g.b.cnt_drip_wall_today = &wall_starts;
    g.b.cnt_drip_center_today = &center_starts;
  }
  void tick(unsigned seconds = 5) {
    fake_ms = sim.ms += seconds * 1000;
    sim.epoch += seconds;
    sim.in.now_ms = sim.ms;
    sim.in.clock = irr_clock_from_epoch(sim.epoch, sim.offset);
    sim.in.relay_on_mask = verdify_irr::detail::esp_relays_on(g);
    sim.in.relay_fault_mask = verdify_irr::detail::esp_relay_faults(g);
    irr_tick(sim.eng, sim.in, sim.out);
    verdify_irr::detail::esp_apply(g, 0);
  }
  void feed() {
    for (int i = 0; i < 12 && !fertilizer_master_valve->state; ++i) tick();
    assert(fertilizer_master_valve->state && sim.eng.run.stage == IrrStage::kFeed);
  }
  void finish() {
    for (int i = 0; i < 30 && sim.eng.run.kind != IrrRunKind::kNone; ++i) tick();
    assert(sim.eng.run.kind == IrrRunKind::kNone && !fertilizer_master_valve->state);
  }
  // One clean slot due at minute 1: a 600 s drip on L01, or three 60 s pulses on L07.
  void clean(bool drip) {
    if (drip) add_slot(program, 7, kL01, 1, 600);
    else add_slot(program, 7, kL07, 1, 60, 3, 60);
    members(program, kL07, false, true);
    sim.boot(true, &program);
    sim.in.mister_min_off_s = 0;
  }
  // Seconds the relay is really open until the run has ended (its token or its wait is gone).
  uint32_t watered(esphome::switch_::Switch* raw, unsigned limit_s = 9000) {
    uint32_t open_s = 0;
    for (unsigned s = 0; s < limit_s && sim.rtc.ring_count == 0; s += 5) {
      const bool open = physical_on(raw);
      tick();
      if (open) open_s += 5;
    }
    assert(sim.rtc.ring_count == 1 && sim.eng.run.kind == IrrRunKind::kNone);
    return open_s;
  }
  // The control loop's next pass sends the chip's outputs again; `after`: the engine ticks it takes.
  void fault(Chip* chip, unsigned after = 1) {
    chip->silent = true;
    chip->write();
    for (unsigned i = 0; i < after; ++i) tick();
    chip->silent = false;
    chip->write();
  }
  void outcome(IrrOutcome outcome, IrrReason reason) {
    assert(sim.rtc.ring_count == 1);
    assert(event_is(sim.last_event(), outcome, reason));
  }
};

// chip_index: bit 0 the faulted chip, bit 1 a mist window in place of the drip.
static void clean_scene(const std::string& scene, int chip_index) {
  Chip* chip = (chip_index & 1) ? &chip2 : &chip1;
  const bool drip = !(chip_index & 2);
  Harness h(kL02, false);
  if (scene != "run_now") h.clean(drip);
  esphome::switch_::Switch* sw = drip ? wall_drips : south_wall_mister;
  esphome::switch_::Switch* raw = drip ? wall_drips_output : south_wall_mister_output;
  const uint32_t planned = drip ? 600 : 180;
  auto start = [&]() {
    for (int i = 0; i < 12 && !sw->state; ++i) h.tick();
    assert(sw->state && physical_on(raw));
  };
  if (scene == "transient") {
    start();
    uint32_t before = 0;
    for (int i = 0; i < 5; ++i) { h.tick(); before += 5; }
    h.fault(chip);
    before += 5;
    assert(!sw->state && irr_grant_mask == 0 && h.sim.eng.run.kind != IrrRunKind::kNone);
    assert(h.sim.rtc.ring_count == 0 && !irr_drip_active(h.sim.eng));
    const uint32_t open_s = before + h.watered(raw);
    h.outcome(IrrOutcome::kOk, IrrReason::kNone);
    // The unconfirmed tick is given again; a mist pulse that was cut is given again whole.
    assert(open_s >= planned && open_s <= planned + (drip ? 5u : 60u));
  } else if (scene == "due") {
    chip->silent = true;
    chip->write();
    for (int i = 0; i < 4; ++i) h.tick();  // due in the first of these
    assert(!sw->state && attempts(raw) == 0 && h.sim.eng.run.kind == IrrRunKind::kNone);
    assert(h.sim.rtc.ring_count == 0 && !irr_claimed(h.sim.nvs.flash, 7, kDayNum));
    chip->silent = false;
    chip->write();
    assert(h.watered(raw) == planned);
    h.outcome(IrrOutcome::kOk, IrrReason::kNone);
  } else if (scene == "boot") {
    relay_chips_down = -1;  // the engine's first tick comes before the first control pass
    h.tick(); h.tick(); h.tick();
    assert(!sw->state && h.sim.rtc.ring_count == 0);
    relay_chips_down = 0;
    assert(h.watered(raw) == planned);
    h.outcome(IrrOutcome::kOk, IrrReason::kNone);
  } else if (scene == "lost_on") {
    chip1.lose_writes = 1;  // only the start itself is lost
    assert(h.watered(raw) == planned);
    h.outcome(IrrOutcome::kOk, IrrReason::kNone);
  } else if (scene == "silent") {
    start();
    chip->silent = true;
    chip->write();
    h.tick();
    chip->silent = false;  // the valve closes, then the chip is gone for good
    chip->write();
    assert(!physical_on(raw));
    chip->silent = true;
    chip->write();
    const uint32_t from = h.sim.ms;
    assert(h.watered(raw) == 0);
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    const uint32_t held_s = (h.sim.ms - from) / 1000;
    assert(held_s >= 3500 && held_s <= 3600 + 240);
  } else if (scene == "flapping") {
    // Every ON fails, and the chip answers again before the next tick: never open, still bounded.
    const uint32_t from = h.sim.ms;
    while (h.sim.rtc.ring_count == 0 && h.sim.ms - from < 9000000u) {
      chip1.lose_writes = 1;
      h.tick();
    }
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    assert(!sw->state && raw->chip->rises[raw->pin] == 0);
  } else if (scene == "recurring") {
    // Opens, runs one tick, faults, over and over: the unconfirmed water is bounded with the pause.
    uint32_t open_s = 0;
    while (h.sim.rtc.ring_count == 0) {
      const bool open = physical_on(raw);
      if (open) { chip->warning = true; }
      h.tick();
      chip->warning = false;
      if (open) open_s += 5;
      assert(open_s <= 3600 + planned);
    }
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
  } else if (scene == "stop") {
    start();
    h.fault(chip);
    irr_stop(h.sim.eng, kAllLines, h.sim.ms, h.sim.out);
    verdify_irr::detail::esp_apply(h.g, kGrantableMask);
    h.outcome(IrrOutcome::kStopped, IrrReason::kCmd);
    for (int i = 0; i < 60; ++i) h.tick();
    assert(!sw->state && !physical_on(raw) && h.sim.rtc.ring_count == 1);
  } else if (scene == "run_now") {
    h.tick();
    const IrrRunArgs args = drip ? IrrRunArgs{kL01, 60, 1, 0, 0, 0} : IrrRunArgs{kL07, 30, 2, 60, 0, 0};
    h.sim.eng.in.relay_fault_mask = 1;
    assert(irr_run_now(h.sim.eng, args, h.sim.ms, h.sim.out) == IrrRunResult::kLineFaulted);
    h.outcome(IrrOutcome::kSkipped, IrrReason::kFlt);
    h.sim.eng.in.relay_fault_mask = 0;
    assert(irr_run_now(h.sim.eng, args, h.sim.ms, h.sim.out) == IrrRunResult::kStarted);
  } else assert(false);
}

// A clock that is wrong for a while: the counters of the day it returns to are the real ones.
static void clock_scene(const std::string& scene) {
  Harness h(kL02, false);
  h.tick();
  IrrRtcBlock& b = h.sim.rtc;
  irr_count_water(h.sim.eng, 5000);
  b.line_on_s[kL01] = 300;
  b.zone_pulse_s[1] = 120;
  b.fault[1].count = 3;
  b.fault[1].latched = 1;
  b.fault[1].line = kL07;
  irr_rtc_seal(b);
  const uint16_t today = b.local_day;
  auto jump = [&](int days) { h.sim.epoch = uint32_t(int64_t(h.sim.epoch) + days * 86400); h.tick(); };
  if (scene == "returns") {
    jump(1);
    assert(b.local_day == today + 1 && b.water_centigal == 0 && !b.fault[1].latched);
    irr_count_water(h.sim.eng, 700);
    jump(-1);
    assert(b.local_day == today && b.water_centigal == 5700);
    assert(h.sim.eng.in.latch_mask & irr_bit(kL07));  // it holds in this very tick
    assert(b.line_on_s[kL01] == 300 && b.zone_pulse_s[1] == 120 && b.fault[1].latched && b.fault[1].count == 3);
    jump(1);  // the real next day starts at zero
    assert(b.local_day == today + 1 && b.water_centigal == 0 && b.line_on_s[kL01] == 0 && !b.fault[1].latched);
  } else if (scene == "back_only") {
    jump(-1);
    assert(b.local_day == today - 1 && b.water_centigal == 5000 && b.fault[1].latched);
    jump(1);
    assert(b.local_day == today && b.water_centigal == 5000 && b.line_on_s[kL01] == 300 && b.fault[1].latched);
  } else if (scene == "slow") {
    jump(-1);
    jump(-1);
    jump(2);
    assert(b.local_day == today && b.water_centigal == 5000 && b.fault[1].latched);
    h.sim.epoch -= 43200;
    for (int i = 0; i < 400 && b.local_day >= today; ++i) h.sim.epoch -= 3600, h.tick();
    while (b.local_day != today) h.tick(600);  // the slow clock runs through a midnight that is none
    assert(b.water_centigal == 5000 && b.line_on_s[kL01] == 300 && b.fault[1].latched);
    while (b.local_day == today) h.tick(600);
    assert(b.water_centigal == 0);
  } else if (scene == "midnight") {
    while (b.local_day == today) h.tick(600);  // the clock runs into the next day
    assert(b.water_centigal == 0 && b.line_on_s[kL01] == 0 && !b.fault[1].latched);
    irr_count_water(h.sim.eng, 700);
    jump(-1);  // yesterday's counts are not today's
    assert(b.water_centigal == 700);
    jump(1);
    assert(b.local_day == today + 1 && b.water_centigal == 700);
    while (b.local_day == today + 1) h.tick(600);
    assert(b.water_centigal == 0);
  } else assert(false);
}

static void engine_scene(const std::string& scene, int chip_index) {
  Harness h;
  if (scene == "healthy_feed") {
    h.feed();
    assert(physical_on(fertilizer_master_output) && wall_drips_fertilized->state);
    h.finish();
    h.outcome(IrrOutcome::kOk, IrrReason::kNone);
    assert(h.sim.nvs.flash.fert_stage == 0 && h.wall_starts == 2);
  } else if (scene == "due_lost_off") {
    h.tick();
    assert(wall_drips->state && h.sim.eng.run.stage == IrrStage::kPrewet);
    // The health sample is still good. Only the prewet -> feed OFF write fails.
    chip1.silent = true;
    h.tick(10);
    assert(!wall_drips->state && physical_on(wall_drips_output));
    assert(attempts(fertilizer_master_output) == 0);
    assert(!wall_drips_fertilized->state && h.sim.out.relay_mask == 0);
    h.tick();  // persist the flush stage and settle the interrupted feed
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    const uint32_t remaining = h.sim.eng.run.remaining_ms;
    h.tick(60);
    assert(h.sim.eng.run.remaining_ms == remaining && !wall_drips->state);
    chip1.silent = false;
    recover_chip(&chip1);
    h.tick();
    assert(wall_drips->state && !fertilizer_master_valve->state);
    h.finish();
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    assert(attempts(fertilizer_master_output) == 0);
    // The due occurrence stays claimed after the fault; no second feed starts.
    h.tick(60);
    assert(h.sim.rtc.ring_count == 1 && attempts(fertilizer_master_output) == 0);
  } else if (scene == "failed_feed_on") {
    h.tick();
    chip2.lose_writes = 1;
    h.tick(10);
    assert(!fertilizer_master_valve->state && !cached_on(fertilizer_master_output));
    assert(!wall_drips_fertilized->state && h.sim.out.relay_mask == 0);
    h.tick();
    h.finish();
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    assert(chip2.rises[1] == 0);
  } else if (scene == "failed_prewet_on") {
    chip1.lose_writes = 1;
    h.tick();
    assert(!wall_drips->state && h.wall_starts == 0);
    assert(!cached_on(wall_drips_output) && h.sim.out.relay_mask == 0);
    h.tick();
    h.finish();
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    assert(h.wall_starts == 1 && attempts(fertilizer_master_output) == 0);
  } else if (scene == "active_feed_fault") {
    h.feed();
    Chip* fault = chip_index == 0 ? &chip1 : &chip2;
    fault->silent = true;
    fault->write();  // establish a real failed transaction, not just a synthetic input flag
    h.tick();
    assert(!fertilizer_master_valve->state && !wall_drips_fertilized->state);
    assert(h.sim.out.relay_mask == 0 && irr_grant_mask == 0);
    h.tick();
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    fault->silent = false;
    recover_chip(fault);
    h.tick();
    h.finish();
    h.outcome(IrrOutcome::kShort, IrrReason::kFlt);
    assert(chip2.rises[1] == 1);
  } else if (scene == "failed_flush_on") {
    h.feed();
    irr_stop(h.sim.eng, kAllLines, h.sim.ms, h.sim.out);
    verdify_irr::detail::esp_apply(h.g, kGrantableMask);
    h.tick();  // journal the flush, which has not opened yet
    chip1.lose_writes = 1;
    h.tick();
    assert(!wall_drips->state && !cached_on(wall_drips_output));
    assert(h.wall_starts == 1 && h.sim.eng.run.remaining_ms == 30000);
    assert(!h.sim.eng.run.open && h.sim.out.relay_mask == 0);
    h.tick();
    assert(wall_drips->state && h.wall_starts == 2);
    h.tick();
    const uint32_t remaining = h.sim.eng.run.remaining_ms;
    Chip* fault = chip_index == 0 ? &chip1 : &chip2;
    fault->silent = true;
    fault->write();
    h.tick(15);
    assert(!wall_drips->state && h.sim.eng.run.remaining_ms == remaining);
    h.tick(30);
    assert(h.sim.eng.run.remaining_ms == remaining);
    fault->silent = false;
    recover_chip(fault);
    h.tick();
    h.finish();
    h.outcome(IrrOutcome::kStopped, IrrReason::kCmd);
  } else if (scene == "stop_flush" || scene == "flush_deadline" || scene == "restart_flush") {
    h.feed();
    Chip* fault = chip_index == 0 ? &chip1 : &chip2;
    fault->silent = true;
    // Stop must send OFF even though the subsequent bus retries may be needed.
    irr_stop(h.sim.eng, kAllLines, h.sim.ms, h.sim.out);
    verdify_irr::detail::esp_apply(h.g, kGrantableMask);
    assert(irr_grant_mask == 0 && !fertilizer_master_valve->state);
    h.tick();
    h.outcome(IrrOutcome::kStopped, IrrReason::kCmd);
    assert(h.sim.eng.run.stage == IrrStage::kFlush && !wall_drips->state);
    const uint32_t remaining = h.sim.eng.run.remaining_ms;
    h.tick(60);
    assert(h.sim.eng.run.remaining_ms == remaining && !wall_drips->state);
    if (scene == "flush_deadline") {
      h.tick(3600);
      assert(h.sim.eng.run.kind == IrrRunKind::kNone && h.sim.nvs.flash.fert_stage == 0);
      return;
    }
    if (scene == "restart_flush") {
      // Soft reset preserves the outcome ring and NVS flush journal, not relay knowledge.
      h.sim.boot(false, &h.program);
      h.g.held = irr_grant_mask = 0;
      relay_chips_down = -1;
      h.tick();
      assert(!wall_drips->state && h.sim.eng.run.stage == IrrStage::kFlush);
      h.outcome(IrrOutcome::kStopped, IrrReason::kCmd);
    }
    fault->silent = false;
    recover_chip(fault);
    relay_chips_down = 0;
    h.tick();
    assert(wall_drips->state && !physical_on(fertilizer_master_output));
    h.finish();
    h.outcome(IrrOutcome::kStopped, IrrReason::kCmd);
    assert(chip2.rises[1] == 1);  // interrupted feed was never resumed
  } else assert(false);
}

int main(int argc, char** argv) {
  assert(argc == 3);
  wire();
  const std::string scene = argv[1];
  const int index = std::stoi(argv[2]);
  if (scene.rfind("engine_", 0) == 0) engine_scene(scene.substr(7), index);
  else if (scene.rfind("run_", 0) == 0) clean_scene(scene.substr(4), index);
  else if (scene.rfind("clock_", 0) == 0) clock_scene(scene.substr(6));
  else if (scene.rfind("climate_", 0) == 0) climate_scene(scene.substr(8), index);
  else hardware_scene(scene, index);
  assert(checks_failed == 0);
}
"""


@pytest.fixture(scope="module")
def interlock(tmp_path_factory):
    hardware = yaml.safe_load((FIRMWARE / "greenhouse/hardware.yaml").read_text())
    switches = {item["id"]: item for item in hardware["switch"] if item["platform"] == "gpio" or item["id"] in WRAPPERS}
    declarations, wiring = [], []
    for name, item in switches.items():
        declarations.append(f"static esphome::switch_::Switch obj_{name}, *{name} = &obj_{name};")
        if item["platform"] == "gpio":
            pin = item["pin"]
            assert pin["inverted"] is True
            wiring.append(f"{name}->chip = {pin['pcf8574']}; {name}->pin = {pin['number']};")
        else:
            assert item.get("optimistic", False) is False
            assert item["restore_mode"] == "ALWAYS_OFF"
        for key, member in (
            ("turn_on_action", "on"),
            ("turn_off_action", "off"),
            ("on_turn_on", "on_edge"),
            ("on_turn_off", "off_edge"),
        ):
            if key in item:
                actions = item[key]
                assert all(set(action) == {"lambda"} for action in actions)
                body = _ids("\n".join(action["lambda"] for action in actions))
                wiring.append(f"{name}->{member} = []() {{\n{body}\n}};")
    for name in (*[f"{name}_output" for name in CLEAN[:-1]], "fog_output", "fertilizer_master_output"):
        assert switches[name]["internal"] is True
        assert switches[name]["restore_mode"] == "ALWAYS_OFF"

    controls = (FIRMWARE / "greenhouse/controls.yaml").read_text()
    start = controls.index("auto send_again =")
    retry = controls[start : controls.index("if (relay_chip_step", start)]
    # The climate loop's two starts: its relay driver, and what follows a mister pulse's grant.
    start = controls.index("struct RelayMeta {")
    meta = controls[start : controls.index("};", start) + 2]
    start = controls.index("auto update_runtime =")
    driver = controls[start : controls.index("/**************** 3", start)]
    start = controls.index("              close_climate_misters();\n              if (irr_vpd_grant(")
    pulse = controls[start : controls.index("mister_law_now = mister_law;", start)]
    pulse = pulse[: pulse.rindex("}")]  # the brace that closes `if (mister_cmd.open_zone >= 0)`
    climate = (
        "using namespace verdify_irr;\n"
        + "\n".join(f"static int {name} = 0;" for name in CLIMATE_GLOBALS)
        + CLIMATE_STAND_INS
        + meta
        + "\nstatic void drive_relay(RelayMeta& relay, bool want, uint32_t now_ms) {\n"
        + driver
        + "\nset_relay(relay, want);\n}\n"
        + "static void mister_pulse(int legacy_zone) {\n"
        + PULSE_INPUTS
        + _ids(pulse, GLOBALS | set(CLIMATE_GLOBALS))
        + "\n}\n"
    )
    glue = (FIRMWARE / "lib/irrigation_engine_esphome.h").read_text()
    adapter = "\n".join(_function(glue, name) for name in ("esp_relays_on", "esp_relay_faults", "esp_apply"))
    source_text = (
        STAND_INS
        + "\n".join(declarations)
        + "\nstatic void wire() {\n"
        + "\n".join(wiring)
        + "\n}\nstatic void retry(Chip* chip, esphome::switch_::Switch* relay) {\n"
        + retry
        + "\nsend_again(chip, relay);\n}\n"
        + ADAPTER_STAND_INS
        + adapter
        + "\n}}\n"
        + climate
        + SCENES
    )
    work = tmp_path_factory.mktemp("irrigation-relay-interlock")
    source, binary = work / "interlock.cpp", work / "interlock"
    source.write_text(source_text)
    subprocess.run(
        [
            "c++",
            "-std=c++17",
            "-I",
            str(FIRMWARE / "lib"),
            "-I",
            str(FIRMWARE / "test"),
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )

    def run(scene, index=0):
        result = subprocess.run([str(binary), scene, str(index)], capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        states, events = [], []
        for line in result.stdout.splitlines():
            kind, _, value = line.partition("\t")
            if kind == "STATE":
                states.append(parse_irr_state(value))
            elif kind == "EVENTS":
                events.extend(parse_irr_events(value))
        return states, events

    return run


@pytest.mark.parametrize("index", range(7), ids=WRAPPERS)
@pytest.mark.parametrize("scene", ("healthy", "unknown", "ungranted", "master_status", "failed_on"))
def test_wrappers_execute_before_the_gpio_write(interlock, scene, index):
    interlock(scene, index)


@pytest.mark.parametrize("index", range(6), ids=CLEAN)
@pytest.mark.parametrize("scene", ("lost_clean_off", "lost_master_off", "opposing_on"))
def test_both_directions_block_even_a_transient_on(interlock, scene, index):
    interlock(scene, index)


def test_master_requires_the_clean_chip_to_be_known_healthy(interlock):
    interlock("clean_status", 6)


@pytest.mark.parametrize("scene", ("healthy_feed", "due_lost_off", "failed_feed_on", "failed_prewet_on"))
def test_due_feed_outcomes_and_adapter_recheck(interlock, scene):
    states, events = interlock(f"engine_{scene}")
    assert states and events
    assert {event.reason for event in events} == ({None} if scene == "healthy_feed" else {"flt"})
    assert len({event.seq for event in events}) == 1


@pytest.mark.parametrize("chip", (0, 1), ids=("clean-chip", "master-chip"))
@pytest.mark.parametrize("scene", ("stop_flush", "restart_flush", "flush_deadline", "failed_flush_on"))
def test_stop_flush_and_restart_wait_for_known_closure(interlock, scene, chip):
    states, events = interlock(f"engine_{scene}", chip)
    assert states and events
    assert {event.reason for event in events} == {"cmd"}
    assert len({event.seq for event in events}) == 1


@pytest.mark.parametrize("chip", (0, 1), ids=("clean-chip", "master-chip"))
def test_active_feed_failure_never_resumes_feeding(interlock, chip):
    states, events = interlock("engine_active_feed_fault", chip)
    assert states and events
    assert {event.reason for event in events} == {"flt"}
    assert len({event.seq for event in events}) == 1


CLEAN_RUNS = {0: "drip-clean-chip", 1: "drip-master-chip", 2: "window-clean-chip", 3: "window-master-chip"}


@pytest.mark.parametrize("run", CLEAN_RUNS, ids=CLEAN_RUNS.values())
def test_clean_run_survives_transient_relay_fault(interlock, run):
    """One faulty tick closes the valve at once; the run goes on after it and gives all its water."""
    states, events = interlock("run_transient", run)
    assert "flt" in {wait.reason for state in states for wait in state.waiting}
    assert {(event.outcome.value, event.reason) for event in events} == {("ok", None)}


@pytest.mark.parametrize("run", CLEAN_RUNS, ids=CLEAN_RUNS.values())
@pytest.mark.parametrize("scene", ("due", "boot"))
def test_a_slot_due_in_a_relay_fault_waits_for_the_chip(interlock, scene, run):
    interlock(f"run_{scene}", run)


@pytest.mark.parametrize("run", (0, 2), ids=("drip", "window"))
def test_a_lost_start_is_tried_again(interlock, run):
    interlock("run_lost_on", run)


@pytest.mark.parametrize("run", CLEAN_RUNS, ids=CLEAN_RUNS.values())
def test_a_chip_that_stays_silent_ends_the_run_short(interlock, run):
    _, events = interlock("run_silent", run)
    assert {(event.outcome.value, event.reason) for event in events} == {("short", "flt")}


@pytest.mark.parametrize(
    ("scene", "run"), [("flapping", 0), ("flapping", 2), ("recurring", 0), ("recurring", 1), ("recurring", 2)]
)
def test_a_fault_that_returns_at_every_try_is_bounded_too(interlock, scene, run):
    interlock(f"run_{scene}", run)


@pytest.mark.parametrize("scene", ("stop", "run_now"))
@pytest.mark.parametrize("run", (0, 2), ids=("drip", "window"))
def test_a_person_overrules_a_paused_run_and_a_faulted_chip_refuses_one(interlock, scene, run):
    interlock(f"run_{scene}", run)


@pytest.mark.parametrize("scene", ("returns", "back_only", "slow", "midnight"))
def test_the_days_water_count_survives_a_clock_jump(interlock, scene):
    interlock(f"clock_{scene}")


@pytest.mark.parametrize("zone", (1, 2, 3), ids=MISTER_ZONES)
@pytest.mark.parametrize("scene", ("started", "refused"))
def test_only_a_start_that_happened_is_counted(interlock, scene, zone):
    interlock(f"climate_{scene}", zone)
