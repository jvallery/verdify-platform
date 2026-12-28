"""Run the controller's safety decisions with in-memory relays and no device."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HOUSE = ROOT / "firmware/greenhouse"


def run(tmp_path, body):
    binary = tmp_path / "relays"
    source = tmp_path / "relays.cpp"
    source.write_text(
        """
#include <cassert>
#include "climate_law_glue.h"
#include "irrigation_program.h"
#define ESP_LOGE(...)
#define id(x) x
struct Relay {
    bool state = false;
    void turn_off() { state = false; }
    void turn_on() { state = true; }
    void publish_state(bool on) { state = on; }
};
struct Chip {
    bool is_failed() { return false; }
    bool status_has_warning() { return false; }
};
Chip pcf_out_1, pcf_out_2;
int8_t relay_chips_down = 0;
"""
        + body
    )
    subprocess.run(["c++", "-std=c++17", "-I", ROOT / "firmware/lib", source, "-o", binary], check=True, timeout=60)
    subprocess.run([binary], check=True, timeout=5)


def test_clean_relays_require_their_own_grant_and_a_closed_master(tmp_path):
    switches = yaml.safe_load((HOUSE / "hardware.yaml").read_text())["switch"]
    by_id = {switch["id"]: switch for switch in switches}
    clean = {"wall_drips": 1, "center_mister": 4, "center_drips": 5, "south_wall_mister": 7, "west_wall_mister": 9}
    body = "int main() { Relay fertilizer_master_valve;\n"
    for name, line in clean.items():
        action = by_id[name]["turn_on_action"][0]["lambda"]
        body += f"""
        {{
            Relay {name}, {name}_output;
            constexpr auto grant = verdify_irr::irr_bit(verdify_irr::kL{line:02});
            for (bool master : {{false, true}}) {{
                fertilizer_master_valve.state = master;
                for (uint16_t irr_grant_mask : {{uint16_t(0), uint16_t(~grant), grant}}) {{
                    {name}.state = false;
                    {name}_output.state = false;
                    [&]() {{
                        {action}
                    }}();
                    assert({name}.state == (!master && irr_grant_mask == grant));
                }}
            }}
        }}
        """
    run(tmp_path, body + "}")


def test_sensor_fault_and_fog_holds_reach_relay_outputs(tmp_path):
    controls = (HOUSE / "controls.yaml").read_text()

    def section(first, end):
        start = controls.index(first)
        return controls[start : controls.index(end, start)]

    run(
        tmp_path,
        """
enum Hold { none, occupancy, master, drip, conflict, budget, ceiling };
bool irr_fog_run() { return true; }
RelayOutputs step(Mode mode, Hold hold, bool manual_fog_latched = false,
                  float outdoorT = 75, uint32_t outdoor_age = 0, bool occupancy_inhibit_enabled = true, bool vent_open = false) {
    struct { float temp_low; } corridor{60};
    struct { float low; } law_band{55};
    climate_law::Output law_request{};
    climate_law::RelayState law_relays{};
    RelayCounters relay_counters{};
    Relay vent{vent_open}, off, *heat1_rly = &off, *heat2_rly = &off, *fan1_rly = &off, *fan2_rly = &off, *fog_rly = &off, *vent_rly = &vent;
    bool manual_fans_latched = false, manual_fans_vent_closed = false, manual_fans_ended = false, manual_fog_ended = false;
    bool greenhouse_occupied = hold == occupancy, fert_master_on = hold == master, drip_relay_open = hold == drip;
    bool irrigation_water_conflict = hold == conflict, climate_water_budget_block = hold == budget;
    bool mister_volume_hard_block = hold == ceiling;
    const uint32_t raw_dt_ms = 1000;
"""
        + section("static bool no_indoor_prev", "// ── MANUAL RUNS")
        + section("const bool occupancy_moisture_block", "// #1160")
        + section("const FogForceOffInputs fog_rails", "if (occupancy_moisture_block !=")
        + section("climate_law::RelayInputs law_relay_in", "const ManualForce manual_force")
        + """
    return ov_out;
}
int main() {
    assert(step(IDLE, none).fog);
    assert(step(IDLE, occupancy, false, 75, 0, false).fog);
    for (Hold h : {occupancy, master, drip, conflict, budget, ceiling}) {
        assert(!step(IDLE, h).fog);
        assert(step(IDLE, h, true).fog == (h == occupancy || h == budget));
    }
    auto hot = step(SENSOR_FAULT, none);
    assert(!hot.fog && hot.vent && !hot.fan1 && !hot.fan2 && !hot.heat1 && !hot.heat2);
    auto next = step(SENSOR_FAULT, none, false, 75, 0, true, true);
    assert(next.vent && (next.fan1 != next.fan2));
    auto cold = step(SENSOR_FAULT, none, false, 50);
    assert(!cold.fog && !cold.vent && cold.heat1 && !cold.heat2);
    auto stale = step(SENSOR_FAULT, none, false, 50, 86400);
    assert(!stale.fog && !stale.vent && !stale.heat1 && !stale.heat2 && !stale.fan1 && !stale.fan2);
    assert(step(SENSOR_FAULT, none, true).fog);
}
""",
    )
