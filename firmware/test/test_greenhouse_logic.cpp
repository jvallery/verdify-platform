/*
 * test_greenhouse_logic.cpp — Native x86 tests for greenhouse controller logic.
 * Same code as ESP32. Tests all 11 fixes from 4-LLM review synthesis.
 *
 * Compile: g++ -std=c++17 -I../lib -o test_greenhouse test_greenhouse_logic.cpp
 */

#include "greenhouse_logic.h"
#include "irrigation_program.h"
#include "sntp_acquisition.h"
#include "probe_validity.h"
#include <cstdio>
#include <cstring>
#include <cassert>
#include <vector>
#include <cmath>
#include <string>
#include <fstream>
#include <functional>
#include <sstream>

static int tests_passed = 0;
static int tests_failed = 0;

#define TEST(name) \
    static void test_##name(); \
    static struct Register_##name { \
        Register_##name() { test_registry.push_back({#name, test_##name}); } \
    } reg_##name; \
    static void test_##name()

#define ASSERT_EQ(a, b) do { if ((a) != (b)) { printf("  FAIL: %s != %s (line %d)\n", #a, #b, __LINE__); tests_failed++; return; } } while(0)
#define ASSERT_TRUE(x) do { if (!(x)) { printf("  FAIL: %s (line %d)\n", #x, __LINE__); tests_failed++; return; } } while(0)
#define ASSERT_FALSE(x) ASSERT_TRUE(!(x))
#define PASS() tests_passed++

struct TestEntry { const char* name; void (*fn)(); };
static std::vector<TestEntry> test_registry;

// Truthful diagnostics reject nonfinite fields even when a temperature
// callback refreshed the shared probe timestamp. Steady values remain valid.
TEST(probe_validity_rejects_missing_stale_and_nonfinite_fields) {
    ASSERT_FALSE(probe_sample_fresh(300001u, 0u, 300000u));
    ASSERT_TRUE(probe_sample_fresh(300000u, 1u, 300000u));
    ASSERT_FALSE(probe_sample_fresh(300001u, 1u, 300000u));
    ASSERT_FALSE(probe_triple_finite(NAN, 60.0f, 1.0f));
    ASSERT_FALSE(probe_triple_finite(75.0f, NAN, 1.0f));
    ASSERT_FALSE(probe_triple_finite(75.0f, 60.0f, NAN));
    ASSERT_FALSE(probe_triple_finite(INFINITY, 60.0f, 1.0f));
    ASSERT_FALSE(probe_triple_finite(75.0f, -INFINITY, 1.0f));
    ASSERT_FALSE(probe_triple_finite(75.0f, 60.0f, INFINITY));
    PASS();
}

TEST(probe_validity_preserves_steady_values_and_uint32_wrap) {
    const uint32_t before_wrap = UINT32_MAX - 14u;
    ASSERT_TRUE(probe_sample_fresh(15u, before_wrap, 120000u));
    ASSERT_TRUE(probe_pair_finite(75.0f, 60.0f));
    ASSERT_TRUE(probe_triple_finite(75.0f, 60.0f, 1.0f));
    ASSERT_TRUE(probe_triple_finite(75.0f, 60.0f, 1.0f));
    ASSERT_TRUE(probe_triple_finite(32.0f, 100.0f, 0.0f));
    PASS();
}

TEST(probe_health_warns_before_aggregate_eligibility_expires) {
    ASSERT_FALSE(probe_sample_fresh(120001u, 1u, 120000u));
    ASSERT_TRUE(probe_sample_fresh(120001u, 1u, 300000u));
    PASS();
}

// #368: jump and flatline plausibility. Legitimate steps (the 3.2 F real
// maximum between ~60 s samples) and legitimate plateaus (14 minutes of
// identical readings) stay OK; the 2026-10-27 East spike reads JUMP.
TEST(probe_trend_accepts_real_steps_and_plateaus) {
    ProbeTrend p;
    uint32_t t = 1000u;
    ASSERT_TRUE(probe_trend_update(p, 60.0f, 70.0f, t) == ProbeTrendState::kOk);
    t += 60000u;
    ASSERT_TRUE(probe_trend_update(p, 63.2f, 55.0f, t) == ProbeTrendState::kOk);  // vent opening
    t += 60000u;
    ASSERT_TRUE(probe_trend_update(p, 60.4f, 85.0f, t) == ProbeTrendState::kOk);  // mist: RH is never a jump
    for (int i = 0; i < 14; ++i) {
        t += 60000u;
        ASSERT_TRUE(probe_trend_update(p, 60.4f, 85.0f, t) == ProbeTrendState::kOk);
    }
    // A wide gap (a reboot, a stale probe) is not a jump.
    t += 600000u;
    ASSERT_TRUE(probe_trend_update(p, 75.0f, 60.0f, t) == ProbeTrendState::kOk);
    PASS();
}

TEST(probe_trend_flags_the_east_spike_for_ten_minutes) {
    ProbeTrend p;
    uint32_t t = UINT32_MAX - 120000u;  // across the millis() wrap
    probe_trend_update(p, 60.4f, 70.0f, t);
    t += 60000u;
    ASSERT_TRUE(probe_trend_update(p, 86.4f, 70.0f, t) == ProbeTrendState::kJump);
    t += 62000u;
    ASSERT_TRUE(probe_trend_update(p, 62.1f, 70.1f, t) == ProbeTrendState::kJump);
    const uint32_t last_jump = t;
    while (t - last_jump < kProbeJumpHoldMs - 60000u) {
        t += 60000u;
        ASSERT_TRUE(probe_trend_update(p, 62.0f + float(t % 7u) * 0.1f, 70.0f, t) == ProbeTrendState::kJump);
    }
    t = last_jump + kProbeJumpHoldMs;
    ASSERT_TRUE(probe_trend_update(p, 62.3f, 70.2f, t) == ProbeTrendState::kOk);
    PASS();
}

TEST(probe_trend_flags_a_stuck_probe_after_sixty_minutes) {
    ProbeTrend p;
    uint32_t t = 5000u;
    probe_trend_update(p, 71.3f, 52.0f, t);
    for (uint32_t i = 1; i < 60; ++i) {
        ASSERT_TRUE(probe_trend_update(p, 71.3f, 52.0f, t + i * 60000u) == ProbeTrendState::kOk);
    }
    t += kProbeFlatMs;
    ASSERT_TRUE(probe_trend_update(p, 71.3f, 52.0f, t) == ProbeTrendState::kFlat);
    // RH alone moving is a live probe.
    ASSERT_TRUE(probe_trend_update(p, 71.3f, 52.1f, t + 60000u) == ProbeTrendState::kOk);
    // NaN restarts the trend instead of turning INVALID into FLAT.
    ASSERT_TRUE(probe_trend_update(p, NAN, 52.1f, t + 120000u) == ProbeTrendState::kOk);
    ASSERT_TRUE(probe_trend_update(p, 71.3f, 52.1f, t + 180000u) == ProbeTrendState::kOk);
    ASSERT_TRUE(probe_trend_update(p, 71.3f, 52.1f, t + 180000u + kProbeFlatMs - 1u) == ProbeTrendState::kOk);
    PASS();
}

TEST(minute_window_wraps_midnight) {
    ASSERT_TRUE(minute_in_window(local_minute_of_day(23, 30), local_minute_of_day(22, 0), 480));
    ASSERT_TRUE(minute_in_window(local_minute_of_day(5, 59), local_minute_of_day(22, 0), 480));
    ASSERT_FALSE(minute_in_window(local_minute_of_day(6, 0), local_minute_of_day(22, 0), 480));
    PASS();
}

TEST(climate_action_names_match_contract_order) {
    ASSERT_EQ(CLIMATE_DEHUM_VENT, 10);
    ASSERT_TRUE(strcmp(CLIMATE_ACTION_NAMES[CLIMATE_SENSOR_FAULT], "SENSOR_FAULT") == 0);
    ASSERT_TRUE(strcmp(CLIMATE_ACTION_NAMES[CLIMATE_VENT_COOL_MIST_ASSIST], "VENT_COOL_MIST_ASSIST") == 0);
    ASSERT_TRUE(strcmp(CLIMATE_ACTION_NAMES[CLIMATE_SEALED_HUMIDIFY], "SEALED_HUMIDIFY") == 0);
    ASSERT_TRUE(strcmp(CLIMATE_ACTION_NAMES[CLIMATE_DEHUM_VENT], "DEHUM_VENT") == 0);
    PASS();
}

// #23 (ENV-5 / M14): MIN-DARK GUARANTEE. The supplemental-lighting controller
// must never be able to drive the grow lights for more than 18 hours of the
// day, i.e. it must leave >=6h of guaranteed dark. This is a CONFIG-level
// property over LightingSetpoints, not a per-climate-row check (the replay
// corpus carries no lighting columns). It sweeps all 24 local hours under the
// worst-case assumption that the greenhouse is occupied and dark
// at EVERY hour (the worst case for the occupancy task-light branch that M14
// gated) and counts how many hours `evaluate_lighting` would permit the light.
// Pre-M14 the occupancy branch omitted in_window, so an all-occupied day could
// light all 24 hours → 0h dark (verified empirically: grow lights ON at 23:49
// local). Post-M14 the permitted hours equal the photoperiod window width.
static bool check_23_min_dark(const LightingSetpoints& sp_in) {
    LightingSetpoints sp = sp_in;
    validate_lighting_setpoints(sp);
    int permitted_hours = 0;
    for (int hour = 0; hour < 24; hour++) {
        LightingInputs in{};
        in.lux = 0.0f;                  // pitch dark
        in.lux_known = true;            // known, so the occupancy branch is eligible
        in.local_hour = hour;
        in.occupied = true;             // edge-case: someone present every hour
        LightingState st = initial_lighting_state();
        // current_on=false: ask whether the controller would TURN the light on.
        LightingDecision d = evaluate_lighting(in, sp, st, false, 120000u, 60.0f);
        if (d.want_on) permitted_hours++;
    }
    const int dark_hours = 24 - permitted_hours;
    return dark_hours >= 6;
}


TEST(invariant_23_min_dark_holds_for_production_window) {
    // ENV-5 / M14: the production [6,22) photoperiod leaves 8h dark → passes.
    LightingSetpoints sp{};
    sp.target_light_minutes = 960;
    sp.lux_on_threshold = 40000.0f;
    sp.lux_hysteresis = 8000.0f;
    sp.start_hour = 6;
    sp.cutoff_hour = 22;
    sp.min_on_ms = 120000u;
    sp.min_off_ms = 60000u;
    sp.auto_enabled = true;
    ASSERT_TRUE(check_23_min_dark(sp));
    PASS();
}

TEST(invariant_23_min_dark_catches_overlong_window) {
    // A window wider than 18h (e.g. 05:00→01:00 = 20h) leaves only 4h dark and
    // MUST breach. This is the regression the M14 gate + invariant guard against:
    // before M14 an all-occupied day could light all 24h regardless of window.
    LightingSetpoints sp{};
    sp.target_light_minutes = 960;
    sp.lux_on_threshold = 40000.0f;
    sp.lux_hysteresis = 8000.0f;
    sp.start_hour = 5;
    sp.cutoff_hour = 1;       // wraps midnight → 20h window
    sp.min_on_ms = 120000u;
    sp.min_off_ms = 60000u;
    sp.auto_enabled = true;
    ASSERT_FALSE(check_23_min_dark(sp));
    PASS();
}

TEST(s9_validate_swaps_inverted_vpd_bounds) {
    Setpoints sp = default_setpoints();
    // Operator typo: swapped low and high.
    sp.vpd_low = 1.5f;
    sp.vpd_high = 0.5f;
    validate_setpoints(sp);
    ASSERT_TRUE(sp.vpd_low < sp.vpd_high);
    // Individual clamps kept vpd_high inside [0.3, 5.0] and pulled
    // vpd_low below it.
    ASSERT_TRUE(sp.vpd_high >= 0.3f && sp.vpd_high <= 5.0f);
    ASSERT_TRUE(sp.vpd_low >= 0.1f);
    PASS();
}

TEST(s9_validate_enforces_vpd_ordering_across_all_four) {
    Setpoints sp = default_setpoints();
    // vpd_min_safe and vpd_max_safe were unclamped pre-sprint-9.
    sp.vpd_min_safe = 2.0f;   // nonsense: above vpd_low (0.5)
    sp.vpd_max_safe = 0.5f;   // nonsense: below vpd_high (1.2)
    validate_setpoints(sp);
    ASSERT_TRUE(sp.vpd_min_safe < sp.vpd_low);
    ASSERT_TRUE(sp.vpd_low < sp.vpd_high);
    ASSERT_TRUE(sp.vpd_high < sp.vpd_max_safe);
    PASS();
}

TEST(s9_validate_enforces_safety_gt_thigh_plus_dc2) {
    Setpoints sp = default_setpoints();
    sp.temp_high = 82.0f;
    sp.dC2 = 15.0f;          // 82 + 15 = 97, above safety_max 95
    sp.safety_max = 95.0f;
    validate_setpoints(sp);
    ASSERT_TRUE(sp.temp_high + sp.dC2 < sp.safety_max);
    PASS();
}

TEST(guardrails_default_and_fallback_to_40_100) {
    Setpoints sp = default_setpoints();
    ASSERT_TRUE(std::fabs((sp.safety_min) - (40.0f)) < 1e-4f);
    ASSERT_TRUE(std::fabs((sp.safety_max) - (100.0f)) < 1e-4f);
    validate_setpoints(sp);
    ASSERT_TRUE(std::fabs((sp.safety_min) - (40.0f)) < 1e-4f);   // default band (45..95) leaves rails alone
    ASSERT_TRUE(std::fabs((sp.safety_max) - (100.0f)) < 1e-4f);
    ASSERT_TRUE(std::fabs((sp.temp_low) - (45.0f)) < 1e-4f);
    ASSERT_TRUE(std::fabs((sp.temp_high) - (95.0f)) < 1e-4f);

    const float bad_min[] = {NAN, 10.0f, 75.0f};
    for (float v : bad_min) {
        Setpoints b = default_setpoints();
        b.safety_min = v;
        validate_setpoints(b);
        ASSERT_TRUE(std::fabs((b.safety_min) - (40.0f)) < 1e-4f);
        ASSERT_TRUE(std::fabs((b.safety_max) - (100.0f)) < 1e-4f);
    }
    const float bad_max[] = {NAN, 60.0f, 130.0f};
    for (float v : bad_max) {
        Setpoints b = default_setpoints();
        b.safety_max = v;
        validate_setpoints(b);
        ASSERT_TRUE(std::fabs((b.safety_min) - (40.0f)) < 1e-4f);
        ASSERT_TRUE(std::fabs((b.safety_max) - (100.0f)) < 1e-4f);
    }
    Setpoints inv = default_setpoints();   // inverted / too narrow for a band
    inv.safety_min = 70.0f; inv.safety_max = 75.0f;
    validate_setpoints(inv);
    ASSERT_TRUE(std::fabs((inv.safety_min) - (40.0f)) < 1e-4f);
    ASSERT_TRUE(std::fabs((inv.safety_max) - (100.0f)) < 1e-4f);
    PASS();
}

TEST(guardrails_band_stays_inside_rails) {
    Setpoints sp = default_setpoints();
    sp.temp_low = 38.0f;     // below the 40 °F rail
    sp.temp_high = 99.0f;    // within 5 °F of the 100 °F rail
    validate_setpoints(sp);
    ASSERT_TRUE(std::fabs((sp.safety_min) - (40.0f)) < 1e-4f);   // rails did not move
    ASSERT_TRUE(std::fabs((sp.safety_max) - (100.0f)) < 1e-4f);
    ASSERT_TRUE(std::fabs((sp.temp_low) - (45.0f)) < 1e-4f);
    ASSERT_TRUE(std::fabs((sp.temp_high) - (95.0f)) < 1e-4f);
    ASSERT_TRUE(sp.temp_high + sp.dC2 < sp.safety_max);
    ASSERT_TRUE(sp.temp_target >= sp.temp_low && sp.temp_target <= sp.temp_high);

    Setpoints narrow = default_setpoints();   // a narrow band at the cold rail keeps its order
    narrow.temp_low = 41.0f; narrow.temp_high = 47.0f;
    validate_setpoints(narrow);
    ASSERT_TRUE(narrow.temp_low >= narrow.safety_min + 5.0f - 1e-6f);
    ASSERT_TRUE(narrow.temp_low < narrow.temp_high);
    ASSERT_TRUE(narrow.temp_high <= narrow.safety_max - 5.0f + 1e-6f);
    PASS();
}

TEST(s9_validate_prevents_relief_longer_than_sealed) {
    Setpoints sp = default_setpoints();
    sp.sealed_max_ms = 100000;
    sp.relief_duration_ms = 200000;  // longer than sealed window
    validate_setpoints(sp);
    ASSERT_TRUE(sp.relief_duration_ms < sp.sealed_max_ms);
    PASS();
}

TEST(s9_validate_preserves_valid_input) {
    Setpoints sp = default_setpoints();
    Setpoints before = sp;
    validate_setpoints(sp);
    // Sensible defaults should survive unchanged for all the core fields.
    ASSERT_EQ(sp.temp_high, before.temp_high);
    ASSERT_EQ(sp.temp_low,  before.temp_low);
    ASSERT_EQ(sp.vpd_high,  before.vpd_high);
    ASSERT_EQ(sp.vpd_low,   before.vpd_low);
    ASSERT_EQ(sp.safety_max, before.safety_max);
    ASSERT_EQ(sp.safety_min, before.safety_min);
    // Firmware-v2 solar-relative knobs also survive sensible defaults unchanged.
    ASSERT_EQ(sp.wet_taper_before_sunset_min, before.wet_taper_before_sunset_min);
    ASSERT_EQ(sp.dawn_boost_offset_min, before.dawn_boost_offset_min);
    PASS();
}

TEST(validate_clamps_cooling_ai_policy_knobs) {
    Setpoints sp = default_setpoints();
    sp.cool_stage2_over_high_f = 99.0f;
    sp.cool_exit_hysteresis_f = 0.01f;
    sp.cold_vent_guard_delta_f = -4.0f;
    validate_setpoints(sp);
    ASSERT_EQ(sp.cool_stage2_over_high_f, 3.0f);
    ASSERT_EQ(sp.cool_exit_hysteresis_f, 0.3f);
    ASSERT_EQ(sp.cold_vent_guard_delta_f, 0.0f);
    PASS();
}

TEST(s14_validate_clamps_bias_heat_above_5) {
    Setpoints sp = default_setpoints();
    sp.bias_heat = 10.0f;
    validate_setpoints(sp);
    ASSERT_EQ(sp.bias_heat, 5.0f);
    PASS();
}

TEST(s14_validate_clamps_bias_heat_below_minus_5) {
    Setpoints sp = default_setpoints();
    sp.bias_heat = -10.0f;
    validate_setpoints(sp);
    ASSERT_EQ(sp.bias_heat, -5.0f);
    PASS();
}

TEST(s14_validate_clamps_bias_cool_above_5) {
    Setpoints sp = default_setpoints();
    sp.bias_cool = 50.0f;
    validate_setpoints(sp);
    ASSERT_EQ(sp.bias_cool, 5.0f);
    PASS();
}

TEST(s14_validate_clamps_bias_cool_below_minus_5) {
    Setpoints sp = default_setpoints();
    sp.bias_cool = -50.0f;
    validate_setpoints(sp);
    ASSERT_EQ(sp.bias_cool, -5.0f);
    PASS();
}

TEST(s14_validate_preserves_bias_in_range) {
    // Values inside [-5, 5] must survive validate unchanged.
    Setpoints sp = default_setpoints();
    sp.bias_heat = 3.0f;
    sp.bias_cool = -2.0f;
    validate_setpoints(sp);
    ASSERT_EQ(sp.bias_heat, 3.0f);
    ASSERT_EQ(sp.bias_cool, -2.0f);
    PASS();
}

static LightingSetpoints lighting_setpoints() {
    return {
        .target_light_minutes = 960,
        .lux_on_threshold = 40000.0f,
        .lux_hysteresis = 8000.0f,
        .start_hour = 6,
        .cutoff_hour = 22,
        .min_on_ms = 120000,
        .min_off_ms = 60000,
        .auto_enabled = true
    };
}

static LightingInputs lighting_inputs(float lux, int hour = 10, bool occupied = false, bool lux_known = true) {
    return {
        .lux = lux,
        .lux_known = lux_known,
        .local_hour = hour,
        .occupied = occupied
    };
}

TEST(lighting_state_machine_turns_on_below_lux_band) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(30000.0f), sp, s, false, 120000);
    ASSERT_TRUE(d.want_on);
    ASSERT_TRUE(d.in_window);
    ASSERT_TRUE(d.minutes_below_target);
    ASSERT_TRUE(d.lux_below_on_threshold);
    ASSERT_TRUE(d.plant_supplement_demand);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_TRUE(std::string(d.reason) == "plant_lux_low");
    PASS();
}

TEST(lighting_state_machine_holds_until_off_threshold) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(45000.0f), sp, s, true, 180000);
    ASSERT_TRUE(d.want_on);
    ASSERT_TRUE(d.lux_below_off_threshold);
    ASSERT_TRUE(d.plant_supplement_demand);
    ASSERT_TRUE(std::string(d.reason) == "plant_hysteresis_hold");
    PASS();
}

TEST(lighting_state_machine_enforces_min_on_dwell) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    evaluate_lighting(lighting_inputs(30000.0f), sp, s, false, 120000);
    auto d = evaluate_lighting(lighting_inputs(90000.0f), sp, s, true, 180000);
    ASSERT_TRUE(d.want_on);
    ASSERT_TRUE(std::string(d.reason) == "min_on_hold");
    PASS();
}

// #386: a solar cutoff removes demand, but cannot truncate an accepted
// minimum-on interval. Tick times are elapsed milliseconds, not wall time.
TEST(lighting_solar_cutoff_holds_only_until_exact_min_on_boundary) {
    auto sp = lighting_setpoints();
    sp.solar_phasing = true;
    auto s = initial_lighting_state();
    auto in = lighting_inputs(1000.0f, 17, true);
    in.local_minute = 59;
    in.sunrise_min = 360;
    in.sunset_min = 1080;
    auto on = evaluate_lighting(in, sp, s, false, 120000);
    ASSERT_TRUE(on.want_on);
    ASSERT_TRUE(on.in_window);
    ASSERT_EQ(s.last_transition_tick_ms, 120000u);

    in.local_hour = 18;
    in.local_minute = 0;
    auto held = evaluate_lighting(in, sp, s, true, 239999);
    ASSERT_FALSE(held.in_window);
    ASSERT_FALSE(held.plant_supplement_demand);
    ASSERT_FALSE(held.occupancy_task_light_demand);
    ASSERT_TRUE(held.want_on);
    ASSERT_TRUE(std::string(held.reason) == "min_on_hold");
    ASSERT_EQ(s.last_transition_tick_ms, 120000u);

    auto off = evaluate_lighting(in, sp, s, true, 240000);
    ASSERT_FALSE(off.want_on);
    ASSERT_TRUE(std::string(off.reason) == "outside_window");
    ASSERT_EQ(s.last_transition_tick_ms, 240000u);
    auto still_off = evaluate_lighting(in, sp, s, false, 240001);
    ASSERT_FALSE(still_off.want_on);
    ASSERT_TRUE(std::string(still_off.reason) == "outside_window");
    ASSERT_EQ(s.last_transition_tick_ms, 240000u);
    PASS();
}

// #1370: the MAIN light (occupancy_any_hour) turns on for occupancy at any hour,
// outside the photoperiod window too; the lux gate still applies.
TEST(lighting_main_occupancy_lights_outside_the_window) {
    auto sp = lighting_setpoints();
    sp.occupancy_any_hour = true;
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(0.0f, 23, true), sp, s, false, 120000);
    ASSERT_FALSE(d.in_window);
    ASSERT_TRUE(d.occupancy_task_light_demand);
    ASSERT_FALSE(d.plant_supplement_demand);
    ASSERT_TRUE(d.want_on);
    ASSERT_TRUE(std::string(d.reason) == "occupancy_lux_low");
    // 03:00 too: no hour is excluded.
    auto s2 = initial_lighting_state();
    auto early = evaluate_lighting(lighting_inputs(0.0f, 3, true), sp, s2, false, 120000);
    ASSERT_TRUE(early.want_on);
    PASS();
}

TEST(lighting_main_without_occupancy_stays_dark_outside_the_window) {
    auto sp = lighting_setpoints();
    sp.occupancy_any_hour = true;
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(0.0f, 23, false), sp, s, false, 120000);
    ASSERT_FALSE(d.want_on);
    ASSERT_TRUE(std::string(d.reason) == "outside_window");
    // Occupied but no known lux: nothing lights, as inside the window.
    auto s2 = initial_lighting_state();
    auto stale = evaluate_lighting(lighting_inputs(0.0f, 23, true, false), sp, s2, false, 120000);
    ASSERT_FALSE(stale.want_on);
    PASS();
}

// #1370: the GROW circuit (occupancy_any_hour false) keeps the photoperiod: an
// occupied night leaves it dark, so the Vandas keep their dark period.
TEST(lighting_grow_occupancy_stays_inside_the_window) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(0.0f, 23, true), sp, s, false, 120000);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_FALSE(d.want_on);
    ASSERT_TRUE(std::string(d.reason) == "outside_window");
    ASSERT_TRUE(check_23_min_dark(sp));
    PASS();
}

TEST(lighting_solar_cutoff_does_not_reverse_external_manual_off) {
    auto sp = lighting_setpoints();
    sp.solar_phasing = true;
    auto s = initial_lighting_state();
    auto in = lighting_inputs(1000.0f, 17, true);
    in.local_minute = 59;
    in.sunrise_min = 360;
    in.sunset_min = 1080;
    evaluate_lighting(in, sp, s, false, 120000);
    in.local_hour = 18;
    in.local_minute = 0;
    // The actual relay is already OFF; a prior automatic demand is not truth.
    auto off = evaluate_lighting(in, sp, s, false, 180000);
    ASSERT_FALSE(off.want_on);
    ASSERT_FALSE(s.on);
    ASSERT_TRUE(std::string(off.reason) == "outside_window");
    ASSERT_EQ(s.last_transition_tick_ms, 180000u);
    PASS();
}

TEST(lighting_manual_auto_disable_preempts_active_min_on_hold) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    evaluate_lighting(lighting_inputs(1000.0f), sp, s, false, 120000);
    sp.auto_enabled = false;
    auto off = evaluate_lighting(lighting_inputs(1000.0f), sp, s, true, 180000);
    ASSERT_FALSE(off.want_on);
    ASSERT_TRUE(std::string(off.reason) == "auto_disabled");
    PASS();
}

TEST(lighting_state_machine_respects_per_light_window_and_minutes_goal) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto night = evaluate_lighting(lighting_inputs(1000.0f, 23), sp, s, false, 120000);
    ASSERT_FALSE(night.want_on);
    ASSERT_TRUE(std::string(night.reason) == "outside_window");

    sp.target_light_minutes = 1;
    evaluate_lighting(lighting_inputs(90000.0f, 10), sp, s, false, 180000, 60.0f);
    auto met = evaluate_lighting(lighting_inputs(1000.0f, 10), sp, s, false, 240000, 60.0f);
    ASSERT_FALSE(met.want_on);
    ASSERT_TRUE(std::string(met.reason) == "minutes_met");
    PASS();
}

TEST(lighting_occupancy_task_demand_turns_on_when_lux_low) {
    // ENV-5 (M14): occupancy task-light fires only INSIDE the photoperiod
    // window. Hour 12 is inside [6,22); lux below threshold.
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(1000.0f, 12, true), sp, s, false, 120000);
    ASSERT_TRUE(d.want_on);
    ASSERT_TRUE(d.in_window);
    ASSERT_TRUE(d.lux_known);
    ASSERT_TRUE(d.occupancy_task_light_demand);
    ASSERT_TRUE(std::string(d.reason) == "occupancy_lux_low");
    PASS();
}

// ENV-5 (M14): the load-bearing dark-block guard. An evening visit (hour 23,
// OUTSIDE the [6,22) window) with low lux must NOT light — neither the
// occupancy task light nor the plant supplement. Pre-M14 the occupancy branch
// omitted in_window and grow lights came on at 23:49 local, violating the >=6h
// dark requirement the Vanda needs.
TEST(lighting_occupancy_cannot_light_during_dark_block) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(1000.0f, 23, true), sp, s, false, 120000);
    ASSERT_FALSE(d.want_on);
    ASSERT_FALSE(d.in_window);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_FALSE(d.plant_supplement_demand);
    ASSERT_TRUE(std::string(d.reason) == "outside_window");
    PASS();
}

TEST(lighting_occupancy_task_demand_stays_off_when_lux_high) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(90000.0f, 12, true), sp, s, false, 120000);
    ASSERT_FALSE(d.want_on);
    ASSERT_TRUE(d.lux_known);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_TRUE(std::string(d.reason) == "lux_sufficient");
    PASS();
}

TEST(lighting_occupancy_task_demand_requires_a_known_lux) {
    // In-window (hour 12) so the unknown-lux path is the one exercised,
    // not the ENV-5 dark-block. target_light_minutes met to suppress plant
    // demand, isolating the occupancy-lux-unavailable reason.
    auto sp = lighting_setpoints();
    sp.target_light_minutes = 0;  // plant minutes goal already met → no plant demand
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(1000.0f, 12, true, false), sp, s, false, 120000);
    ASSERT_FALSE(d.want_on);
    ASSERT_FALSE(d.lux_known);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_TRUE(std::string(d.reason) == "occupancy_lux_unavailable");
    PASS();
}

TEST(lighting_occupancy_holds_until_off_threshold) {
    // In-window (hour 12): occupancy hysteresis hold when lux sits
    // between the on and off thresholds and the light is already on.
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(45000.0f, 12, true), sp, s, true, 180000);
    ASSERT_TRUE(d.want_on);
    ASSERT_TRUE(d.occupancy_task_light_demand);
    ASSERT_TRUE(std::string(d.reason) == "occupancy_hysteresis_hold");
    PASS();
}

TEST(lighting_occupancy_clear_turns_off_without_plant_demand) {
    // Prime the light ON in-window (hour 12) with occupancy, then advance past
    // the min-on dwell so the hold cannot keep it on. Occupancy then clears AND
    // the hour rolls past cutoff into the dark block (hour 23): the light must
    // turn off for "outside_window".
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    evaluate_lighting(lighting_inputs(1000.0f, 12, true), sp, s, false, 120000);
    auto d = evaluate_lighting(lighting_inputs(1000.0f, 23, false), sp, s, true, 1000000);
    ASSERT_FALSE(d.want_on);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_FALSE(d.plant_supplement_demand);
    ASSERT_TRUE(std::string(d.reason) == "outside_window");
    PASS();
}

TEST(lighting_occupancy_clear_keeps_on_when_plant_demand_remains) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    evaluate_lighting(lighting_inputs(1000.0f, 10, true), sp, s, false, 120000);
    auto d = evaluate_lighting(lighting_inputs(1000.0f, 10, false), sp, s, true, 240000);
    ASSERT_TRUE(d.want_on);
    ASSERT_FALSE(d.occupancy_task_light_demand);
    ASSERT_TRUE(d.plant_supplement_demand);
    ASSERT_TRUE(std::string(d.reason) == "plant_hysteresis_hold");
    PASS();
}

TEST(lighting_occupancy_task_demand_respects_min_off_dwell) {
    // In-window (hour 12): occupancy demand present but the min-off dwell since
    // the last transition has not elapsed, so the light is held off.
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    s.last_transition_tick_ms = 100000;
    auto d = evaluate_lighting(lighting_inputs(1000.0f, 12, true), sp, s, false, 120000);
    ASSERT_FALSE(d.want_on);
    ASSERT_TRUE(d.occupancy_task_light_demand);
    ASSERT_TRUE(std::string(d.reason) == "min_off_hold");
    PASS();
}

// #1335 (lane F, 2026-11-06): a 10-min manual Off was overridden when the 07:00
// window opened. The hold keeps the circuit Off across the window-open edge
// until its deadline, then the schedule turns it on with no dwell delay.
TEST(lighting_manual_off_hold_spans_window_open_then_returns_to_schedule) {
    auto sp = lighting_setpoints();  // window 06:00-22:00, min_off 60 s
    auto s = initial_lighting_state();
    bool relay = false;
    uint32_t now = 1000000;
    auto in = lighting_inputs(1000.0f, 5);  // dark, before the window
    auto pre = evaluate_lighting_held(in, sp, s, relay, now, 5.0f, 0, false);
    ASSERT_FALSE(pre.want_on);
    ASSERT_TRUE(std::string(pre.reason) == "outside_window");

    const uint32_t until = manual_override_deadline_ms(now, 10);
    for (uint32_t t = now + 5000; manual_latch_active(until, t); t += 5000) {
        in.local_hour = (t - now) >= 180000 ? 6 : 5;  // the window opens 3 min in
        auto d = evaluate_lighting_held(in, sp, s, relay, t, 5.0f, until, false);
        ASSERT_FALSE(d.want_on);
        ASSERT_TRUE(std::string(d.reason) == "manual_hold_off");
        if (in.local_hour == 6) ASSERT_TRUE(d.in_window);
        relay = d.want_on;
    }
    auto after = evaluate_lighting_held(in, sp, s, relay, until, 5.0f, until, false);
    ASSERT_TRUE(after.want_on);
    ASSERT_TRUE(std::string(after.reason) == "plant_lux_low");
    PASS();
}

// A manual On holds through a window close and min-on dwell plays no part
// until the deadline; then the schedule turns it off.
TEST(lighting_manual_on_hold_spans_window_close_then_returns_to_schedule) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    bool relay = false;
    uint32_t now = 2000000;
    auto in = lighting_inputs(90000.0f, 21);  // bright: the schedule wants off
    const uint32_t until = manual_override_deadline_ms(now, 5);
    for (uint32_t t = now; manual_latch_active(until, t); t += 5000) {
        in.local_hour = (t - now) >= 60000 ? 22 : 21;
        auto d = evaluate_lighting_held(in, sp, s, relay, t, 5.0f, until, true);
        ASSERT_TRUE(d.want_on);
        ASSERT_TRUE(std::string(d.reason) == "manual_hold_on");
        relay = d.want_on;
    }
    // The relay went on at the first tick, more than min_on (120 s) ago.
    auto after = evaluate_lighting_held(in, sp, s, relay, until, 5.0f, until, true);
    ASSERT_FALSE(after.want_on);
    ASSERT_TRUE(std::string(after.reason) == "outside_window");
    // A released hold (deadline 0) is the plain schedule.
    auto plain = evaluate_lighting_held(in, sp, s, false, until + 5000, 5.0f, 0, true);
    ASSERT_FALSE(plain.want_on);
    PASS();
}

TEST(lighting_qualified_minutes_count_natural_or_switch_once) {
    auto sp = lighting_setpoints();
    auto s = initial_lighting_state();
    evaluate_lighting(lighting_inputs(45000.0f, 10), sp, s, true, 120000, 60.0f);
    ASSERT_TRUE(std::fabs(s.natural_qualified_s - 60.0f) < 0.001f);
    ASSERT_TRUE(std::fabs(s.switch_on_s - 60.0f) < 0.001f);
    ASSERT_TRUE(std::fabs(s.overlap_s - 60.0f) < 0.001f);
    ASSERT_TRUE(std::fabs(s.qualified_light_s - 60.0f) < 0.001f);
    PASS();
}

TEST(lighting_dli_increment_uses_indoor_or_tempest_fallback) {
    float indoor = lighting_dli_increment(10000.0f, 1000.0f, false, false, 3600.0f);
    float tempest = lighting_dli_increment(0.0f, 100000.0f, false, false, 3600.0f);

    ASSERT_TRUE(std::fabs(indoor - 0.666f) < 0.01f);
    ASSERT_TRUE(std::fabs(tempest - 1.066f) < 0.01f);
    PASS();
}

TEST(lighting_dli_increment_counts_supplemental_light_runtime) {
    float both = lighting_dli_increment(0.0f, 0.0f, true, true, 3600.0f);
    float main = lighting_dli_increment(0.0f, 0.0f, true, false, 3600.0f);
    float grow = lighting_dli_increment(0.0f, 0.0f, false, true, 3600.0f);

    ASSERT_TRUE(std::fabs(both - 0.800f) < 0.001f);
    ASSERT_TRUE(std::fabs((main + grow) - both) < 0.001f);
    PASS();
}

// #295: a circuit flagged out_of_service must not credit supplemental DLI even
// while its switch reads ON — the dead west grow circuit was self-deceivingly
// crediting 0.4515 mol/m²/h with dark fixtures.
TEST(lighting_dli_increment_out_of_service_suppresses_supplemental) {
    // Both circuits switch-ON but both flagged dead → zero supplemental DLI.
    float none = lighting_dli_increment(0.0f, 0.0f, true, true, 3600.0f, true, true);
    ASSERT_TRUE(std::fabs(none - 0.0f) < 1e-6f);

    // Only the GROW (west) circuit dead: MAIN still credits its 0.3485, GROW 0.
    float main_only = lighting_dli_increment(0.0f, 0.0f, true, true, 3600.0f, false, true);
    ASSERT_TRUE(std::fabs(main_only - 0.3485f) < 0.001f);

    // Only MAIN dead: GROW still credits its 0.4515.
    float grow_only = lighting_dli_increment(0.0f, 0.0f, true, true, 3600.0f, true, false);
    ASSERT_TRUE(std::fabs(grow_only - 0.4515f) < 0.001f);

    // Natural light is fixture-independent and still credits when a circuit is
    // out of service (indoor 10000 lux, no supplemental).
    float natural = lighting_dli_increment(10000.0f, 1000.0f, true, true, 3600.0f, true, true);
    ASSERT_TRUE(std::fabs(natural - 0.666f) < 0.01f);
    PASS();
}

TEST(lighting_dli_increment_is_elapsed_time_invariant) {
    // A jittery ~1 s loop must integrate exactly the same evidence as one
    // coarse interval covering the same elapsed time.  This closes the old
    // hard-coded 5 s credit on a ~1 s controller loop.
    float irregular = 0.0f;
    irregular += lighting_dli_increment(12500.0f, 80000.0f, true, false, 0.73f);
    irregular += lighting_dli_increment(12500.0f, 80000.0f, true, false, 1.41f);
    irregular += lighting_dli_increment(12500.0f, 80000.0f, true, false, 2.86f);
    float combined = lighting_dli_increment(12500.0f, 80000.0f, true, false, 5.0f);
    ASSERT_TRUE(std::fabs(irregular - combined) < 0.000001f);
    PASS();
}

TEST(elapsed_intervals_keep_raw_gap_while_controls_remain_capped) {
    auto elapsed = elapsed_intervals(13000U, 1000U);
    ASSERT_EQ(elapsed.raw_ms, 12000U);
    ASSERT_EQ(elapsed.control_ms, 5000U);

    float raw_dli = lighting_dli_increment(
        12500.0f, 80000.0f, true, false, elapsed.raw_ms / 1000.0f);
    float capped_dli = lighting_dli_increment(
        12500.0f, 80000.0f, true, false, elapsed.control_ms / 1000.0f);
    ASSERT_TRUE(raw_dli > capped_dli);
    PASS();
}

TEST(elapsed_intervals_preserve_jitter_partition_sum) {
    const uint32_t ticks[] = {1730U, 3140U, 6000U};
    uint32_t previous = 1000U;
    uint32_t raw_total = 0U;
    uint32_t control_total = 0U;
    for (uint32_t tick : ticks) {
        auto elapsed = elapsed_intervals(tick, previous);
        raw_total += elapsed.raw_ms;
        control_total += elapsed.control_ms;
        previous = tick;
    }
    ASSERT_EQ(raw_total, 5000U);
    ASSERT_EQ(control_total, 5000U);
    PASS();
}

TEST(elapsed_intervals_are_uint32_wrap_safe) {
    auto elapsed = elapsed_intervals(500U, UINT32_MAX - 1000U);
    ASSERT_EQ(elapsed.raw_ms, 1501U);
    // DLI preserves the real wrap interval; DLI-independent controls retain
    // the pre-#435 zero-on-wrap behavior and accrue no dwell/light minutes.
    ASSERT_EQ(elapsed.control_ms, 0U);
    PASS();
}

TEST(interior_dli_evidence_is_unavailable_without_valid_sensor) {
    auto evidence = interior_dli_evidence(79.0f);
    ASSERT_TRUE(std::isnan(evidence.value_mol_m2_day));
    ASSERT_FALSE(evidence.available);
    ASSERT_EQ(std::string(evidence.unavailable_reason), "summed_in_database_from_par_meter");
    ASSERT_EQ(
        std::string(evidence.provenance),
        "legacy_invalid_exterior_proxy_plus_fixture_estimate");
    ASSERT_EQ(std::string(evidence.validity_revision), "dli-validity-v1");
    ASSERT_EQ(std::string(evidence.valid_from), "2024-01-01T00:00:00Z");
    ASSERT_EQ(std::string(evidence.valid_to), "open");
    PASS();
}

// #295: an out_of_service circuit's switch-ON time must NOT accrue qualified
// light minutes (so a dark fixture cannot "meet" the photoperiod on paper).
// Natural lux above threshold still counts — it is real, fixture-independent.
TEST(lighting_out_of_service_suppresses_switch_qualified_minutes) {
    auto sp = lighting_setpoints();
    sp.out_of_service = true;
    auto s = initial_lighting_state();
    // Switch ON, but natural lux well BELOW threshold → only the (suppressed)
    // switch state could have counted. Expect zero qualified accrual.
    evaluate_lighting(lighting_inputs(1000.0f, 10), sp, s, true, 120000, 60.0f);
    ASSERT_TRUE(std::fabs(s.switch_on_s - 0.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(s.qualified_light_s - 0.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(s.overlap_s - 0.0f) < 1e-3f);

    // Natural lux above threshold still qualifies even while out of service.
    auto s2 = initial_lighting_state();
    evaluate_lighting(lighting_inputs(45000.0f, 10), sp, s2, true, 120000, 60.0f);
    ASSERT_TRUE(std::fabs(s2.natural_qualified_s - 60.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(s2.switch_on_s - 0.0f) < 1e-3f);  // switch still suppressed
    ASSERT_TRUE(std::fabs(s2.overlap_s - 0.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(s2.qualified_light_s - 60.0f) < 1e-3f);  // natural-only
    PASS();
}

// #295: the out_of_service flag is surfaced on the decision for auditing, and a
// dead circuit's switch-ON no longer reports a plant supplement being delivered
// past target (its minutes never accrue, so demand persists honestly).
TEST(lighting_decision_surfaces_out_of_service) {
    auto sp = lighting_setpoints();
    sp.out_of_service = true;
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(lighting_inputs(30000.0f, 10), sp, s, true, 120000, 60.0f);
    ASSERT_TRUE(d.out_of_service);
    ASSERT_TRUE(std::fabs(d.qualified_light_minutes - 0.0f) < 1e-3f);
    PASS();
}

// #295: solar-phasing. With solar_phasing ON and on-chip sunrise/sunset wired,
// the window tracks the solar minutes, not the static start_hour/cutoff_hour.
// Sunrise 06:00 (360) .. sunset 20:00 (1200): hour 10 (600min) is inside;
// hour 22 (1320min) is outside even though the legacy [6,22) clock window would
// also exclude it — we pin a case the clock window would DISAGREE on below.
TEST(lighting_solar_phasing_window_tracks_solar_minutes) {
    auto sp = lighting_setpoints();
    sp.solar_phasing = true;
    sp.sunrise_offset_min = 0;
    sp.sunset_offset_min = 0;
    // start_hour/cutoff_hour deliberately set to a NARROW clock window [9,11)
    // that DISAGREES with the solar window so we prove the solar path is used.
    sp.start_hour = 9;
    sp.cutoff_hour = 11;

    LightingInputs in{};
    in.lux = 1000.0f;                // below threshold → plant demand if in window
    in.lux_known = true;
    in.occupied = false;
    in.sunrise_min = 360;            // 06:00
    in.sunset_min = 1200;            // 20:00
    // Hour 18 (1080min): OUTSIDE the [9,11) clock window but INSIDE the solar
    // [360,1200) window → solar phasing must report in_window + plant demand.
    in.local_hour = 18;
    in.local_minute = 0;
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(in, sp, s, false, 120000, 60.0f);
    ASSERT_TRUE(d.in_window);
    ASSERT_TRUE(d.plant_supplement_demand);

    // Hour 22 (1320min): OUTSIDE the solar [360,1200) window → not in window.
    in.local_hour = 22;
    auto s2 = initial_lighting_state();
    auto d2 = evaluate_lighting(in, sp, s2, false, 120000, 60.0f);
    ASSERT_FALSE(d2.in_window);
    ASSERT_TRUE(std::string(d2.reason) == "outside_window");
    PASS();
}

// #295: backward-safe fallback. solar_phasing ON but the caller left the solar
// minute fields zero (unwired) → the window falls back EXACTLY to the legacy
// integer-hour window. Hour 23 is outside [6,22) and must NOT light.
TEST(lighting_solar_phasing_falls_back_to_fixed_hours_when_unwired) {
    auto sp = lighting_setpoints();   // [6,22) clock window
    sp.solar_phasing = true;          // requested, but...
    LightingInputs in{};
    in.lux = 1000.0f;
    in.lux_known = true;
    in.occupied = false;
    in.sunrise_min = 0;               // ...solar fields UNWIRED (zero)
    in.sunset_min = 0;
    in.local_hour = 23;               // outside the legacy [6,22)
    in.local_minute = 0;
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(in, sp, s, false, 120000, 60.0f);
    ASSERT_FALSE(d.in_window);
    ASSERT_TRUE(std::string(d.reason) == "outside_window");

    // And a fixed-hour in-window hour (10) still lights → fallback is the legacy
    // path, not a degenerate always-off.
    in.local_hour = 10;
    auto s2 = initial_lighting_state();
    auto d2 = evaluate_lighting(in, sp, s2, false, 120000, 60.0f);
    ASSERT_TRUE(d2.in_window);
    ASSERT_TRUE(d2.plant_supplement_demand);
    PASS();
}

// #295: solar phasing OFF (default) must be byte-identical to the legacy
// integer-hour window even when solar minute fields ARE present — the flag, not
// the field presence, switches behavior. Vanda dark-block safety depends on
// this not silently changing the window for existing deployments.
TEST(lighting_solar_phasing_off_ignores_solar_fields) {
    auto sp = lighting_setpoints();   // [6,22), solar_phasing default false
    LightingInputs in{};
    in.lux = 1000.0f;
    in.lux_known = true;
    in.occupied = false;
    in.sunrise_min = 360;             // present but must be IGNORED
    in.sunset_min = 1200;
    in.local_hour = 23;               // outside legacy [6,22)
    in.local_minute = 0;
    auto s = initial_lighting_state();
    auto d = evaluate_lighting(in, sp, s, false, 120000, 60.0f);
    ASSERT_FALSE(d.in_window);
    ASSERT_TRUE(std::string(d.reason) == "outside_window");
    PASS();
}

// ── The light the lamps go by (#2369) ─────────────────────────────────────

constexpr int SUNRISE = 440, SUNSET = 998;  // December 22: 7:20 and 16:38

static LampLightInputs light_inputs(float house_umol, float roof_lux = NAN, uint32_t roof_age_s = 0,
                                    int now_minute = 720) {
    return {
        .house_umol = house_umol,
        .roof_lux = roof_lux,
        .roof_age_s = roof_age_s,
        .roof_max_age_s = 600,
        .now_minute = now_minute,
        .sunrise_min = SUNRISE,
        .sunset_min = SUNSET
    };
}

static bool near(float a, float b, float tolerance) { return std::fabs(a - b) <= tolerance; }

TEST(lamp_light_is_the_meter_in_the_house_as_lux_on_the_roof) {
    using Pairs = std::vector<std::pair<float, float>>;
    for (const auto& [umol, lux] : Pairs{{0.0f, 0.0f}, {175.0f, 40000.0f}, {210.0f, 48000.0f}, {2500.0f, 571428.6f}}) {
        HouseLight house;
        // The station says something else, and that does not matter.
        const LampLight light = lamp_light(light_inputs(umol, 25000.0f), house, 1.0f);
        ASSERT_TRUE(light.source == LampLightSource::kHouse);
        ASSERT_TRUE(near(light.lux, lux, 0.1f));
    }
    ASSERT_TRUE(std::string(lamp_light_source_name(LampLightSource::kHouse)) == "house");
    ASSERT_TRUE(std::string(lamp_light_source_name(LampLightSource::kRoof)) == "roof");
    ASSERT_TRUE(std::string(lamp_light_source_name(LampLightSource::kClock)) == "clock");
    PASS();
}

TEST(lamp_light_is_a_running_average_of_half_an_hour) {
    // A step from 0 to 300: 63.2 % of it after 30 minutes, 86.5 % after an hour, however long a pass takes.
    for (const float dt_s : {1.0f, 5.0f}) {
        HouseLight house;
        lamp_light(light_inputs(0.0f), house, dt_s);
        for (float t = 0.0f; t < 1800.0f; t += dt_s) lamp_light(light_inputs(300.0f), house, dt_s);
        ASSERT_TRUE(near(house.average_umol, 189.6f, 0.5f));
        for (float t = 0.0f; t < 1800.0f; t += dt_s) lamp_light(light_inputs(300.0f), house, dt_s);
        ASSERT_TRUE(near(house.average_umol, 259.4f, 0.5f));
    }
    // The pass in which millis() wraps has no length: nothing moves.
    HouseLight house;
    lamp_light(light_inputs(100.0f), house, 1.0f);
    lamp_light(light_inputs(300.0f), house, 0.0f);
    ASSERT_EQ(house.average_umol, 100.0f);
    PASS();
}

TEST(lamp_light_goes_from_the_house_to_the_roof_to_the_clock) {
    // No reading is NAN, below 0 or above the 2,500 that the meter measures.
    for (const float no_reading : {NAN, -1.0f, 2501.0f, 65535.0f, INFINITY, -INFINITY}) {
        HouseLight house;
        LampLight light = lamp_light(light_inputs(no_reading, 25000.0f, 600), house, 1.0f);
        ASSERT_TRUE(light.source == LampLightSource::kRoof);
        ASSERT_EQ(light.lux, 25000.0f);
        using Roof = std::vector<std::pair<float, uint32_t>>;
        for (const auto& [roof_lux, age_s] : Roof{{25000.0f, 601}, {25000.0f, UINT32_MAX}, {NAN, 0}, {INFINITY, 0}}) {
            light = lamp_light(light_inputs(no_reading, roof_lux, age_s), house, 1.0f);
            ASSERT_TRUE(light.source == LampLightSource::kClock);
            ASSERT_EQ(light.lux, 0.0f);
        }
        // The first reading counts at once and in full.
        light = lamp_light(light_inputs(210.0f, 25000.0f), house, 1.0f);
        ASSERT_TRUE(light.source == LampLightSource::kHouse);
        ASSERT_TRUE(near(light.lux, 48000.0f, 0.1f));
    }
    PASS();
}

TEST(lamp_light_begins_anew_after_a_silence) {
    HouseLight house;
    lamp_light(light_inputs(300.0f), house, 1.0f);
    lamp_light(light_inputs(NAN), house, 1.0f);
    lamp_light(light_inputs(20.0f), house, 1.0f);
    ASSERT_EQ(house.average_umol, 20.0f);
    PASS();
}

TEST(lamp_light_leaves_the_meter_when_it_sees_light_after_dark) {
    const auto counts = [](HouseLight& house, float umol, int minute) {
        return lamp_light(light_inputs(umol, 25000.0f, 0, minute), house, 1.0f).source == LampLightSource::kHouse;
    };
    // Dark is from half an hour after sunset to half an hour before sunrise. By day any light is the sun's.
    using Times = std::vector<std::pair<int, bool>>;
    for (const auto& [minute, dark] : Times{{0, true}, {SUNRISE - 31, true}, {SUNRISE - 30, false}, {720, false},
                                            {SUNSET + 29, false}, {SUNSET + 30, true}, {1439, true}}) {
        HouseLight house;
        ASSERT_TRUE(counts(house, 12.0f, minute));
        ASSERT_EQ(counts(house, 13.0f, minute), !dark);
    }
    // One reading above 12 is enough, although the average is still low, for the rest of the night and the next day.
    HouseLight house;
    ASSERT_TRUE(counts(house, 0.0f, SUNSET + 30));
    ASSERT_FALSE(counts(house, 60.0f, SUNSET + 31));
    for (const int minute : {SUNSET + 32, 1439, 0, SUNRISE - 31, SUNRISE, 720, SUNSET + 29}) {
        ASSERT_FALSE(counts(house, 0.0f, minute));
    }
    // The first reading of a later night decides anew, and so does each one after it.
    ASSERT_TRUE(counts(house, 1.0f, SUNSET + 30));
    ASSERT_TRUE(counts(house, 300.0f, 720));
    ASSERT_FALSE(counts(house, 13.0f, SUNSET + 30));
    ASSERT_FALSE(counts(house, 0.0f, SUNSET + 31));
    PASS();
}

TEST(lamp_light_keeps_its_verdict_through_a_night_without_a_reading) {
    for (const float last_night : {1.0f, 60.0f}) {
        HouseLight house;
        const auto counts = [&house](float umol, int minute) {
            return lamp_light(light_inputs(umol, 25000.0f, 0, minute), house, 1.0f).source == LampLightSource::kHouse;
        };
        counts(last_night, 1439);
        counts(100.0f, 720);
        for (const int minute : {SUNSET + 30, 1439, 0, SUNRISE - 31}) ASSERT_FALSE(counts(NAN, minute));
        ASSERT_EQ(counts(100.0f, 720), last_night == 1.0f);
        // Silent only at dusk: the first reading that comes decides.
        counts(NAN, SUNSET + 30);
        ASSERT_TRUE(counts(1.0f, 1439));
    }
    PASS();
}

// The two lamp circuits with both light meters, one pass a second as in controls.yaml, on December 22 and with the
// settings of that month: on below 40,000 lux, off at 48,000; the main lamps from 7 to 20 h, the shelf lamps to 22 h.
struct LampHouse {
    std::function<float(int)> sun = [](int) { return 0.0f; };  // at the meter in the house, by the minute of the day
    float lamps_umol = 0.0f;                                   // what the main lamps add there
    float roof_lux = NAN;                                      // the station's last value
    uint32_t roof_age_s = 0;
    bool occupied = false;
    int second = 0;                                            // of the day
    uint32_t now_ms = 1000;
    HouseLight house;
    LightingState state[2] = {initial_lighting_state(), initial_lighting_state()};
    bool lamp[2] = {false, false};                             // the main lamps, the shelf lamps
    LampLight light{};
    std::string reason[2];
    int switches = 0;                                          // of the main lamps

    void restart() {
        house = HouseLight{};
        state[0] = state[1] = initial_lighting_state();
        now_ms = 1000;
    }
    // Runs until the clock shows this time, today or tomorrow, and counts the switches on the way.
    void until(int hour, int minute = 0) {
        switches = 0;
        do {
            const int now_minute = second / 60;
            const float umol = sun(now_minute) + (lamp[0] ? lamps_umol : 0.0f);
            light = lamp_light(light_inputs(umol, roof_lux, roof_age_s, now_minute), house, 1.0f);
            const LightingInputs in =
                lighting_inputs(light.lux, now_minute / 60, occupied, light.source != LampLightSource::kClock);
            for (int circuit = 0; circuit < 2; ++circuit) {
                LightingSetpoints sp = lighting_setpoints();
                sp.target_light_minutes = circuit == 0 ? 780 : 900;
                sp.start_hour = 7;
                sp.cutoff_hour = circuit == 0 ? 20 : 22;
                sp.occupancy_any_hour = circuit == 0;
                const auto dec = evaluate_lighting(in, sp, state[circuit], lamp[circuit], now_ms, 1.0f);
                if (circuit == 0 && dec.want_on != lamp[0]) ++switches;
                lamp[circuit] = dec.want_on;
                reason[circuit] = dec.reason;
            }
            now_ms += 1000;
            second = (second + 1) % 86400;
        } while (second != (hour * 60 + minute) * 60);
    }
    bool both(bool on) const { return lamp[0] == on && lamp[1] == on; }
    bool by(LampLightSource source) const { return light.source == source; }
};

static float clear_winter_sun(int minute) {
    if (minute < SUNRISE || minute > SUNSET) return 0.0f;
    return 420.0f * std::sin(3.14159f * (minute - SUNRISE) / (SUNSET - SUNRISE));
}

static std::function<float(int)> steady_sun(float umol) {
    return [umol](int minute) { return minute < SUNRISE || minute > SUNSET ? 0.0f : umol; };
}

TEST(lamps_on_a_clear_day_go_off_once_and_on_once) {
    LampHouse h;
    h.sun = clear_winter_sun;
    h.until(7);
    ASSERT_TRUE(h.both(false));
    h.until(9);
    ASSERT_TRUE(h.both(true));
    h.until(9, 45);
    ASSERT_TRUE(h.both(false));
    h.until(15, 30);
    ASSERT_TRUE(h.both(false));
    ASSERT_EQ(h.switches, 0);
    h.until(16, 15);
    ASSERT_TRUE(h.both(true));
    h.until(20);
    ASSERT_EQ(h.switches, 0);
    ASSERT_TRUE(h.both(true));
    h.until(20, 1);
    ASSERT_TRUE(!h.lamp[0] && h.lamp[1]);
    h.until(22);
    ASSERT_TRUE(h.lamp[1]);
    h.until(22, 1);
    ASSERT_TRUE(h.both(false));
    h.until(7);
    ASSERT_EQ(h.switches, 0);
    ASSERT_TRUE(h.both(false));
    h.until(7, 1);
    ASSERT_TRUE(h.both(true));
    PASS();
}

TEST(lamps_do_not_follow_each_shadow) {
    // Four minutes of shadow, four of sun, all day: 60 is far below one limit and 320 far above the other.
    const auto shadows = [](int minute) { return minute / 4 % 2 ? 320.0f : 60.0f; };
    LampHouse grey;
    grey.until(9);
    grey.sun = shadows;
    grey.until(16);
    ASSERT_TRUE(grey.both(true));
    ASSERT_EQ(grey.switches, 0);
    LampHouse sunny;
    sunny.sun = steady_sun(300.0f);
    sunny.until(9);
    sunny.sun = shadows;
    sunny.until(16);
    ASSERT_TRUE(sunny.both(false));
    ASSERT_EQ(sunny.switches, 0);
    PASS();
}

TEST(lamps_go_by_the_roof_while_the_meter_is_silent) {
    LampHouse h;
    h.sun = steady_sun(300.0f);
    h.roof_lux = 30000.0f;
    h.until(12);
    ASSERT_TRUE(h.both(false));
    h.sun = [](int) { return NAN; };
    h.until(12, 1);
    ASSERT_TRUE(h.by(LampLightSource::kRoof));
    ASSERT_TRUE(h.both(true));
    h.roof_lux = 60000.0f;
    h.until(12, 10);
    ASSERT_TRUE(h.both(false));
    // The meter is back, and counts from its first reading.
    h.sun = steady_sun(100.0f);
    h.until(12, 11);
    ASSERT_TRUE(h.by(LampLightSource::kHouse));
    ASSERT_TRUE(h.both(true));
    PASS();
}

TEST(lamps_do_not_need_the_roof_while_the_meter_reads) {
    // The station falls silent at a sunny noon. The lamps of the old rule kept that sun for ever.
    LampHouse h;
    h.sun = clear_winter_sun;
    h.roof_lux = 90000.0f;
    h.until(12);
    h.roof_age_s = UINT32_MAX;
    h.until(15);
    ASSERT_TRUE(h.both(false));
    h.until(17);
    ASSERT_TRUE(h.by(LampLightSource::kHouse));
    ASSERT_TRUE(h.both(true));
    PASS();
}

TEST(lamps_go_by_the_clock_while_both_meters_are_silent) {
    LampHouse h;
    h.sun = [](int) { return NAN; };
    h.roof_lux = 90000.0f;  // of a sunny noon, long ago
    h.roof_age_s = UINT32_MAX;
    h.until(7);
    ASSERT_TRUE(h.both(false));
    h.until(7, 1);
    ASSERT_TRUE(h.by(LampLightSource::kClock));
    ASSERT_TRUE(h.both(true));
    h.until(20);
    ASSERT_TRUE(h.both(true));
    ASSERT_EQ(h.switches, 0);
    // In the dark a person gets no light from an unknown reading.
    h.occupied = true;
    h.until(23);
    ASSERT_TRUE(h.both(false));
    PASS();
}

TEST(lamps_after_a_restart_at_noon_know_the_sun_from_the_first_reading) {
    LampHouse h;
    h.sun = steady_sun(300.0f);
    h.until(12);
    h.restart();
    h.until(12, 30);
    ASSERT_TRUE(h.both(false));
    ASSERT_EQ(h.switches, 0);
    PASS();
}

TEST(lamps_after_a_restart_at_night_stay_as_they_are) {
    LampHouse h;
    h.lamps_umol = 1.0f;
    h.until(19);
    h.restart();
    h.until(19, 30);
    ASSERT_TRUE(h.both(true));
    ASSERT_EQ(h.switches, 0);
    h.until(23);
    h.restart();
    h.until(3);
    ASSERT_TRUE(h.both(false));
    ASSERT_EQ(h.switches, 0);
    PASS();
}

TEST(lamps_burn_all_day_while_the_meter_is_stuck_at_zero) {
    LampHouse h;
    h.roof_lux = 90000.0f;
    h.until(7, 1);
    h.until(20);
    ASSERT_TRUE(h.both(true));
    ASSERT_EQ(h.switches, 0);
    PASS();
}

TEST(lamps_leave_a_meter_that_is_stuck_high_half_an_hour_after_sunset) {
    LampHouse h;
    h.until(10);
    h.sun = [](int) { return 400.0f; };
    h.roof_lux = 5000.0f;
    h.until(17, 8);
    ASSERT_TRUE(h.both(false));
    h.until(17, 9);
    ASSERT_TRUE(h.by(LampLightSource::kRoof));
    ASSERT_TRUE(h.both(true));
    // The next day is the roof's, also after a night in which the meter still shows 400.
    h.until(7, 1);
    h.until(20);
    ASSERT_TRUE(h.by(LampLightSource::kRoof));
    ASSERT_TRUE(h.both(true));
    ASSERT_EQ(h.switches, 0);
    // The meter is mended. The next evening shows it.
    h.sun = clear_winter_sun;
    h.until(17, 8);
    ASSERT_TRUE(h.by(LampLightSource::kRoof));
    h.until(17, 9);
    ASSERT_TRUE(h.by(LampLightSource::kHouse));
    PASS();
}

TEST(lamps_that_shine_on_the_meter_do_not_switch_themselves) {
    // As measured, they give the meter 1. Even 34 more than the sun's 175 reach no limit.
    for (const float lamps : {1.0f, 34.0f}) {
        LampHouse h;
        h.lamps_umol = lamps;
        h.sun = steady_sun(175.0f);
        h.until(7, 1);
        h.until(20);
        ASSERT_TRUE(h.lamp[0]);
        ASSERT_EQ(h.switches, 0);
    }
    // Somebody hangs the meter under a lamp: 60 more. With the sun at 160 the lamps now switch themselves, slowly.
    LampHouse h;
    h.lamps_umol = 60.0f;
    h.sun = steady_sun(160.0f);
    h.roof_lux = 30000.0f;
    h.until(9);
    h.until(16);
    ASSERT_TRUE(h.switches >= 2 && h.switches <= 12);
    // The first evening shows it, and from then on they go by the roof.
    h.until(17, 9);
    ASSERT_TRUE(h.by(LampLightSource::kRoof));
    h.until(7, 1);
    h.until(20);
    ASSERT_TRUE(h.by(LampLightSource::kRoof));
    ASSERT_TRUE(h.lamp[0]);
    ASSERT_EQ(h.switches, 0);
    PASS();
}

TEST(lamps_for_a_person_go_by_the_same_light) {
    LampHouse h;
    h.occupied = true;
    h.sun = steady_sun(300.0f);
    h.roof_lux = 1000.0f;
    h.until(12);
    ASSERT_TRUE(h.both(false));
    ASSERT_TRUE(h.reason[0] == "lux_sufficient");
    h.sun = steady_sun(100.0f);
    h.until(15);
    ASSERT_TRUE(h.both(true));
    ASSERT_TRUE(h.reason[0] == "occupancy_hysteresis_hold");
    // In the dark hours the main lamps light for a person, the shelf lamps do not.
    h.until(23);
    ASSERT_TRUE(h.lamp[0] && !h.lamp[1]);
    h.occupied = false;
    h.until(23, 3);
    ASSERT_TRUE(h.both(false));
    PASS();
}

// One lamp of the controller in small. The switch shows what was asked, as the real one does; the lamp follows only a
// call that Home Assistant takes. Each pass is one second.
struct LampRig {
    HomeAssistantLink link{};
    LampCommand command{};
    bool switch_on = false;   // at the start: the restored state
    bool lamp_on = false;
    uint32_t connection = 0;  // 0 = Home Assistant is away
    bool syncing = false;
    bool held = false;        // a manual hold runs
    uint32_t now = 8000;
    int calls = 0;

    void run(int passes, bool want_on) {
        for (; passes > 0; --passes, now += 1000) {
            const bool ready = home_assistant_ready(link, connection, syncing, now);
            if (!lamp_command_due(command, want_on, switch_on, ready, held)) continue;
            ++calls;
            switch_on = want_on;
            if (connection != 0 && !syncing) lamp_on = want_on;
        }
    }
    // Home Assistant connects and reads the entities for three passes.
    void connect(uint32_t id, bool want_on) {
        connection = id;
        syncing = true;
        run(3, want_on);
        syncing = false;
    }
};

// #2121 item 7: a restored switch that already shows what the decision asks gives no change, so the lamp was never told.
TEST(lamp_follows_the_decision_in_the_first_pass_after_a_start) {
    for (const bool dark : {true, false}) {
        auto state = initial_lighting_state();
        const auto dec = evaluate_lighting_held(lighting_inputs(dark ? 1000.0f : 90000.0f), lighting_setpoints(), state,
                                                dark, 120000, 1.0f, 0, false);
        ASSERT_EQ(dec.want_on, dark);
        LampCommand lamp{};
        // The restored switch shows the decision already, and Home Assistant is ready.
        ASSERT_TRUE(lamp_command_due(lamp, dec.want_on, dec.want_on, true, false));
        ASSERT_FALSE(lamp_command_due(lamp, dec.want_on, dec.want_on, true, false));  // once
    }
    PASS();
}

TEST(lamp_command_of_a_start_goes_out_once_when_home_assistant_is_ready) {
    LampRig rig;
    rig.switch_on = true;  // restored; the lamp is off
    rig.run(40, true);     // the network and Home Assistant are not there yet
    rig.connect(7, true);
    rig.run(29, true);
    ASSERT_EQ(rig.calls, 0);
    rig.run(1, true);  // 30 s after the first exchange
    ASSERT_EQ(rig.calls, 1);
    ASSERT_TRUE(rig.lamp_on);
    rig.run(3600, true);
    rig.connection = 0;
    rig.run(120, true);
    rig.connect(8, true);
    rig.run(3600, true);
    ASSERT_EQ(rig.calls, 1);  // neither again nor after a reconnect
    PASS();
}

TEST(lamp_change_goes_out_at_once_and_does_not_replace_the_command_of_a_start) {
    LampRig rig;
    rig.switch_on = true;
    rig.lamp_on = true;
    rig.run(10, true);
    rig.run(1, false);  // the decision changes while Home Assistant is away: the call is lost
    ASSERT_EQ(rig.calls, 1);
    ASSERT_TRUE(rig.lamp_on);
    rig.connect(7, false);
    rig.run(30, false);
    ASSERT_EQ(rig.calls, 2);
    ASSERT_FALSE(rig.lamp_on);
    rig.run(600, false);
    rig.run(1, true);  // a change on a ready connection: one call, in the same pass
    ASSERT_EQ(rig.calls, 3);
    ASSERT_TRUE(rig.lamp_on);
    rig.run(600, true);
    ASSERT_EQ(rig.calls, 3);
    PASS();
}

// A rig an hour after its start: the lamp is on and Home Assistant has been there all the time.
static LampRig running_lamp_rig() {
    LampRig rig;
    rig.connect(7, true);
    rig.run(3600, true);
    rig.calls = 0;
    return rig;
}

// #2190: on 17 November and 7 December the command "off" was lost with the connection, and the lamps stayed on for hours.
TEST(lamp_command_without_home_assistant_is_repeated_once_when_it_returns) {
    LampRig rig = running_lamp_rig();
    rig.connection = 0;
    rig.run(20, true);
    rig.run(100, false);
    ASSERT_EQ(rig.calls, 1);
    ASSERT_TRUE(rig.lamp_on);  // lost
    rig.connect(8, false);
    rig.run(29, false);
    ASSERT_EQ(rig.calls, 1);
    rig.run(1, false);
    ASSERT_EQ(rig.calls, 2);
    ASSERT_FALSE(rig.lamp_on);
    rig.run(3600, false);
    rig.connection = 0;
    rig.run(60, false);
    rig.connect(9, false);
    rig.run(3600, false);
    ASSERT_EQ(rig.calls, 2);  // neither again nor after the next reconnect
    PASS();
}

TEST(lamp_command_is_not_repeated_during_a_manual_hold) {
    LampRig rig = running_lamp_rig();
    rig.connection = 0;
    rig.run(20, false);  // lost
    rig.held = true;
    rig.connect(8, false);
    rig.run(600, false);
    rig.held = false;  // the hold ends and the decision stays
    rig.run(600, false);
    ASSERT_EQ(rig.calls, 1);
    rig.run(1, true);  // the next change goes out as ever
    ASSERT_EQ(rig.calls, 2);
    ASSERT_TRUE(rig.lamp_on);
    PASS();
}

TEST(newer_lamp_command_replaces_the_lost_one) {
    LampRig rig = running_lamp_rig();
    rig.connection = 0;
    rig.run(20, false);
    rig.run(20, true);  // newer, and lost too
    rig.connect(8, true);
    rig.run(600, true);
    ASSERT_EQ(rig.calls, 3);
    ASSERT_TRUE(rig.lamp_on);
    // The decision changes in the pass in which the repeat would go out: one call, and it is the newer one.
    rig.connection = 0;
    rig.run(20, false);
    rig.connect(9, false);
    rig.run(29, false);
    rig.run(600, true);
    ASSERT_EQ(rig.calls, 5);
    ASSERT_TRUE(rig.lamp_on);
    PASS();
}

TEST(home_assistant_is_ready_30_s_after_the_first_exchange_of_each_connection) {
    HomeAssistantLink link{};
    ASSERT_FALSE(home_assistant_ready(link, 0, false, 500000));  // away since the start
    ASSERT_FALSE(home_assistant_ready(link, 7, false, 501000));  // connected
    ASSERT_FALSE(home_assistant_ready(link, 7, true, 505000));   // reads the entities
    ASSERT_FALSE(home_assistant_ready(link, 7, false, 534999));
    ASSERT_TRUE(home_assistant_ready(link, 7, false, 535000));
    ASSERT_FALSE(home_assistant_ready(link, 9, false, 536000));  // a new connection starts again
    ASSERT_TRUE(home_assistant_ready(link, 9, false, 566000));
    ASSERT_FALSE(home_assistant_ready(link, 0, false, 567000));
    // Across the wrap of millis().
    ASSERT_FALSE(home_assistant_ready(link, 10, false, UINT32_MAX - 9999u));
    ASSERT_FALSE(home_assistant_ready(link, 10, false, 19999u));
    ASSERT_TRUE(home_assistant_ready(link, 10, false, 20000u));
    PASS();
}

TEST(home_assistant_is_known_by_the_name_it_announces) {
    ASSERT_TRUE(is_home_assistant_client("Home Assistant 2026.12.1"));
    for (const char* other : {"verdify-ingestor", "verdify-tool", "aioesphomeapi", "ESPHome Logs 2026.11.1", ""}) {
        ASSERT_FALSE(is_home_assistant_client(other));
    }
    ASSERT_FALSE(is_home_assistant_client(nullptr));
    PASS();
}

// Cross-implementation band-curve ALIGNMENT guard. The harmonic band math lives
// in THREE places kept in sync by hand: this firmware band_value_at_phase, the
// ingestor's solar.py band_value_at_phase, and the DB's fn_crop_band_value. These
// golden values are the SAME ones the Python suite asserts
// (tests/test_solar_band_anchors.py uses the house temp_target anchors
// {66,84,73,64}); the live device==DB equality is verified separately. If the
// firmware curve ever drifts from the canonical harmonic — or the Python golden
// changes without this one — one of the two suites fails. This is what keeps the
// end-to-end band aligned.
TEST(band_value_at_phase_matches_canonical_harmonic_goldens) {
    const BandAnchors a {66.0f, 84.0f, 73.0f, 64.0f};
    // Anchors are passed through exactly at sr/sm/ss/mid (phase 0/1/2/3).
    ASSERT_TRUE(std::fabs(band_value_at_phase(a, 0.0f) - 66.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(band_value_at_phase(a, 1.0f) - 84.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(band_value_at_phase(a, 2.0f) - 73.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(band_value_at_phase(a, 3.0f) - 64.0f) < 1e-3f);
    // Harmonic interpolant between sr and sm — the Python suite's golden.
    ASSERT_TRUE(std::fabs(band_value_at_phase(a, 0.5f) - 76.3462f) < 1e-3f);
    // Periodic: phase 4.0 wraps to phase 0.0.
    ASSERT_TRUE(std::fabs(band_value_at_phase(a, 4.0f) - band_value_at_phase(a, 0.0f)) < 1e-3f);
    // Smooth (not the old cosine-ease): nonzero slope THROUGH an anchor — the
    // property that killed the lumpy plateaus.
    const float eps = 1e-3f;
    const float slope = band_value_at_phase(a, 1.0f + eps) - band_value_at_phase(a, 1.0f - eps);
    ASSERT_TRUE(std::fabs(slope) > 1e-5f);
    PASS();
}

// solar_phase must be C1-smooth (no slope kink) at sunrise/sunset. The old
// piecewise-LINEAR phase jumped ~1.6x in slope where the day rate (SR->SS over
// ~15 h) met the night rate (SS->SR over ~9 h), corner-ing the high-amplitude
// temp band. The Hermite phase must pass the anchors exactly AND join smoothly.
// Same math as ingestor solar.py + DB fn_solar_phase (end-to-end alignment).
TEST(solar_phase_c1_smooth_and_hits_anchors) {
    SolarTimes st;
    st.sunrise_min = 330;     // 05:30
    st.solar_noon_min = 780;  // 13:00
    st.sunset_min = 1230;     // 20:30  (15 h day, 9 h night)
    // Exact anchor pass-through at SR/SM/SS (phase 0/1/2).
    ASSERT_TRUE(std::fabs(solar_phase(330, st) - 0.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(solar_phase(780, st) - 1.0f) < 1e-3f);
    ASSERT_TRUE(std::fabs(solar_phase(1230, st) - 2.0f) < 1e-3f);
    // Slope continuity across sunset (phase 2): the per-5-min slope just before
    // and just after must agree closely (old design differed by ~67%).
    const float before = solar_phase(1230, st) - solar_phase(1225, st);
    const float after  = solar_phase(1235, st) - solar_phase(1230, st);
    ASSERT_TRUE(before > 0.0f && after > 0.0f);                       // monotone up
    ASSERT_TRUE(std::fabs(after - before) < 0.20f * before);          // <20% join (was ~67%)
    // Monotone across the join overall.
    ASSERT_TRUE(solar_phase(1235, st) > solar_phase(1225, st));
    PASS();
}

// ═══════════════════════════════════════════════════════════════

static RelayOutputs relays_off() { return RelayOutputs{false, false, false, false, false, false}; }
// {fans, vent_closed, fog, fog_held, fans_ended, fog_ended}
static ManualOverrides manual(bool fans, bool vent_closed, bool fog, bool fog_held = false) {
    return ManualOverrides{fans, vent_closed, fog, fog_held, false, false};
}

TEST(manual_fans_forces_both_fans_and_opens_vent) {
    RelayOutputs out = relays_off();
    ManualForce f = apply_manual_overrides(out, manual(true, false, false), IDLE);
    ASSERT_TRUE(out.fan1 && out.fan2);
    ASSERT_TRUE(out.vent);
    ASSERT_TRUE(f.fans && f.vent_open);
    ASSERT_FALSE(f.fog);
    PASS();
}

TEST(manual_fogger_forces_fogger_only) {
    RelayOutputs out = relays_off();
    ManualForce f = apply_manual_overrides(out, manual(false, false, true), IDLE);
    ASSERT_TRUE(out.fog && f.fog);
    ASSERT_FALSE(out.fan1 || out.fan2 || out.vent);   // fogger ONLY (R1/R2 fix)
    ASSERT_FALSE(f.fans || f.vent_open);
    PASS();
}

TEST(manual_fogger_held_asks_but_does_not_fog) {
    RelayOutputs out = relays_off();
    ManualForce f = apply_manual_overrides(out, manual(false, false, true, /*fog_held=*/true), IDLE);
    ASSERT_FALSE(out.fog);   // SAF-5, a drip or SAF-4 holds it
    ASSERT_TRUE(f.fog);      // still the engine's demand: a drip yields to a press
    PASS();
}

TEST(manual_fans_vent_closed_runs_fans_with_vent_closed) {
    RelayOutputs out = relays_off();
    out.vent = true;                                   // pretend climate wanted the vent open
    ManualForce f = apply_manual_overrides(out, manual(true, true, false), IDLE);
    ASSERT_TRUE(out.fan1 && out.fan2);    // fans ON
    ASSERT_FALSE(out.vent);               // vent CLOSED — the winter house-air pull
    ASSERT_TRUE(f.fans);
    ASSERT_FALSE(f.vent_open);            // vent is NOT force-opened with the vent closed
    PASS();
}

TEST(manual_runs_are_effective_without_an_indoor_reading) {
    RelayOutputs out = relays_off();
    ManualForce f = apply_manual_overrides(out, manual(true, false, true), SENSOR_FAULT);
    ASSERT_TRUE(out.fan1 && out.fan2 && out.vent && out.fog);
    ASSERT_TRUE(f.fans && f.fog && f.vent_open);
    PASS();
}

TEST(manual_overrides_never_fight_safety_rails) {
    // Every latch set; at both protection limits the relay table is untouched and no
    // force is asserted (a fan press must not throw the vent open and dump heat at 40 F).
    // The latches are also cleared there (X4: test_climate_law.cpp).
    for (Mode m : {SAFETY_COOL, SAFETY_HEAT}) {
        RelayOutputs out = {true, true, false, false, false, false};  // heaters on
        const RelayOutputs before = out;
        ManualForce f = apply_manual_overrides(out, manual(true, true, true), m);
        ASSERT_TRUE(out.heat1 == before.heat1 && out.heat2 == before.heat2);
        ASSERT_TRUE(out.fan1 == before.fan1 && out.fan2 == before.fan2);
        ASSERT_TRUE(out.fog == before.fog && out.vent == before.vent);
        ASSERT_FALSE(f.fans || f.fog || f.vent_open);
    }
    PASS();
}

TEST(no_buttons_pressed_is_a_no_op) {
    RelayOutputs out = {false, true, true, false, false, true};
    const RelayOutputs before = out;
    ManualForce f = apply_manual_overrides(out, manual(false, true, false), VENTILATE);
    ASSERT_TRUE(out.heat1 == before.heat1 && out.heat2 == before.heat2 && out.fan1 == before.fan1
                && out.fan2 == before.fan2 && out.fog == before.fog && out.vent == before.vent);
    ASSERT_FALSE(f.fans || f.fog || f.vent_open);
    PASS();
}

TEST(manual_fans_plus_fogger_force_fans_vent_and_fog) {
    RelayOutputs out = relays_off();
    ManualForce f = apply_manual_overrides(out, manual(true, false, true), IDLE);
    ASSERT_TRUE(out.fan1 && out.fan2 && out.vent && out.fog);
    ASSERT_TRUE(f.fans && f.vent_open && f.fog);
    PASS();
}

// AD1 (e)/(f): the holds above a fogger press are SAF-5, the drips and SAF-4 only.
// Occupancy, the soft budget and SENSOR_FAULT's lock hold the law's fog and a run-once,
// never a press.
TEST(manual_fog_holds_are_equipment_and_water_only) {
    const FogForceOffInputs none{false, false, false, false, false, false, false};
    ASSERT_EQ(std::string(manual_fog_hold_reason(none)), std::string(""));
    FogForceOffInputs in = none;
    in.occupancy_block = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string(""));            // a press while occupied fogs
    ASSERT_EQ(std::string(fog_force_off_reason(IDLE, in)), std::string("occupancy"));  // the law's fog does not
    in = none;
    in.climate_water_budget_block = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string(""));            // past the soft budget
    ASSERT_EQ(std::string(fog_force_off_reason(IDLE, in)), std::string("resource_budget"));
    in = none;
    in.sensor_fault_relay_lock = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string(""));
    ASSERT_EQ(std::string(fog_force_off_reason(SENSOR_FAULT, in)), std::string("sensor_fault"));
    in = none;
    in.fert_master_on = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string("fert_master"));  // SAF-5
    in = none;
    in.drip_relay_open = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string("irrigation"));
    in = none;
    in.irrigation_water_conflict = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string("irrigation"));
    in = none;
    in.mister_volume_hard_block = true;
    ASSERT_EQ(std::string(manual_fog_hold_reason(in)), std::string("water_ceiling"));  // SAF-4
    PASS();
}

// AB12/AD1: Fan and Vent share one fan latch with a vent flag.
TEST(fan_and_vent_buttons_share_one_latch) {
    uint32_t until = 0u;
    bool closed = false;
    manual_fan_press(until, closed, false, 1000u, 10);    // Fan from idle: vent open
    ASSERT_EQ(until, 601000u);
    ASSERT_FALSE(closed);
    manual_fan_press(until, closed, true, 2000u, 10);     // Vent while running: switch to vent closed, fresh timeout
    ASSERT_EQ(until, 602000u);
    ASSERT_TRUE(closed);
    manual_fan_press(until, closed, false, 3000u, 10);    // Fan: back to vent open
    ASSERT_EQ(until, 603000u);
    ASSERT_FALSE(closed);
    manual_fan_press(until, closed, false, 4000u, 10);    // Fan again: the running state's button ends it
    ASSERT_EQ(until, 0u);
    manual_fan_press(until, closed, true, 5000u, 10);     // Vent from idle: vent closed
    ASSERT_EQ(until, 605000u);
    ASSERT_TRUE(closed);
    manual_fan_press(until, closed, true, 6000u, 10);     // Vent again: ends it
    ASSERT_EQ(until, 0u);
    manual_fan_press(until, closed, true, 7000u, 10);
    manual_fan_press(until, closed, true, 607000u, 10);   // expired but not yet zeroed: a press re-arms
    ASSERT_EQ(until, 1207000u);
    PASS();
}

// VD-47 (irrigation F12): the deadline latches the manual_override service sets
// and the panel push buttons toggle. 0 means no burst; minutes clamp to 1-120.
TEST(manual_override_minutes_clamp_to_1_through_120) {
    ASSERT_EQ(manual_override_minutes(-5), 1);
    ASSERT_EQ(manual_override_minutes(0), 1);
    ASSERT_EQ(manual_override_minutes(1), 1);
    ASSERT_EQ(manual_override_minutes(45), 45);
    ASSERT_EQ(manual_override_minutes(120), 120);
    ASSERT_EQ(manual_override_minutes(121), 120);
    ASSERT_EQ(manual_override_minutes(100000), 120);
    PASS();
}

TEST(manual_override_deadline_is_now_plus_minutes_and_never_zero) {
    ASSERT_EQ(manual_override_deadline_ms(1000u, 10), 601000u);
    ASSERT_EQ(manual_override_deadline_ms(1000u, 0), 61000u);       // clamped up to 1 min
    ASSERT_EQ(manual_override_deadline_ms(1000u, 500), 7201000u);   // clamped down to 120 min
    // millis() wraps and the deadline wraps with it; one that lands on exactly
    // 0 is stored as 1, because 0 means no burst.
    ASSERT_EQ(manual_override_deadline_ms(UINT32_MAX - 59999u, 1), 1u);
    ASSERT_EQ(manual_override_deadline_ms(UINT32_MAX - 9u, 1), 59990u);
    PASS();
}

TEST(manual_latch_is_active_until_its_deadline_across_the_millis_wrap) {
    ASSERT_FALSE(manual_latch_active(0u, 1000u));             // no burst
    ASSERT_TRUE(manual_latch_active(5000u, 1000u));
    ASSERT_FALSE(manual_latch_active(1000u, 1000u));          // the deadline itself has expired
    ASSERT_FALSE(manual_latch_active(999u, 1000u));
    const uint32_t now = UINT32_MAX - 9u;
    const uint32_t until = manual_override_deadline_ms(now, 1);  // wrapped past 0
    ASSERT_TRUE(manual_latch_active(until, now));
    ASSERT_TRUE(manual_latch_active(until, now + 59999u));
    ASSERT_FALSE(manual_latch_active(until, now + 60000u));
    PASS();
}

TEST(push_button_toggles_its_latch_on_then_off) {
    const uint32_t on = manual_latch_toggle(0u, 1000u, 10);      // idle: start a 10 min burst
    ASSERT_EQ(on, 601000u);
    ASSERT_EQ(manual_latch_toggle(on, 2000u, 10), 0u);           // running: a press clears it
    ASSERT_EQ(manual_latch_toggle(500u, 1000u, 10), 601000u);    // expired but not yet zeroed: re-arms
    ASSERT_EQ(manual_latch_toggle(0u, 1000u, 0), 61000u);        // a 0 timeout still runs 1 min
    PASS();
}

TEST(arbiter_priority_then_urgency_then_actuator) {
    const int prank[ZONE_COUNT] = {1, 2, 3, 4};  // center, south, west, east
    const ZoneBand band = {1.0f, 0.8f, 1.2f};    // target/low/high
    const bool act[ZONE_COUNT] = {true, true, true, false};  // EAST no relay
    // Only west wants wet → west wins (sole candidate).
    {
        ZoneWetIntent zi[ZONE_COUNT] = {
            zone_wet_intent(1.0f, band), zone_wet_intent(1.0f, band),
            zone_wet_intent(1.3f, band), zone_wet_intent(1.0f, band)};
        ASSERT_EQ(arbitrate_wet_zone(zi, prank, act), ZONE_WEST);
    }
    // Center + west both want wet (west more urgent) → center wins on priority.
    {
        ZoneWetIntent zi[ZONE_COUNT] = {
            zone_wet_intent(1.3f, band), zone_wet_intent(1.0f, band),
            zone_wet_intent(1.45f, band), zone_wet_intent(1.0f, band)};
        ASSERT_EQ(arbitrate_wet_zone(zi, prank, act), ZONE_CENTER);
    }
    // No zone above target → none (-1).
    {
        ZoneWetIntent zi[ZONE_COUNT] = {
            zone_wet_intent(0.9f, band), zone_wet_intent(0.9f, band),
            zone_wet_intent(0.9f, band), zone_wet_intent(0.9f, band)};
        ASSERT_EQ(arbitrate_wet_zone(zi, prank, act), -1);
    }
    // Only EAST wants wet but has no actuator → none (-1).
    {
        ZoneWetIntent zi[ZONE_COUNT] = {
            zone_wet_intent(1.0f, band), zone_wet_intent(1.0f, band),
            zone_wet_intent(1.0f, band), zone_wet_intent(1.5f, band)};
        ASSERT_EQ(arbitrate_wet_zone(zi, prank, act), -1);
    }
    PASS();
}

static verdify_irr::IrrVpdZoneGate mist_gate() {
    return verdify_irr::IrrVpdZoneGate{true, true, false, 0, 0};
}

static verdify_irr::IrrRtcBlock mist_rtc() {
    verdify_irr::IrrRtcBlock rtc{};
    verdify_irr::irr_rtc_validate(rtc, true, 20759);
    return rtc;
}

static void mist_member(verdify_irr::IrrProgram& p, uint8_t line, bool vpd, bool enabled) {
    using namespace verdify_irr;
    const uint8_t b = uint8_t(1u << kMisterMaskBit[line]);
    p.vpd_member_mask = uint8_t(vpd ? (p.vpd_member_mask | b) : (p.vpd_member_mask & ~b));
    p.enabled_mask = enabled ? uint16_t(p.enabled_mask | irr_bit(line)) : uint16_t(p.enabled_mask & ~irr_bit(line));
}

TEST(mist_vpd_pulse_only_on_an_effective_vpd_member) {
    using namespace verdify_irr;
    const IrrRtcBlock rtc = mist_rtc();
    IrrProgram p = irr_rom_default();
    // ROM default: L04 is the only VPD member, so center VPD misting behaves as before.
    ASSERT_TRUE(irr_vpd_zone_allowed(p, rtc, kL04, mist_gate()));
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, mist_gate()));
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL09, mist_gate()));
    ASSERT_EQ(irr_vpd_member_lines(p), irr_bit(kL04));
    // The VPD-member bit alone is not enough: the line's enable bit must be set too.
    mist_member(p, kL07, true, false);
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, mist_gate()));
    mist_member(p, kL07, true, true);
    ASSERT_TRUE(irr_vpd_zone_allowed(p, rtc, kL07, mist_gate()));
    // Enabled but schedule-only: never a climate pulse.
    mist_member(p, kL09, false, true);
    p.schedule_member_mask = uint8_t(1u << kMisterMaskBit[kL09]);
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL09, mist_gate()));
    ASSERT_EQ(irr_vpd_member_lines(p), uint16_t(irr_bit(kL04) | irr_bit(kL07)));
    // Disabling L04 stops center VPD misting too.
    mist_member(p, kL04, true, false);
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL04, mist_gate()));
    // Only the clean misters are ever members.
    p.vpd_member_mask = 0x07;
    p.enabled_mask = 0x07FF;
    for (uint8_t line : {kL01, kL02, kL03, kL05, kL06, kL08, kL10, kL11}) {
        ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, line, mist_gate()));
    }
    PASS();
}

TEST(mist_vpd_pulse_never_on_a_backed_off_latched_or_capped_zone) {
    using namespace verdify_irr;
    IrrRtcBlock rtc = mist_rtc();
    IrrProgram p = irr_rom_default();
    mist_member(p, kL07, true, true);
    IrrVpdZoneGate g = mist_gate();
    // D-IRP-19: a back-off holds the zone, and only the zone.
    g.backoff_mask = irr_bit(kL07);
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, g));
    ASSERT_TRUE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    // A fault on the zone's fertilizer mister (L08) holds L07's VPD pulses as well.
    g.backoff_mask = irr_bit(kL08);
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, g));
    g.backoff_mask = 0;
    g.latch_mask = irr_bit(kL04);
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    ASSERT_TRUE(irr_vpd_zone_allowed(p, rtc, kL07, g));
    g.latch_mask = 0;
    // The duty cap: L04's daily_cap_min (120 in the ROM default) against every center mister
    // second today, whatever opened it.
    rtc.zone_pulse_s[0] = 120u * 60u - 1u;
    ASSERT_TRUE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    rtc.zone_pulse_s[0] = 120u * 60u;
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    p.lines[kL04].daily_cap_min = 0;  // 0 = no cap
    ASSERT_TRUE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    rtc.zone_pulse_s[1] = 45u * 60u;  // south's own 45 min
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, g));
    rtc.zone_pulse_s[1] = 0;
    // SAF-4 (even in a VPD emergency), the demand and the safety gate hold every zone.
    g.saf4_tripped = true;
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, g));
    g.saf4_tripped = false;
    g.demand = false;
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL04, g));
    g.demand = true;
    g.safety_ok = false;
    ASSERT_FALSE(irr_vpd_zone_allowed(p, rtc, kL07, g));
    PASS();
}

TEST(mist_arbiter_picks_center_at_rank_1_whatever_the_retired_switch) {
    // L04, L07 and L09 are VPD members and all want water: arbitrate_wet_zone() picks center at
    // rank 1 (zone_priority_center), even when south's VPD is further above its band.
    const ZoneBand band{1.0f, 0.8f, 1.2f};
    ZoneWetIntent zi[ZONE_COUNT];
    for (int z = 0; z < ZONE_COUNT; ++z) zi[z] = zone_wet_intent(1.4f, band);
    zi[ZONE_SOUTH] = zone_wet_intent(1.9f, band);
    const int rank[ZONE_COUNT] = {1, 2, 3, 4};
    const bool all[ZONE_COUNT] = {true, true, true, false};
    ASSERT_EQ(arbitrate_wet_zone(zi, rank, all), int(ZONE_CENTER));
    // irr_rank_vpd_zone() is the zone choice with more than one zone allowed; it has no switch.
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(all, zi, rank), int(ZONE_CENTER));
    // Center at its target: the next rank that wants water (south).
    ZoneWetIntent at_target[ZONE_COUNT];
    for (int z = 0; z < ZONE_COUNT; ++z) at_target[z] = zi[z];
    at_target[ZONE_CENTER] = zone_wet_intent(1.0f, band);
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(all, at_target, rank), int(ZONE_SOUTH));
    // Center not allowed (backing off): south.
    const bool no_center[ZONE_COUNT] = {false, true, true, false};
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(no_center, zi, rank), int(ZONE_SOUTH));
    // No allowed zone above its target (the house-level stress asked for the pulse): the
    // best-ranked allowed zone, not the stress score's pick.
    ZoneWetIntent calm[ZONE_COUNT];
    for (int z = 0; z < ZONE_COUNT; ++z) calm[z] = zone_wet_intent(0.9f, band);
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(all, calm, rank), int(ZONE_CENTER));
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(no_center, calm, rank), int(ZONE_SOUTH));
    // The owner's ranks decide: west at rank 1 wins.
    const int west_first[ZONE_COUNT] = {2, 3, 1, 4};
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(all, zi, west_first), int(ZONE_WEST));
    // One zone allowed (the ROM default): -1, the caller keeps today's single-zone path.
    const bool center_only[ZONE_COUNT] = {true, false, false, false};
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(center_only, zi, rank), -1);
    // East has no mister and never counts.
    const bool center_east[ZONE_COUNT] = {true, false, false, true};
    ASSERT_EQ(verdify_irr::irr_rank_vpd_zone(center_east, zi, rank), -1);
    PASS();
}

// F9: survival fog. In SAFETY_COOL the fog force-off drops the engine's drip, the soft budget and
// SAF-4 (D-IRP-03, D-IRP-04); every mode keeps SENSOR_FAULT's lock, confirmed occupancy, SAF-5
// (L03) and a drip relay reading ON. There is no leak input (Q-05), and since phase 2 no clock
// term: without a trusted clock fog follows the corridor.
TEST(survival_fog_runs_past_the_drip_the_soft_budget_and_saf4) {
    FogForceOffInputs in{false, false, false, false, true, true, true};
    ASSERT_FALSE(fog_forced_off(SAFETY_COOL, in));
    ASSERT_EQ(std::string(fog_force_off_reason(SAFETY_COOL, in)), std::string(""));
    // Outside SAFETY_COOL each one still holds fog, in the ladder's order.
    for (Mode m : {IDLE, SEALED_MIST, VENTILATE, THERMAL_RELIEF, DEHUM_VENT, SAFETY_HEAT}) {
        ASSERT_EQ(std::string(fog_force_off_reason(m, in)), std::string("irrigation"));
    }
    in.irrigation_water_conflict = false;
    ASSERT_EQ(std::string(fog_force_off_reason(SEALED_MIST, in)), std::string("resource_budget"));
    in.climate_water_budget_block = false;
    ASSERT_EQ(std::string(fog_force_off_reason(SEALED_MIST, in)), std::string("water_ceiling"));
    in.mister_volume_hard_block = false;
    ASSERT_FALSE(fog_forced_off(SEALED_MIST, in));
    PASS();
}

TEST(survival_fog_still_waits_for_l03_occupancy_a_drip_relay_and_sensor_fault) {
    struct Term { const char* word; void (*set)(FogForceOffInputs&); };
    const Term terms[] = {
        {"sensor_fault", [](FogForceOffInputs& i) { i.sensor_fault_relay_lock = true; }},
        {"occupancy", [](FogForceOffInputs& i) { i.occupancy_block = true; }},
        {"fert_master", [](FogForceOffInputs& i) { i.fert_master_on = true; }},
        {"irrigation", [](FogForceOffInputs& i) { i.drip_relay_open = true; }},
    };
    for (const Term& t : terms) {
        for (Mode m : {SAFETY_COOL, IDLE, SEALED_MIST, VENTILATE}) {
            FogForceOffInputs in{false, false, false, false, false, false, false};
            t.set(in);
            ASSERT_TRUE(fog_forced_off(m, in));
            ASSERT_EQ(std::string(fog_force_off_reason(m, in)), std::string(t.word));
        }
    }
    // Survival fog with every water cap reached still stops for confirmed occupancy and L03.
    FogForceOffInputs capped{false, true, false, false, true, true, true};
    ASSERT_EQ(std::string(fog_force_off_reason(SAFETY_COOL, capped)), std::string("occupancy"));
    capped.occupancy_block = false;
    capped.fert_master_on = true;
    ASSERT_EQ(std::string(fog_force_off_reason(SAFETY_COOL, capped)), std::string("fert_master"));
    PASS();
}

template <typename T, typename = void>
struct FogInputsHaveLeak : std::false_type {};
template <typename T>
struct FogInputsHaveLeak<T, std::void_t<decltype(&T::leak_block)>> : std::true_type {};
static_assert(!FogInputsHaveLeak<FogForceOffInputs>::value,
              "leak_detected raises the leak alert only; it never forces fog off (Q-05, F14)");

TEST(fog_force_off_reasons_keep_the_ladder_order) {
    // Everything at once: SENSOR_FAULT's lock first; then occupancy, SAF-5, a drip, the
    // engine's drip, the soft budget and SAF-4, as the published ladder reads.
    FogForceOffInputs in{true, true, true, true, true, true, true};
    const char* order[] = {"sensor_fault", "occupancy", "fert_master", "irrigation", "irrigation",
                           "resource_budget", "water_ceiling"};
    for (const char* expected : order) {
        ASSERT_EQ(std::string(fog_force_off_reason(IDLE, in)), std::string(expected));
        if (in.sensor_fault_relay_lock) in.sensor_fault_relay_lock = false;
        else if (in.occupancy_block) in.occupancy_block = false;
        else if (in.fert_master_on) in.fert_master_on = false;
        else if (in.drip_relay_open) in.drip_relay_open = false;
        else if (in.irrigation_water_conflict) in.irrigation_water_conflict = false;
        else if (in.climate_water_budget_block) in.climate_water_budget_block = false;
        else in.mister_volume_hard_block = false;
    }
    ASSERT_FALSE(fog_forced_off(IDLE, in));
    PASS();
}

// Invariants #2, #15 and #26 (firmware/test/invariants.h) after #1161.
TEST(sntp_retained_rtc_is_not_acquisition) {
    bool acquired = false;
    uint32_t last_sync_ms = 0;
    ASSERT_FALSE(record_sntp_acquisition(false, true, 2000, acquired, last_sync_ms));
    ASSERT_FALSE(acquired);
    ASSERT_EQ(last_sync_ms, 0u);
    ASSERT_FALSE(sntp_acquisition_valid(acquired, true, false));
    PASS();
}

TEST(sntp_completed_callback_acquires_and_ordinary_rtc_does_not_refresh) {
    bool acquired = false;
    uint32_t last_sync_ms = 0;
    ASSERT_TRUE(record_sntp_acquisition(true, true, 2000, acquired, last_sync_ms));
    ASSERT_TRUE(sntp_acquisition_valid(acquired, true, false));
    ASSERT_EQ(last_sync_ms, 2000u);
    ASSERT_FALSE(record_sntp_acquisition(false, true, 62000, acquired, last_sync_ms));
    ASSERT_EQ(last_sync_ms, 2000u);
    ASSERT_EQ(uint32_t(62000 - last_sync_ms), 60000u);
    ASSERT_TRUE(record_sntp_acquisition(true, true, 900000, acquired, last_sync_ms));
    ASSERT_EQ(last_sync_ms, 900000u);
    ASSERT_FALSE(sntp_acquisition_valid(acquired, false, false));
    ASSERT_FALSE(sntp_acquisition_valid(acquired, true, true));
    PASS();
}

TEST(sntp_completed_invalid_rtc_does_not_acquire_and_zero_millis_is_valid) {
    bool acquired = false;
    uint32_t last_sync_ms = 0;
    ASSERT_FALSE(record_sntp_acquisition(true, false, 2000, acquired, last_sync_ms));
    ASSERT_FALSE(acquired);
    ASSERT_TRUE(record_sntp_acquisition(true, true, 0, acquired, last_sync_ms));
    ASSERT_TRUE(acquired);
    ASSERT_EQ(last_sync_ms, 0u);
    PASS();
}

int main() {
    printf("═══════════════════════════════════════════════════════\n");
    printf("  Greenhouse Logic Tests — 11-fix review synthesis + OBS-1e\n");
    printf("  Same code as ESP32 firmware\n");
    printf("═══════════════════════════════════════════════════════\n\n");

    for (auto& t : test_registry) {
        printf("  %-50s ", t.name);
        int before = tests_failed;
        t.fn();
        if (tests_failed == before) printf("✓\n");
    }

    printf("\n═══════════════════════════════════════════════════════\n");
    printf("  %d passed, %d failed\n", tests_passed, tests_failed);
    printf("═══════════════════════════════════════════════════════\n");
    return tests_failed > 0 ? 1 : 0;
}
