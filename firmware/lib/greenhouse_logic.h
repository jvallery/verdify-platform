#pragma once
// Shared lighting, fog interlocks, manual runs and climate telemetry. Control lives in climate_law.h.

#include <cstring>

#include "greenhouse_types.h"
#include "greenhouse_solar.h"
#include "running_alone.h"

inline int local_minute_of_day(int hour, int minute) noexcept {
    hour = std::max(0, std::min(23, hour));
    minute = std::max(0, std::min(59, minute));
    return hour * 60 + minute;
}

inline int clamp_day_minutes(int minutes) noexcept {
    return std::max(0, std::min(1440, minutes));
}

inline bool minute_in_window(int now_minute, int start_minute, int duration_minutes) noexcept {
    now_minute = ((now_minute % 1440) + 1440) % 1440;
    start_minute = ((start_minute % 1440) + 1440) % 1440;
    duration_minutes = clamp_day_minutes(duration_minutes);
    if (duration_minutes <= 0) return false;
    if (duration_minutes >= 1440) return true;
    const int end_minute = (start_minute + duration_minutes) % 1440;
    return (start_minute < end_minute)
        ? (now_minute >= start_minute && now_minute < end_minute)
        : (now_minute >= start_minute || now_minute < end_minute);
}

// ── The fog force-off (irrigation F9, #1161) ──────────────────────────────
// What forces fog (L11) OFF whatever the climate wants, in one place: the
// fog gate, the fog relay's force-off and the fog_block_reason ladder in
// controls.yaml all call it. In every mode: SENSOR_FAULT's relay lock,
// confirmed occupancy (D-IRP-10), L03 open or about to open (SAF-5) and a drip
// relay reading ON (drips never overlap fog). The clock is not a term (phase 2,
// running alone): with no trusted clock the band is the corridor and fog follows
// it like any other band.
// Outside SAFETY_COOL also a drip run of the irrigation engine holding the
// water, the soft water budget and the SAF-4 daily ceiling; in SAFETY_COOL
// survival fog runs past all three (D-IRP-03, D-IRP-04: its water still
// counts, and the engine pauses a clean drip at its next tick, after which no
// drip relay reads ON). leak_detected is not an input: it raises the leak
// alert and nothing else (Q-05).
struct FogForceOffInputs {
    bool sensor_fault_relay_lock;     // mode == SENSOR_FAULT (not a hold for a manual press: manual_fog_hold_reason())
    bool occupancy_block;             // occupancy_moisture_block: Frigate confirms someone inside
    bool fert_master_on;              // L03 open, or the engine's l03_hold (SAF-5)
    bool drip_relay_open;             // a drip relay (L01, L02, L05, L06) reads ON
    bool irrigation_water_conflict;   // irr_drip_active(): an engine drip run holds the water
    bool climate_water_budget_block;  // the soft budget (bypassed in a VPD emergency)
    bool mister_volume_hard_block;    // the SAF-4 daily ceiling
};

// The fog_block_reason word of the first term that forces fog OFF, or "" when
// none does. The order keeps the ladder's earlier words in their old order:
// occupancy, irrigation, resource_budget.
inline const char* fog_force_off_reason(Mode mode, const FogForceOffInputs& in) noexcept {
    if (in.sensor_fault_relay_lock) return "sensor_fault";
    if (in.occupancy_block) return "occupancy";
    if (in.fert_master_on) return "fert_master";
    if (in.drip_relay_open) return "irrigation";
    if (mode != SAFETY_COOL) {
        if (in.irrigation_water_conflict) return "irrigation";
        if (in.climate_water_budget_block) return "resource_budget";
        if (in.mister_volume_hard_block) return "water_ceiling";
    }
    return "";
}

inline bool fog_forced_off(Mode mode, const FogForceOffInputs& in) noexcept {
    return fog_force_off_reason(mode, in)[0] != '\0';
}

inline float climate_band_error(float value, float low, float high) noexcept {
    if (value < low) return low - value;
    if (value > high) return value - high;
    return 0.0f;
}

inline ClimateResourceCostEstimate climate_resource_estimate(ClimateAction action) noexcept {
    float water_gal = 0.0f;
    if (action == CLIMATE_VENT_COOL_MIST_ASSIST || action == CLIMATE_SEALED_HUMIDIFY) {
        water_gal = 0.04f;
    }
    if (action == CLIMATE_VENT_COOL_FOG_ASSIST || action == CLIMATE_SEALED_FOG) {
        water_gal = std::max(water_gal, 0.02f);
    }

    float electric_kwh = 0.0f;
    if (action == CLIMATE_VENT_COOL
        || action == CLIMATE_VENT_COOL_MIST_ASSIST
        || action == CLIMATE_VENT_COOL_FOG_ASSIST
        || action == CLIMATE_DEHUM_VENT
        || action == CLIMATE_SAFETY_COOL) {
        electric_kwh = 0.006f;
    }
    if (action == CLIMATE_VENT_COOL_FOG_ASSIST || action == CLIMATE_SEALED_FOG) {
        electric_kwh += 0.002f;
    }

    const float gas_therm = (action == CLIMATE_HEAT || action == CLIMATE_SAFETY_HEAT) ? 0.002f : 0.0f;
    return {
        .water_gal = water_gal,
        .electric_kwh = electric_kwh,
        .gas_therm = gas_therm
    };
}

inline const char* climate_summary_for_action(ClimateAction action) noexcept {
    switch (action) {
        case CLIMATE_SENSOR_FAULT: return "SENSOR_FAULT selected; sensor plausibility failed";
        case CLIMATE_SAFETY_HEAT: return "SAFETY_HEAT selected; hard low-temperature rail";
        case CLIMATE_SAFETY_COOL: return "SAFETY_COOL selected; hard high-temperature rail";
        case CLIMATE_HEAT: return "HEAT selected; temperature recovery or heat-assist dehum";
        case CLIMATE_IDLE: return "IDLE selected; band satisfied or resource tie-break";
        case CLIMATE_VENT_COOL: return "VENT_COOL selected; temperature priority";
        case CLIMATE_VENT_COOL_MIST_ASSIST: return "VENT_COOL_MIST_ASSIST selected; temp priority with VPD assist";
        case CLIMATE_VENT_COOL_FOG_ASSIST: return "VENT_COOL_FOG_ASSIST selected; temp priority with fog assist";
        case CLIMATE_SEALED_HUMIDIFY: return "SEALED_HUMIDIFY selected; VPD recovery while temp safe";
        case CLIMATE_SEALED_FOG: return "SEALED_FOG selected; severe VPD recovery while temp safe";
        case CLIMATE_DEHUM_VENT: return "DEHUM_VENT selected; VPD below band";
    }
    return "unknown climate action";
}

inline bool lighting_hour_in_window(int hour, int start, int end) noexcept {
    return (start <= end) ? (hour >= start && hour < end)
                          : (hour >= start || hour < end);
}

// #295: solar-phased per-circuit photoperiod membership. The window anchors to the ON-CHIP solar
// minute fields so each circuit tracks real sunrise/sunset all year instead of
// a static clock hour. Backward-safe: if solar phasing is OFF or the caller did
// not wire the solar minute fields (sunrise_min/sunset_min still 0), it falls
// back EXACTLY to the legacy integer-hour lighting_hour_in_window().
inline bool lighting_in_window(const LightingInputs& in, const LightingSetpoints& sp) noexcept {
    const bool solar_available =
        sp.solar_phasing && (in.sunrise_min != 0 || in.sunset_min != 0);
    if (!solar_available) {
        return lighting_hour_in_window(in.local_hour, sp.start_hour, sp.cutoff_hour);
    }
    const int now_minute = local_minute_of_day(in.local_hour, in.local_minute);
    const int start = (((in.sunrise_min + sp.sunrise_offset_min) % 1440) + 1440) % 1440;
    const int end = (((in.sunset_min + sp.sunset_offset_min) % 1440) + 1440) % 1440;
    // Reuse the wrap-safe minute window: duration = (end - start) mod 1440. A
    // zero/degenerate span (start == end) means no photoperiod → never in window.
    int duration = ((end - start) % 1440 + 1440) % 1440;
    if (duration == 0) return false;
    return minute_in_window(now_minute, start, duration);
}

inline void validate_lighting_setpoints(LightingSetpoints& sp) noexcept {
    sp.target_light_minutes = std::max(uint32_t(0), std::min(uint32_t(1080), sp.target_light_minutes));
    sp.lux_on_threshold = std::max(100.0f, std::min(100000.0f, sp.lux_on_threshold));
    sp.lux_hysteresis = std::max(0.0f, std::min(25000.0f, sp.lux_hysteresis));
    sp.start_hour = std::max(0, std::min(23, sp.start_hour));
    sp.cutoff_hour = std::max(0, std::min(23, sp.cutoff_hour));
    sp.min_on_ms = std::max(uint32_t(0), std::min(uint32_t(3600000), sp.min_on_ms));
    sp.min_off_ms = std::max(uint32_t(0), std::min(uint32_t(3600000), sp.min_off_ms));
    // #295: bound the solar-phase offsets to +/- one day so a corrupt push
    // cannot make the window math diverge wildly; minute_in_window wraps anyway.
    sp.sunrise_offset_min = std::max(-1440, std::min(1440, sp.sunrise_offset_min));
    sp.sunset_offset_min = std::max(-1440, std::min(1440, sp.sunset_offset_min));
}

// #295: per-circuit dead-fixture / phantom-DLI suppression. When a circuit is
// flagged out_of_service (its physical fixture is shorted/unplugged), its
// switch-ON state must NOT credit supplemental DLI — the dark fixture was
// otherwise self-deceivingly "meeting" the photoperiod on paper. main/grow
// out_of_service default to false so legacy call sites are byte-identical.
inline ElapsedIntervals elapsed_intervals(
    uint32_t now_ms,
    uint32_t previous_ms,
    uint32_t control_cap_ms = 5000
) noexcept {
    // Unsigned subtraction is defined modulo 2^32 and therefore preserves the
    // real interval across one millis() wrap. Controls retain their legacy
    // zero-on-wrap behavior plus safety cap; forensic/future DLI receives
    // raw_ms so the rollover interval is not silently erased.
    const uint32_t raw_ms = now_ms - previous_ms;
    const uint32_t control_ms = now_ms < previous_ms
        ? 0U
        : std::min(raw_ms, control_cap_ms);
    return {
        .raw_ms = raw_ms,
        .control_ms = control_ms,
    };
}

inline float lighting_dli_increment(
    float indoor_lux,
    float tempest_lux,
    bool main_light_on,
    bool grow_light_on,
    float dt_s,
    bool main_out_of_service = false,
    bool grow_out_of_service = false
) noexcept {
    constexpr float LUX_TO_PPFD = 0.0185f;
    constexpr float TEMPEST_TO_PLANT_LUX = 0.16f;
    constexpr float MAIN_LIGHT_DLI_PER_HOUR = 0.3485f;
    constexpr float GROW_LIGHT_DLI_PER_HOUR = 0.4515f;

    const float indoor_equiv = (std::isfinite(indoor_lux) && indoor_lux > 10.0f)
        ? indoor_lux
        : 0.0f;
    const float tempest_equiv = (std::isfinite(tempest_lux) && tempest_lux > 10.0f)
        ? tempest_lux * TEMPEST_TO_PLANT_LUX
        : 0.0f;
    const float natural_lux_equiv = std::max(indoor_equiv, tempest_equiv);
    const float natural_dli = natural_lux_equiv * LUX_TO_PPFD * std::max(0.0f, dt_s) / 1000000.0f;
    const bool main_credits = main_light_on && !main_out_of_service;
    const bool grow_credits = grow_light_on && !grow_out_of_service;
    const float supplemental_dli_per_hour =
        (main_credits ? MAIN_LIGHT_DLI_PER_HOUR : 0.0f)
        + (grow_credits ? GROW_LIGHT_DLI_PER_HOUR : 0.0f);
    return natural_dli + supplemental_dli_per_hour * std::max(0.0f, dt_s) / 3600.0f;
}

inline DliEvidence interior_dli_evidence(float /*forensic_proxy_accumulator*/) noexcept {
    // ADR-008 / #435: the controller measures no light sum.  The database makes
    // it from the canopy PAR meter (v_dli_daily).  Keep the internal
    // accumulator only for forensics and publish an unavailable value.
    // NAN maps to an unavailable ESPHome numeric sensor state; the companion
    // text sensors carry the full reason/provenance contract.
    return {
        .value_mol_m2_day = NAN,
        .available = false,
        .unavailable_reason = "summed_in_database_from_par_meter",
        .provenance = "legacy_invalid_exterior_proxy_plus_fixture_estimate",
        .validity_revision = "dli-validity-v1",
        .valid_from = "2024-01-01T00:00:00Z",
        .valid_to = "open",
    };
}

// ── The light the lamps go by (#2369) ─────────────────────────────────────
// First the light meter in the house, because it hangs where the plants are. While it is silent, or sees the lamps, the
// weather station on the roof. With neither, no light is known.
enum class LampLightSource : uint8_t { kHouse, kRoof, kClock };

inline const char* lamp_light_source_name(LampLightSource s) noexcept {
    switch (s) {
        case LampLightSource::kHouse: return "house";
        case LampLightSource::kRoof: return "roof";
        case LampLightSource::kClock: return "clock";
    }
    return "clock";
}

// The lamps' limits are lux on the roof. At 175 umol/m2/s of the meter in the house the lamps burn as long as they did
// at 40,000 lux on the roof (November 25 to December 23, 2026).
constexpr float ROOF_LUX_PER_HOUSE_UMOL = 40000.0f / 175.0f;
// Shadows cross the place where the meter hangs. So it counts with a running average, first order, over this time.
constexpr float HOUSE_LIGHT_AVERAGE_S = 30.0f * 60.0f;
// The meter measures 0 to 2,500. Any other value is no reading.
constexpr float HOUSE_LIGHT_RANGE_UMOL = 2500.0f;
// After dark only the lamps can light the meter (measured: 1 with all of them on). If they gave it 35, the distance
// between the two limits, they could switch themselves off by day. Above a third of that the meter does not count.
constexpr float HOUSE_LIGHT_NIGHT_MAX_UMOL = 12.0f;
// The check runs from this long after sunset to this long before sunrise.
constexpr int HOUSE_LIGHT_NIGHT_MARGIN_MIN = 30;

struct HouseLight {
    float average_umol = NAN;       // NAN while the meter gives no reading
    float night_max_umol = 0.0f;    // the highest reading of the last night that had one
    bool night_read = false;        // the running night had one
};

struct LampLightInputs {
    float house_umol;               // the meter in the house; NAN while it is silent
    float roof_lux;                 // the weather station's last value, however old
    uint32_t roof_age_s;
    uint32_t roof_max_age_s;        // outdoor_staleness_max_s
    int now_minute;                 // local minute of the day, as the two below
    int sunrise_min;
    int sunset_min;
};

struct LampLight {
    float lux;                      // as lux on the roof; 0 when no light is known
    LampLightSource source;
};

inline LampLight lamp_light(const LampLightInputs& in, HouseLight& house, float dt_s) noexcept {
    const bool house_reads = in.house_umol >= 0.0f && in.house_umol <= HOUSE_LIGHT_RANGE_UMOL;  // false for NAN
    if (!house_reads) {
        house.average_umol = NAN;
    } else if (std::isnan(house.average_umol)) {
        house.average_umol = in.house_umol;
    } else {
        house.average_umol += (in.house_umol - house.average_umol) * dt_s / HOUSE_LIGHT_AVERAGE_S;
    }

    const bool night = in.now_minute >= in.sunset_min + HOUSE_LIGHT_NIGHT_MARGIN_MIN
        || in.now_minute < in.sunrise_min - HOUSE_LIGHT_NIGHT_MARGIN_MIN;
    if (!night) {
        house.night_read = false;
    } else if (house_reads) {
        house.night_max_umol = house.night_read ? std::max(house.night_max_umol, in.house_umol) : in.house_umol;
        house.night_read = true;
    }

    if (house_reads && house.night_max_umol <= HOUSE_LIGHT_NIGHT_MAX_UMOL) {
        return {house.average_umol * ROOF_LUX_PER_HOUSE_UMOL, LampLightSource::kHouse};
    }
    if (std::isfinite(in.roof_lux) && in.roof_age_s <= in.roof_max_age_s) {
        return {in.roof_lux, LampLightSource::kRoof};
    }
    return {0.0f, LampLightSource::kClock};
}

inline LightingDecision evaluate_lighting(
    const LightingInputs& in,
    LightingSetpoints sp,
    LightingState& state,
    bool current_on,
    uint32_t now_ms,
    float dt_s = 60.0f
) noexcept {
    if (state.sentinel != LIGHT_STATE_SENTINEL) {
        state = initial_lighting_state();
    }
    validate_lighting_setpoints(sp);

    if (state.on != current_on) {
        state.on = current_on;
        state.last_transition_tick_ms = now_ms;
    }

    const bool lux_known = in.lux_known && std::isfinite(in.lux);
    const float lux = lux_known ? std::max(0.0f, in.lux) : 0.0f;
    const float lux_off_threshold = sp.lux_on_threshold + sp.lux_hysteresis;
    // #295: window membership is now solar-phased when enabled+wired; otherwise
    // it is byte-identical to the legacy integer-hour window.
    const bool in_window = sp.auto_enabled && lighting_in_window(in, sp);
    const bool crossed_midnight = state.last_count_hour >= 0 && in.local_hour < state.last_count_hour;
    const bool reached_start_hour = in.local_hour == sp.start_hour && state.last_count_hour != sp.start_hour;
    if (crossed_midnight || reached_start_hour) {
        state.qualified_light_s = 0.0f;
        state.natural_qualified_s = 0.0f;
        state.switch_on_s = 0.0f;
        state.overlap_s = 0.0f;
    }

    const bool natural_qualified = lux >= sp.lux_on_threshold;
    // #295: a dead/out-of-service fixture emits NO light, so its switch-ON state
    // must not be credited as delivered light. switch_on_qualifies gates every
    // place the physical switch state would otherwise count toward DLI/minutes;
    // natural lux (which is real, fixture-independent) still counts. This stops
    // the dark west grow circuit from "meeting" its photoperiod on paper.
    const bool switch_on_qualifies = current_on && !sp.out_of_service;
    const float count_dt_s = std::isfinite(dt_s) ? std::max(0.0f, dt_s) : 0.0f;
    if (in_window && count_dt_s > 0.0f) {
        if (natural_qualified) {
            state.natural_qualified_s += count_dt_s;
        }
        if (switch_on_qualifies) {
            state.switch_on_s += count_dt_s;
        }
        if (natural_qualified && switch_on_qualifies) {
            state.overlap_s += count_dt_s;
        }
        if (natural_qualified || switch_on_qualifies) {
            state.qualified_light_s += count_dt_s;
        }
    }
    state.last_count_hour = in.local_hour;

    const float target_light_s = float(sp.target_light_minutes) * 60.0f;
    const bool minutes_below_target = state.qualified_light_s < target_light_s;
    const bool lux_below_on = lux < sp.lux_on_threshold;
    const bool lux_below_off = lux < lux_off_threshold;
    const bool dim = current_on ? lux_below_off : lux_below_on;
    const bool plant_supplement_demand = sp.auto_enabled
        && in_window
        && minutes_below_target
        && dim;
    // ENV-5 (M14): occupancy task-light is GATED on in_window so an evening
    // visit cannot turn grow lights on during the protected dark period.
    // Empirically grow lights were observed on at 23:49 local because this
    // branch (evaluated BEFORE the !in_window guard below) omitted the window
    // test. The window [start_hour, cutoff_hour) is the dispatcher-pushed
    // photoperiod (Vanda-driven, not the highest-DLI crop); keeping the
    // occupancy convenience light inside it guarantees the >=6h dark block.
    // #1370: a circuit with occupancy_any_hour (the MAIN light) takes the same
    // lux-gated occupancy demand at any hour; the grow circuit stays windowed.
    const bool occupancy_window = in_window || sp.occupancy_any_hour;
    const bool occupancy_task_light_demand = sp.auto_enabled
        && occupancy_window
        && in.occupied
        && lux_known
        && dim;

    bool want_on = false;
    const char* reason = "auto_disabled";
    if (!sp.auto_enabled) {
        want_on = false;
        reason = "auto_disabled";
    } else if (occupancy_task_light_demand) {
        want_on = true;
        reason = current_on ? "occupancy_hysteresis_hold" : "occupancy_lux_low";
    } else if (plant_supplement_demand) {
        want_on = true;
        reason = current_on ? "plant_hysteresis_hold" : "plant_lux_low";
    } else if (!in_window) {
        // ENV-5 (M14): outside the photoperiod window NOTHING lights — neither
        // the plant supplement nor an occupancy task light. Reported before the
        // occupancy fallbacks so a visit during the dark block is auditable as
        // "outside_window" rather than "lux_sufficient".
        want_on = false;
        reason = "outside_window";
    } else if (in.occupied) {
        want_on = false;
        reason = lux_known ? "lux_sufficient" : "occupancy_lux_unavailable";
    } else if (!minutes_below_target) {
        want_on = false;
        reason = "minutes_met";
    } else {
        want_on = false;
        reason = "lux_sufficient";
    }

    const uint32_t elapsed = state.last_transition_tick_ms == 0
        ? UINT32_MAX
        : (now_ms - state.last_transition_tick_ms);
    if (want_on && !current_on && elapsed < sp.min_off_ms) {
        want_on = false;
        reason = "min_off_hold";
    } else if (sp.auto_enabled && !want_on && current_on && elapsed < sp.min_on_ms) {
        want_on = true;
        reason = "min_on_hold";
    }

    if (want_on != state.on) {
        state.on = want_on;
        state.last_transition_tick_ms = now_ms;
    }
    state.last_reason = reason;

    return {
        .want_on = want_on,
        .in_window = in_window,
        .minutes_below_target = minutes_below_target,
        .natural_qualified = natural_qualified,
        .lux_below_on_threshold = lux_below_on,
        .lux_below_off_threshold = lux_below_off,
        .lux_known = lux_known,
        .occupancy_task_light_demand = occupancy_task_light_demand,
        .plant_supplement_demand = plant_supplement_demand,
        .out_of_service = sp.out_of_service,
        .lux_off_threshold = lux_off_threshold,
        .qualified_light_minutes = state.qualified_light_s / 60.0f,
        .target_light_minutes = float(sp.target_light_minutes),
        .remaining_light_minutes = std::max(0.0f, (target_light_s - state.qualified_light_s) / 60.0f),
        .reason = reason
    };
}

// ── Manual runs (RULINGS AB12, AD1) ──────────────────────────────────────
// The owner: "a way to manually run the fogger, fans, and toggle the use of the
// vent for manual ventilation with a timeout". Applied on top of the relay
// layer's result; while a latch runs it SUPERSEDES climate automation:
//   fans, vent open   → both fans ON, vent OPEN (outdoor air).
//   fans, vent closed → both fans ON, vent CLOSED (house air).
//   fogger            → fogger ON unless a hold above a press is up
//                       (manual_fog_hold_reason()).
// A press is never refused on the band, humidity, dew point, the clock or the
// fog hours, and works without an indoor reading (SENSOR_FAULT). At the
// protection limits (SAFETY_COOL / SAFETY_HEAT, 100 F and 40 F) every latch has
// been cleared (X4) and this is a no-op, so the law's protection runs. The
// furnace interlock over a press is the caller's (climate_law::relay_pass()).
// ManualForce names the relays a press forces: they start this pass, past their
// minimum off times (the #289 fix; no lockout against repeated pressing).
inline ManualForce apply_manual_overrides(RelayOutputs& out,
                                          const ManualOverrides& ov,
                                          Mode mode) noexcept {
    ManualForce f = {false, false, false};
    if (mode == SAFETY_COOL || mode == SAFETY_HEAT) {
        return f;
    }
    if (ov.fans) {
        out.fan1 = true;
        out.fan2 = true;
        out.vent = !ov.vent_closed;
        f.fans = true;
        f.vent_open = !ov.vent_closed;
    }
    if (ov.fog) {
        f.fog = true;
        if (!ov.fog_held) out.fog = true;
    }
    return f;
}

// The holds above a manual fogger press, in one place (RULINGS AD1 (e)): they
// protect equipment and the water, not the climate. SAF-5: never with the
// fertilizer master valve (or the engine's l03_hold); never while a drip relay
// reads ON or an engine drip run holds the shared supply; never past SAF-4, the
// hard daily volume ceiling. The words are fog_force_off_reason()'s.
// Not holds for a press, each by the owner's "no conditional refusals" (RULINGS
// AD1 (f), the coordinator's call, shown to the owner); to restore one, add its
// line back here:
//   occupancy (D-IRP-10):      if (in.occupancy_block) return "occupancy";
//   the soft water budget:     if (in.climate_water_budget_block) return "resource_budget";
// Nor SENSOR_FAULT's fog lock (a press acts on no indoor reading), and nor the
// band's low edge: plan decision 20 (no fog or mist below the band's low edge)
// binds the law's own fog and the misters (climate_law.h wet_ok); a manual press
// is exempt by the owner's later word, and this is the one place that exemption
// lives.
inline const char* manual_fog_hold_reason(const FogForceOffInputs& in) noexcept {
    if (in.fert_master_on) return "fert_master";
    if (in.drip_relay_open) return "irrigation";
    if (in.irrigation_water_conflict) return "irrigation";
    if (in.mister_volume_hard_block) return "water_ceiling";
    return "";
}

// ── Manual override deadline latches (irrigation F12, VD-47) ─────────────
// manual_fans_until_ms / manual_fog_until_ms hold a millis() deadline; 0 means
// no burst. manual_fans_vent_closed is the fan latch's vent flag (AB12). The manual_override service
// (irrigation_engine.yaml) and the panel push buttons (greenhouse.yaml) are
// their only writers besides the override layer's expiry in controls.yaml.
// Minutes are clamped to 1-120, the bounds OverrideRequest (API-IRR-12) and
// the manual_override_timeout_min row carry. RULINGS AF11: the setting's number
// entity and set_band_anchor clamp with this too, so it has one range.
inline int manual_override_minutes(int minutes) noexcept {
    if (minutes < 1) return 1;
    if (minutes > 120) return 120;
    return minutes;
}

// now + minutes x 60 000 ms, wrapping with millis(). A deadline that wraps to
// exactly 0 is stored as 1, because 0 means no burst.
inline uint32_t manual_override_deadline_ms(uint32_t now_ms, int minutes) noexcept {
    const uint32_t deadline = now_ms + uint32_t(manual_override_minutes(minutes)) * 60000u;
    return deadline == 0u ? 1u : deadline;
}

// A latch is active while its deadline is set and still ahead (wrap-safe
// signed difference, as the override layer tests it).
inline bool manual_latch_active(uint32_t until_ms, uint32_t now_ms) noexcept {
    return until_ms != 0u && int32_t(until_ms - now_ms) > 0;
}

// A push-button press toggles its latch: an active burst clears (0), otherwise
// it runs for timeout_min minutes (manual_override_timeout_min).
inline uint32_t manual_latch_toggle(uint32_t until_ms, uint32_t now_ms, int timeout_min) noexcept {
    return manual_latch_active(until_ms, now_ms) ? 0u : manual_override_deadline_ms(now_ms, timeout_min);
}

// AB12/AD1: the Fan and Vent panel buttons share one fan latch with a vent flag.
// Pressing the button of the running state ends the run; pressing the other
// button switches a running latch to that vent state for a fresh timeout; from
// idle a press starts that state.
inline void manual_fan_press(uint32_t& until_ms, bool& vent_closed, bool press_vent_closed, uint32_t now_ms,
                             int timeout_min) noexcept {
    if (manual_latch_active(until_ms, now_ms) && vent_closed == press_vent_closed) {
        until_ms = 0u;
        return;
    }
    until_ms = manual_override_deadline_ms(now_ms, timeout_min);
    vent_closed = press_vent_closed;
}

// #1335: a timed manual light switch. API-20 switches the light through Lutron
// and sends manual_override light_<circuit>_<on|off> with the same minutes,
// which sets gl_<circuit>_hold_until_ms and gl_<circuit>_hold_on. While that
// deadline latch is active the circuit holds the manual state whatever the
// schedule decides (a window opening or closing, occupancy, lux), with the
// reason manual_hold_on or manual_hold_off. The schedule's state machine still
// runs, so its light minutes keep counting, but its on/transition bookkeeping
// follows the relay the hold drives: a transition is stamped only when the
// relay really changes, so the min-off/min-on dwell measures from the manual
// switch. When the deadline passes the schedule's decision applies again.
inline LightingDecision evaluate_lighting_held(
    const LightingInputs& in,
    const LightingSetpoints& sp,
    LightingState& state,
    bool current_on,
    uint32_t now_ms,
    float dt_s,
    uint32_t hold_until_ms,
    bool hold_on
) noexcept {
    if (!manual_latch_active(hold_until_ms, now_ms)) {
        return evaluate_lighting(in, sp, state, current_on, now_ms, dt_s);
    }
    const bool had_state = state.sentinel == LIGHT_STATE_SENTINEL;
    const bool was_on = state.on;
    const uint32_t was_transition = state.last_transition_tick_ms;
    LightingDecision dec = evaluate_lighting(in, sp, state, current_on, now_ms, dt_s);
    state.on = hold_on;
    state.last_transition_tick_ms = (had_state && was_on == hold_on && current_on == hold_on)
        ? was_transition
        : now_ms;
    dec.want_on = hold_on;
    dec.reason = hold_on ? "manual_hold_on" : "manual_hold_off";
    state.last_reason = dec.reason;
    return dec;
}

// ── Lamp commands ─────────────────────────────────────────────────────────
// The lamps hang on Home Assistant. A command is one call to it, and the call is lost while it is away. The lamp's
// switch shows what was asked, not what the lamp did, and after a start it shows a restored state.

// Home Assistant's own API connection, by the name it announces ("Home Assistant <version>"). The ingestor is
// connected too but switches no lamp. The API patch's recorder_snapshot() takes this function as its test.
inline bool is_home_assistant_client(const char* client_info) noexcept {
    constexpr char kPrefix[] = "Home Assistant";
    return client_info != nullptr && std::strncmp(client_info, kPrefix, sizeof(kPrefix) - 1) == 0;
}

// Home Assistant subscribes to the calls only after it has read the entities, and nobody has tested how soon after
// that it takes one. So a connection is ready this long after its first exchange. (On a connection older than 49.7
// days the difference wraps, and for this long a command goes out twice, which changes nothing.)
constexpr uint32_t HOME_ASSISTANT_SETTLE_MS = 30000u;
struct HomeAssistantLink {
    uint32_t connection_id = 0;  // new after every reconnect; 0 while Home Assistant is away
    uint32_t busy_ms = 0;        // the last pass that saw the first exchange
};
inline bool home_assistant_ready(HomeAssistantLink& link, uint32_t connection_id, bool syncing,
                                 uint32_t now_ms) noexcept {
    if (connection_id != link.connection_id || syncing) link.busy_ms = now_ms;
    link.connection_id = connection_id;
    return connection_id != 0u && now_ms - link.busy_ms >= HOME_ASSISTANT_SETTLE_MS;
}

// A lamp is told every change of its decision at once. After a start it is also told the current decision, once, as
// soon as Home Assistant is ready and whatever the switch shows (#2121). The same holds for a command that went out
// while Home Assistant was not ready (#2190): it may be lost, so the lamp is told once more, with the decision of that
// moment, unless a person holds the lamp by hand. Nothing compares the lamp with its decision and repeats in a loop:
// that would fight a person's own switch.
struct LampCommand {
    bool pending = true;
};
inline bool lamp_command_due(LampCommand& lamp, bool want_on, bool switch_on, bool ready, bool held) noexcept {
    if (want_on != switch_on) {
        lamp.pending = !ready;
        return true;
    }
    if (!lamp.pending || !ready) return false;
    lamp.pending = false;
    return !held;
}
