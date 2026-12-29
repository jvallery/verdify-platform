/*
 * test_running_alone.cpp — host tests for phase 2 of the climate refactor, "running alone"
 * (firmware/lib/running_alone.h and the greenhouse_logic.h rules it changes).
 *
 * Compile: g++ -std=c++17 -I lib -o test/test_running_alone test/test_running_alone.cpp
 */

#include "greenhouse_logic.h"
#include "sntp_acquisition.h"
#include "probe_validity.h"
#include "heap_diagnostics.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

static int tests_passed = 0;
static int tests_failed = 0;

#define TEST(name)                                                         \
    static void test_##name();                                             \
    static struct Register_##name {                                        \
        Register_##name() { test_registry.push_back({#name, test_##name}); } \
    } reg_##name;                                                          \
    static void test_##name()

#define ASSERT_EQ(a, b) do { if ((a) != (b)) { printf("  FAIL: %s != %s (line %d)\n", #a, #b, __LINE__); tests_failed++; return; } } while (0)
#define ASSERT_TRUE(x) do { if (!(x)) { printf("  FAIL: %s (line %d)\n", #x, __LINE__); tests_failed++; return; } } while (0)
#define ASSERT_FALSE(x) ASSERT_TRUE(!(x))
#define ASSERT_NEAR(a, b, eps) ASSERT_TRUE(std::fabs((a) - (b)) <= (eps))
#define PASS() tests_passed++

struct TestEntry { const char* name; void (*fn)(); };
static std::vector<TestEntry> test_registry;

using namespace running_alone_k;

// The house band's anchors as the controller held them on 2026-11-16 (SR, SM, SS, MID):
// the corridor they give is 60.7 to 83.8 F and 0.74 to 1.29 kPa (plan 4.9).
static const BandAnchors kTempLow = {66.0f, 72.0f, 68.0f, 60.7f};
static const BandAnchors kTempHigh = {76.0f, 83.8f, 80.0f, 71.0f};
static const BandAnchors kVpdLow = {0.80f, 0.90f, 0.85f, 0.74f};
static const BandAnchors kVpdHigh = {1.20f, 1.29f, 1.25f, 1.10f};

TEST(trust_flag_needs_a_completed_sync_since_this_boot) {
    // After any boot sntp_acquired starts false (restore_value: no). A soft reset keeps the
    // ESP32's clock valid (RULINGS C3), and the startup callback for that retained clock is
    // not a completed sync: the band does not trust it.
    bool acquired = false;
    uint32_t last_sync_ms = 0;
    ASSERT_FALSE(record_sntp_acquisition(false, true, 1500u, acquired, last_sync_ms));
    ASSERT_FALSE(sntp_acquisition_valid(acquired, /*rtc_valid=*/true, /*failed=*/false));
    ASSERT_TRUE(select_band_source(true, sntp_acquisition_valid(acquired, true, false)) == BandSource::kCorridor);
    // A power cut: no clock at all. Still the corridor.
    ASSERT_TRUE(select_band_source(true, sntp_acquisition_valid(acquired, false, false)) == BandSource::kCorridor);
    // A time server answers: the curve.
    ASSERT_TRUE(record_sntp_acquisition(true, true, 90000u, acquired, last_sync_ms));
    ASSERT_TRUE(select_band_source(true, sntp_acquisition_valid(acquired, true, false)) == BandSource::kOnchipCurve);
    // An hour without a valid clock (sntp_failed) drops the trust again.
    ASSERT_TRUE(select_band_source(true, sntp_acquisition_valid(acquired, true, true)) == BandSource::kCorridor);
    // The pushed legacy band does not depend on the clock.
    ASSERT_TRUE(select_band_source(false, false) == BandSource::kDispatcherLegacy);
    ASSERT_TRUE(select_band_source(false, true) == BandSource::kDispatcherLegacy);
    PASS();
}

TEST(band_source_names_are_the_published_values) {
    ASSERT_EQ(std::string(band_source_name(BandSource::kOnchipCurve)), std::string("onchip_curve"));
    ASSERT_EQ(std::string(band_source_name(BandSource::kCorridor)), std::string("corridor"));
    ASSERT_EQ(std::string(band_source_name(BandSource::kDispatcherLegacy)), std::string("dispatcher_legacy"));
    PASS();
}

TEST(corridor_is_the_lowest_and_highest_anchor_of_each_edge) {
    const BandCorridor c = band_corridor(kTempLow, kTempHigh, kVpdLow, kVpdHigh);
    ASSERT_NEAR(c.temp_low, 60.7f, 1e-4f);
    ASSERT_NEAR(c.temp_high, 83.8f, 1e-4f);
    ASSERT_NEAR(c.vpd_low, 0.74f, 1e-6f);
    ASSERT_NEAR(c.vpd_high, 1.29f, 1e-6f);
    ASSERT_NEAR(c.temp_target, 0.5f * (60.7f + 83.8f), 1e-4f);
    ASSERT_NEAR(c.vpd_target, 0.5f * (0.74f + 1.29f), 1e-6f);
    // Whichever anchor holds the extreme.
    const BandCorridor d = band_corridor({59.0f, 70.0f, 71.0f, 72.0f}, {80.0f, 79.0f, 90.0f, 70.0f},
                                         {0.9f, 0.5f, 0.9f, 0.9f}, {1.0f, 1.0f, 1.0f, 1.6f});
    ASSERT_NEAR(d.temp_low, 59.0f, 1e-4f);
    ASSERT_NEAR(d.temp_high, 90.0f, 1e-4f);
    ASSERT_NEAR(d.vpd_low, 0.5f, 1e-6f);
    ASSERT_NEAR(d.vpd_high, 1.6f, 1e-6f);
    PASS();
}

TEST(corridor_contains_the_curve_at_every_phase) {
    // The corridor is the widest band the anchors allow: at no solar phase does the curve
    // ask for a low edge below it or a high edge above it... at the anchors themselves.
    const BandCorridor c = band_corridor(kTempLow, kTempHigh, kVpdLow, kVpdHigh);
    for (float phase : {0.0f, 1.0f, 2.0f, 3.0f}) {
        ASSERT_TRUE(band_value_at_phase(kTempLow, phase) >= c.temp_low - 1e-4f);
        ASSERT_TRUE(band_value_at_phase(kTempHigh, phase) <= c.temp_high + 1e-4f);
        ASSERT_TRUE(band_value_at_phase(kVpdLow, phase) >= c.vpd_low - 1e-6f);
        ASSERT_TRUE(band_value_at_phase(kVpdHigh, phase) <= c.vpd_high + 1e-6f);
    }
    PASS();
}

static float median_of(std::vector<float> v) { return wall_median(v.data(), int(v.size())); }

TEST(house_reading_is_the_median_of_the_valid_wall_probes) {
    // #2184. The second probe stands in heated air, 12 F above the others.
    ASSERT_NEAR(median_of({68.4f, 80.4f, 67.2f, 69.0f}), 68.7f, 1e-4f);  // four: the mean of the middle two
    ASSERT_EQ(median_of({80.4f, 67.2f, 69.0f}), 69.0f);                  // three: the middle one
    ASSERT_NEAR(median_of({80.4f, 67.2f}), 73.8f, 1e-4f);                // two: their mean
    ASSERT_EQ(median_of({80.4f}), 80.4f);                                // one: itself
    ASSERT_TRUE(std::isnan(median_of({})));                              // none: no reading, never 0
    std::vector<float> walls = {67.2f, 68.4f, 69.0f, 80.4f};             // whichever probe stands where
    do {
        ASSERT_NEAR(median_of(walls), 68.7f, 1e-4f);
    } while (std::next_permutation(walls.begin(), walls.end()));
    // However far the one probe runs away, up or down, the house stays inside the other three.
    for (float wrong : {-40.0f, 60.0f, 68.5f, 80.4f, 500.0f}) {
        const float house = median_of({68.4f, wrong, 67.2f, 69.0f});
        ASSERT_TRUE(house >= 67.2f && house <= 69.0f);
    }
    PASS();
}

// The house reading of release 1b062c2f (2026.12.23.0945), copied word for word. One probe above 2.5 kPa beside three
// normal ones must steer the house exactly as it did there. A release that means to change the house reading changes
// this copy in the same commit.
namespace release_1b062c2f {
inline float wall_median(float* v, int n) noexcept {
    if (n < 1) return NAN;
    for (int i = 1; i < n; ++i) {
        const float x = v[i];
        int j = i;
        for (; j > 0 && x < v[j - 1]; --j) v[j] = v[j - 1];
        v[j] = x;
    }
    return 0.5f * (v[(n - 1) / 2] + v[n / 2]);
}
inline IndoorReading wall_reading(float avg_temp_f, float avg_rh_pct, float avg_vpd_kpa, float avg_dew_point_f) noexcept {
    const float rh = humidity_reading_pct(avg_rh_pct, running_alone_k::WALL_RH_SATURATION_MAX_PCT);
    if (!std::isfinite(rh)) return {avg_temp_f, NAN, NAN, NAN, IndoorSource::kWall, false};
    const bool measured = rh == avg_rh_pct;
    const float vpd = measured && std::isfinite(avg_vpd_kpa) ? avg_vpd_kpa : indoor_vpd_kpa(avg_temp_f, rh);
    const float dp = measured && std::isfinite(avg_dew_point_f) ? avg_dew_point_f : dew_point_magnus_f(avg_temp_f, rh);
    return {avg_temp_f, rh, vpd, dp, IndoorSource::kWall, true};
}
}  // namespace release_1b062c2f

TEST(house_reading_with_a_dry_south_wall_equals_release_1b062c2f) {
    auto same = [](float a, float b) { return (std::isnan(a) && std::isnan(b)) || a == b; };
    int compared = 0;
    for (float south_t : {70.0f, 78.0f, 86.0f, 95.0f})
        for (float south_rh : {15.0f, 30.0f, 45.0f, 60.0f})
            for (float t : {57.0f, 64.0f, 71.0f})
                for (float rh : {45.0f, 58.0f, 72.0f, 101.0f})
                    for (int missing = -1; missing < 4; ++missing) {
                        const float T[4] = {t, south_t, t + 1.5f, t + 3.0f};
                        const float H[4] = {rh, south_rh, rh - 2.0f, rh - 5.0f};
                        float now[3][4], was[3][4];
                        int n = 0;
                        for (int k = 0; k < 4; ++k) {
                            if (k == missing) continue;
                            now[0][n] = was[0][n] = T[k];
                            now[1][n] = was[1][n] = H[k];
                            now[2][n] = was[2][n] = indoor_vpd_kpa(T[k], H[k]);
                            ++n;
                        }
                        float a[3], b[3];
                        for (int q = 0; q < 3; ++q) {
                            a[q] = wall_median(now[q], n);
                            b[q] = release_1b062c2f::wall_median(was[q], n);
                            ASSERT_TRUE(same(a[q], b[q]));
                        }
                        const IndoorReading x = select_indoor_reading(a[0], a[1], a[2], dew_point_magnus_f(a[0], a[1]),
                                                                      true, 80.0f, 40.0f);
                        const IndoorReading y =
                            release_1b062c2f::wall_reading(b[0], b[1], b[2], dew_point_magnus_f(b[0], b[1]));
                        ASSERT_TRUE(same(x.temp_f, y.temp_f) && same(x.rh_pct, y.rh_pct) && same(x.vpd_kpa, y.vpd_kpa));
                        ASSERT_TRUE(same(x.dew_point_f, y.dew_point_f) && x.humidity_valid == y.humidity_valid);
                        ASSERT_TRUE(x.source == y.source);
                        ++compared;
                    }
    ASSERT_EQ(compared, 960);
    // The case this is about: south at 90 F and 3.4 kPa, the others inside the band. The house reads the others.
    float vpd[4] = {1.06f, 3.40f, 0.98f, 1.12f};
    ASSERT_NEAR(wall_median(vpd, 4), 1.09f, 1e-4f);
    PASS();
}

TEST(a_wall_probe_that_comes_and_goes_moves_the_house_by_half_the_middle_gap) {
    // #2184: the step when four valid probes become three, whichever one drops out: half the distance between the
    // middle two (68.4 and 69.0), and never toward the probe in heated air.
    const std::vector<float> walls = {67.2f, 68.4f, 69.0f, 80.4f};
    const float four = median_of(walls);
    for (size_t gone = 0; gone < walls.size(); ++gone) {
        std::vector<float> three = walls;
        three.erase(three.begin() + long(gone));
        ASSERT_NEAR(median_of(three) - four, gone < 2 ? 0.3f : -0.3f, 1e-4f);
    }
    PASS();
}

TEST(wall_probes_are_used_while_their_temperature_is_valid) {
    const IndoorReading r = select_indoor_reading(70.0f, 55.0f, 1.10f, 52.0f, true, 75.0f, 40.0f);
    ASSERT_TRUE(r.source == IndoorSource::kWall && r.humidity_valid);
    ASSERT_NEAR(r.temp_f, 70.0f, 1e-6f);
    ASSERT_NEAR(r.rh_pct, 55.0f, 1e-6f);
    ASSERT_NEAR(r.vpd_kpa, 1.10f, 1e-6f);
    ASSERT_NEAR(r.dew_point_f, 52.0f, 1e-6f);
    ASSERT_FALSE(indoor_reading_degraded(r));
    // Missing VPD or dew-point averages come from the same pair.
    const IndoorReading d = select_indoor_reading(70.0f, 55.0f, NAN, NAN, false, NAN, NAN);
    ASSERT_NEAR(d.vpd_kpa, indoor_vpd_kpa(70.0f, 55.0f), 1e-6f);
    ASSERT_NEAR(d.dew_point_f, dew_point_magnus_f(70.0f, 55.0f), 1e-6f);
    PASS();
}

TEST(wall_humidity_above_100_up_to_110_reads_as_saturation) {
    const IndoorReading r = select_indoor_reading(55.0f, 104.0f, -0.02f, 56.0f, false, NAN, NAN);
    ASSERT_TRUE(r.source == IndoorSource::kWall && r.humidity_valid);
    ASSERT_NEAR(r.rh_pct, 100.0f, 1e-6f);
    ASSERT_NEAR(r.vpd_kpa, 0.0f, 1e-6f);                // from the pair, not the negative average
    ASSERT_NEAR(r.dew_point_f, 55.0f, 1e-3f);           // saturated air: dew point = temperature
    const IndoorReading at110 = select_indoor_reading(55.0f, 110.0f, NAN, NAN, false, NAN, NAN);
    ASSERT_TRUE(at110.humidity_valid);
    const IndoorReading above = select_indoor_reading(55.0f, 110.5f, NAN, NAN, false, NAN, NAN);
    ASSERT_FALSE(above.humidity_valid);
    ASSERT_TRUE(above.source == IndoorSource::kWall);
    ASSERT_FALSE(select_indoor_reading(55.0f, -1.0f, NAN, NAN, false, NAN, NAN).humidity_valid);
    PASS();
}

TEST(case_sensor_alone_runs_on_its_reading_less_the_offset_with_its_own_dew_point) {
    const IndoorReading r = select_indoor_reading(NAN, NAN, NAN, NAN, true, 72.0f, 40.0f);
    ASSERT_TRUE(r.source == IndoorSource::kCase && r.humidity_valid);
    ASSERT_NEAR(r.temp_f, 72.0f - CASE_SENSOR_OFFSET_F, 1e-5f);
    ASSERT_NEAR(CASE_SENSOR_OFFSET_F, 1.6f, 1e-6f);  // RULINGS F2, from the climate law constants
    ASSERT_NEAR(r.vpd_kpa, indoor_vpd_kpa(72.0f, 40.0f), 1e-6f);
    ASSERT_NEAR(r.dew_point_f, dew_point_magnus_f(72.0f, 40.0f), 1e-6f);  // the case air's own (M1)
    ASSERT_TRUE(indoor_reading_degraded(r));  // VPD-chasing holds, as today

    PASS();
}

TEST(case_temperature_without_case_humidity_keeps_temperature_control) {
    // review-1703 minor 4: a valid case temperature with no case humidity is not a fault.
    const IndoorReading r = select_indoor_reading(NAN, NAN, NAN, NAN, true, 62.0f, NAN);
    ASSERT_TRUE(r.source == IndoorSource::kCase && !r.humidity_valid);
    PASS();
}

TEST(case_sensor_is_used_only_while_fresh_and_valid) {
    IndoorReading r = select_indoor_reading(NAN, NAN, NAN, NAN, false, 72.0f, 40.0f);  // stale
    ASSERT_TRUE(r.source == IndoorSource::kNone);
    r = select_indoor_reading(NAN, NAN, NAN, NAN, true, 160.0f, 40.0f);  // implausible
    ASSERT_TRUE(r.source == IndoorSource::kNone);
    // An implausible wall average falls to the case sensor.
    r = select_indoor_reading(150.0f, 50.0f, 1.0f, 60.0f, true, 72.0f, 40.0f);
    ASSERT_TRUE(r.source == IndoorSource::kCase);
    ASSERT_TRUE(probe_sample_fresh(400000u, 100001u, INDOOR_PROBE_STALE_MS));
    ASSERT_FALSE(probe_sample_fresh(400001u, 100001u, INDOOR_PROBE_STALE_MS));
    ASSERT_FALSE(probe_sample_fresh(5000u, 0u, INDOOR_PROBE_STALE_MS));
    PASS();
}

TEST(outdoor_station_first_intake_second_each_with_its_age) {
    const uint32_t now = 1000000u;
    OutdoorReading r = select_outdoor_reading(now, 50.0f, 40.0f, now - 30000u, 52.0f, 35.0f, now - 2000u);
    ASSERT_TRUE(r.source == OutdoorSource::kStation);
    ASSERT_NEAR(r.temp_f, 50.0f, 1e-6f);
    ASSERT_EQ(r.age_s, 30u);
    ASSERT_NEAR(r.dew_point_f, dew_point_magnus_f(50.0f, 40.0f), 1e-6f);
    ASSERT_EQ(std::string(outdoor_source_name(r.source)), std::string("station"));
    r = select_outdoor_reading(now, 50.0f, 40.0f, now - 600000u, 52.0f, 35.0f, now - 2000u);
    ASSERT_TRUE(r.source == OutdoorSource::kIntake);
    ASSERT_NEAR(r.temp_f, 52.0f, 1e-6f);
    ASSERT_EQ(r.age_s, 2u);
    ASSERT_EQ(std::string(outdoor_source_name(r.source)), std::string("intake"));
    r = select_outdoor_reading(now, 50.0f, 40.0f, now - 599999u, 52.0f, 35.0f, now - 2000u);
    ASSERT_TRUE(r.source == OutdoorSource::kStation);
    r = select_outdoor_reading(now, 50.0f, NAN, now - 1000u, 52.0f, 35.0f, now - 2000u);
    ASSERT_TRUE(r.source == OutdoorSource::kIntake);
    r = select_outdoor_reading(now, 50.0f, 40.0f, 0u, 52.0f, 35.0f, now - 2000u);
    ASSERT_TRUE(r.source == OutdoorSource::kIntake);
    r = select_outdoor_reading(now, 50.0f, 40.0f, now - 700000u, 52.0f, 35.0f, now - 600000u);
    ASSERT_TRUE(r.source == OutdoorSource::kNone);
    ASSERT_TRUE(std::isnan(r.temp_f) && std::isnan(r.rh_pct) && std::isnan(r.dew_point_f));
    ASSERT_EQ(r.age_s, OUTDOOR_AGE_NONE_S);
    ASSERT_FALSE(outdoor_data_fresh(r.age_s));
    ASSERT_EQ(std::string(outdoor_source_name(r.source)), std::string("none"));
    r = select_outdoor_reading(5000u, 50.0f, 40.0f, UINT32_MAX - 4999u, NAN, NAN, 0u);  // wrap-safe
    ASSERT_TRUE(r.source == OutdoorSource::kStation);
    ASSERT_EQ(r.age_s, 10u);
    PASS();
}

TEST(one_weather_station_counts_until_it_is_silent) {
    StationLock lock;
    ASSERT_FALSE(station_accept(lock, nullptr, 1000u));
    ASSERT_FALSE(station_accept(lock, "", 1000u));
    ASSERT_FALSE(station_accept(lock, "a-serial-that-is-far-too-long", 1000u));
    ASSERT_TRUE(station_accept(lock, "roof", 1000u));
    ASSERT_FALSE(station_accept(lock, "other", 2000u));
    ASSERT_TRUE(station_accept(lock, "roof", 61000u));
    ASSERT_FALSE(station_accept(lock, "other", 661000u));  // silent for 600 s: still the station
    ASSERT_TRUE(station_accept(lock, "other", 661001u));   // longer: the next one takes its place
    ASSERT_FALSE(station_accept(lock, "roof", 662000u));
    StationLock wrap;
    ASSERT_TRUE(station_accept(wrap, "roof", UINT32_MAX - 1000u));
    ASSERT_FALSE(station_accept(wrap, "other", 5000u));  // wrap-safe
    PASS();
}

TEST(weather_station_values_have_a_range) {
    const StationReading good = {10.0f, 50.0f, 40000.0f, 3.0f, 500.0f, 0.5f, 2.0f, 4.0f, 180.0f};
    StationReading r = good;
    ASSERT_TRUE(station_reading_check(r));
    ASSERT_EQ(std::memcmp(&r, &good, sizeof r), 0);
    for (float edge : {0.0f, 100.0f}) {
        r = good;
        r.rh_pct = edge;
        ASSERT_TRUE(station_reading_check(r));
    }
    for (float bad : {NAN, INFINITY, -1.0f, 101.0f}) {
        r = good;
        r.rh_pct = bad;
        ASSERT_FALSE(station_reading_check(r));
    }
    for (float bad : {NAN, -50.1f, 60.1f}) {
        r = good;
        r.temp_c = bad;
        ASSERT_FALSE(station_reading_check(r));
    }
    // Light and wind out of range are no reading; the message still counts.
    float StationReading::*const others[] = {
        &StationReading::lux, &StationReading::uv, &StationReading::solar_w_m2, &StationReading::wind_lull_ms,
        &StationReading::wind_avg_ms, &StationReading::wind_gust_ms, &StationReading::wind_dir_deg};
    for (auto field : others) {
        for (float bad : {NAN, -0.1f, 1.0e6f}) {
            r = good;
            r.*field = bad;
            ASSERT_TRUE(station_reading_check(r));
            ASSERT_TRUE(std::isnan(r.*field));
            ASSERT_NEAR(r.temp_c, good.temp_c, 0.0f);
        }
    }
    PASS();
}

TEST(stale_stamps_are_cleared_so_a_wrap_cannot_revive_them) {
    // review-1703 minor 9: a stamp older than the maximum age is zeroed.
    const uint32_t max_ms = OUTDOOR_MAX_AGE_S * 1000u;
    uint32_t stamp = 1000u;
    expire_sample_stamp(stamp, 1000u + max_ms, max_ms);
    ASSERT_EQ(stamp, 1000u);  // exactly the maximum age: kept (select already ignores it)
    expire_sample_stamp(stamp, 1001u + max_ms, max_ms);
    ASSERT_EQ(stamp, 0u);
    // Once cleared, the source reads as never heard, also 2^32 ms later.
    const OutdoorReading r = select_outdoor_reading(1500u, 50.0f, 40.0f, stamp, NAN, NAN, 0u);
    ASSERT_TRUE(r.source == OutdoorSource::kNone);
    uint32_t fresh = UINT32_MAX - 1000u;  // a fresh stamp across the wrap is kept
    expire_sample_stamp(fresh, 5000u, max_ms);
    ASSERT_EQ(fresh, UINT32_MAX - 1000u);
    PASS();
}

// ── No valid indoor temperature: decision 7, all three branches and their relays ──

static bool relays_eq(const RelayOutputs& a, const RelayOutputs& b) {
    return a.heat1 == b.heat1 && a.heat2 == b.heat2 && a.fan1 == b.fan1 && a.fan2 == b.fan2 && a.fog == b.fog &&
           a.vent == b.vent;
}

TEST(no_indoor_temperature_warm_outdoor_vents_with_the_lead_fan) {
    const float low = 60.7f;  // the corridor's low edge
    ASSERT_TRUE(no_indoor_branch(low, 60u, low) == NoIndoorBranch::kVent);  // at the edge
    ASSERT_TRUE(no_indoor_branch(85.0f, 60u, low) == NoIndoorBranch::kVent);
    ASSERT_TRUE(relays_eq(no_indoor_relays(NoIndoorBranch::kVent, false), {false, false, false, true, false, true}));
    ASSERT_TRUE(relays_eq(no_indoor_relays(NoIndoorBranch::kVent, true), {false, false, true, false, false, true}));
    ASSERT_EQ(std::string(no_indoor_reason(NoIndoorBranch::kVent)), std::string("no_indoor_vent"));
    PASS();
}

TEST(no_indoor_temperature_cold_outdoor_heats_electric_only) {
    const float low = 60.7f;
    ASSERT_TRUE(no_indoor_branch(10.0f, 60u, low) == NoIndoorBranch::kHeat);
    ASSERT_TRUE(no_indoor_branch(-10.0f, 60u, low, NoIndoorBranch::kVent) == NoIndoorBranch::kHeat);
    for (bool lead_is_fan1 : {false, true})  // never the furnace, never the vent
        ASSERT_TRUE(relays_eq(no_indoor_relays(NoIndoorBranch::kHeat, lead_is_fan1),
                              {true, false, false, false, false, false}));
    ASSERT_EQ(std::string(no_indoor_reason(NoIndoorBranch::kHeat)), std::string("no_indoor_heat"));
    PASS();
}

TEST(no_indoor_temperature_and_no_outdoor_reading_turns_every_relay_off) {
    ASSERT_TRUE(no_indoor_branch(70.0f, OUTDOOR_MAX_AGE_S, 60.7f) == NoIndoorBranch::kOff);  // stale
    ASSERT_TRUE(no_indoor_branch(10.0f, OUTDOOR_MAX_AGE_S, 60.7f, NoIndoorBranch::kHeat) == NoIndoorBranch::kOff);
    ASSERT_TRUE(no_indoor_branch(70.0f, OUTDOOR_MAX_AGE_S - 1u, 60.7f) == NoIndoorBranch::kVent);
    ASSERT_TRUE(no_indoor_branch(70.0f, 10u, NAN) == NoIndoorBranch::kOff);
    ASSERT_TRUE(no_indoor_branch(NAN, 10u, 60.7f) == NoIndoorBranch::kOff);
    for (bool lead_is_fan1 : {false, true})
        ASSERT_TRUE(relays_eq(no_indoor_relays(NoIndoorBranch::kOff, lead_is_fan1),
                              {false, false, false, false, false, false}));
    ASSERT_EQ(std::string(no_indoor_reason(NoIndoorBranch::kOff)), std::string("no_indoor_off"));
    PASS();
}

TEST(no_indoor_rule_has_one_degree_of_hysteresis) {
    // RULINGS G5: vent at or above the corridor's low edge; back to heat only below it less 1.0 F.
    const float low = 60.7f;
    ASSERT_TRUE(no_indoor_branch(60.0f, 30u, low, NoIndoorBranch::kVent) == NoIndoorBranch::kVent);
    ASSERT_TRUE(no_indoor_branch(59.7f, 30u, low, NoIndoorBranch::kVent) == NoIndoorBranch::kVent);
    ASSERT_TRUE(no_indoor_branch(59.6f, 30u, low, NoIndoorBranch::kVent) == NoIndoorBranch::kHeat);
    ASSERT_TRUE(no_indoor_branch(60.6f, 30u, low, NoIndoorBranch::kHeat) == NoIndoorBranch::kHeat);
    ASSERT_TRUE(no_indoor_branch(60.7f, 30u, low, NoIndoorBranch::kHeat) == NoIndoorBranch::kVent);
    PASS();
}

TEST(boot_grace_waits_for_all_four_wall_probes_at_most_60_s) {
    // F5: a valid temperature from part of the walls does not end the grace.
    BootGrace g{};
    ASSERT_TRUE(indoor_gate(g, true, false, 3000u) == IndoorGate::kBootWait);
    ASSERT_TRUE(indoor_gate(g, true, false, 19000u) == IndoorGate::kBootWait);
    ASSERT_TRUE(indoor_gate(g, true, true, 20000u) == IndoorGate::kRun);
    // After the grace a probe dropping out changes nothing here (the averages of what is fresh).
    ASSERT_TRUE(indoor_gate(g, true, false, 21000u) == IndoorGate::kRun);
    ASSERT_TRUE(indoor_gate(g, false, false, 22000u) == IndoorGate::kNoIndoor);
    // A probe that never reports: the grace ends at 60 s and the law runs on the others.
    BootGrace h{};
    ASSERT_TRUE(indoor_gate(h, true, false, 59999u) == IndoorGate::kBootWait);
    ASSERT_TRUE(indoor_gate(h, true, false, 60000u) == IndoorGate::kRun);
    // The case probe alone (walls silent) also waits out the grace.
    BootGrace k{};
    ASSERT_TRUE(indoor_gate(k, true, false, 5000u) == IndoorGate::kBootWait);
    PASS();
}

TEST(manual_fan_run_capped_at_15_min_without_a_valid_temperature) {
    // Owner decision V-2. A 60 min Fans press with the probes dead ends 15 min from now.
    const uint32_t now = 100000u, max = running_alone_k::MANUAL_FANS_NO_TEMP_MAX_MS;
    const uint32_t press = manual_override_deadline_ms(now, 60);
    ASSERT_EQ(manual_fans_deadline_capped(press, now, false), now + max);
    // Applied every pass, the cap holds the run's end: it does not move later.
    uint32_t until = press;
    for (uint32_t t = now; t < now + max; t += 1000u) until = manual_fans_deadline_capped(until, t, false);
    ASSERT_EQ(until, now + max);
    ASSERT_FALSE(manual_latch_active(manual_fans_deadline_capped(until, now + max, false), now + max));
    // A run already shorter than the cap, no run, and any run with a valid temperature: unchanged.
    ASSERT_EQ(manual_fans_deadline_capped(now + 600000u, now, false), now + 600000u);
    ASSERT_EQ(manual_fans_deadline_capped(0u, now, false), 0u);
    ASSERT_EQ(manual_fans_deadline_capped(press, now, true), press);
    // millis() wrap: a deadline that wraps to exactly 0 is stored as 1 (0 means no run).
    ASSERT_EQ(manual_fans_deadline_capped(5u * max, uint32_t(0u - max), false), 1u);
    // The probes die mid-run: 15 min from that pass.
    ASSERT_EQ(manual_fans_deadline_capped(press, now + 600000u, false), now + 600000u + max);
    PASS();
}

TEST(every_relay_but_the_furnace_is_available_at_boot) {
    // RULINGS G4: stamp 0 = no edge since this boot. Every relay may start at once except the
    // furnace, which waits one minimum off time after ANY boot.
    for (uint32_t min_off : {60000u, 90000u, 180000u, 300000u}) {
        ASSERT_TRUE(relay_start_allowed(1000u, 0u, min_off, false));
        ASSERT_TRUE(relay_dwell_elapsed(1000u, 0u, min_off));
    }
    ASSERT_FALSE(relay_start_allowed(0u, 0u, 300000u, true));
    ASSERT_FALSE(relay_start_allowed(299999u, 0u, 300000u, true));
    ASSERT_TRUE(relay_start_allowed(300000u, 0u, 300000u, true));
    // After a real OFF edge the minimum off time applies to every relay, wrap-safe.
    ASSERT_FALSE(relay_start_allowed(100000u, 50000u, 180000u, false));
    ASSERT_TRUE(relay_start_allowed(230000u, 50000u, 180000u, false));
    ASSERT_FALSE(relay_start_allowed(1000u, UINT32_MAX - 1000u, 180000u, true));
    ASSERT_TRUE(relay_start_allowed(400000u, 50000u, 300000u, true));
    PASS();
}

// ── 6. Relay starts and run seconds across a restart ─────────────────────

TEST(relay_counters_count_starts_and_run_seconds) {
    RelayCounters c{};
    const bool off[kCountedRelays] = {false, false, false, false, false, false};
    bool on[kCountedRelays] = {true, false, true, false, false, true};
    relay_counters_tick(c, off, on, 1000u);  // heat1, fan1, vent start
    ASSERT_EQ(c.starts[0], 1u);
    ASSERT_EQ(c.starts[2], 1u);
    ASSERT_EQ(c.starts[5], 1u);
    ASSERT_EQ(c.starts[1] + c.starts[3] + c.starts[4], 0u);
    ASSERT_EQ(c.run_s[kFan1Index], 0u);  // fan1 was off over the interval that ended
    for (int i = 0; i < 9; ++i) relay_counters_tick(c, on, on, 250u);
    ASSERT_EQ(c.starts[2], 1u);
    ASSERT_EQ(c.run_s[kFan1Index], 2u);
    ASSERT_EQ(c.run_ms_carry[kFan1Index], 250u);
    ASSERT_EQ(c.run_s[kFan2Index], 0u);
    relay_counters_tick(c, on, off, 750u);  // the last ON interval still counts
    ASSERT_EQ(c.run_s[kFan1Index], 3u);
    ASSERT_EQ(c.run_ms_carry[kFan1Index], 0u);
    relay_counters_tick(c, off, on, 1000u);  // a second start
    ASSERT_EQ(c.starts[2], 2u);
    // Version 2: every relay counts its own seconds, and a relay that is off counts none.
    for (int i = 0; i < kCountedRelays; ++i) {
        RelayCounters one{};
        bool only[kCountedRelays] = {false, false, false, false, false, false};
        only[i] = true;
        relay_counters_tick(one, only, only, 1500u);
        relay_counters_tick(one, only, off, 2500u);
        relay_counters_tick(one, off, off, 60000u);
        for (int j = 0; j < kCountedRelays; ++j) ASSERT_EQ(one.run_s[j], j == i ? 4u : 0u);
        one.run_s[i] = UINT32_MAX - 1u;  // stops at the maximum instead of starting again at 0
        relay_counters_tick(one, only, only, 5000u);
        ASSERT_EQ(one.run_s[i], UINT32_MAX);
    }
    PASS();
}

TEST(relay_counters_payload_is_version_2) {
    // The keys, their order and the version as the host takes them (verdify_schemas/telemetry.py). Every value
    // differs, so a counter under the wrong key shows.
    const uint32_t starts[kCountedRelays] = {11u, 12u, 13u, 14u, 15u, 16u};
    const uint32_t run_s[kCountedRelays] = {21u, 22u, 23u, 24u, 25u, 26u};
    char json[kRelayCountersJsonSize];
    relay_counters_json(relay_counters_restore(starts, run_s), json);
    ASSERT_EQ(std::string(json),
              std::string("{\"v\":2,\"h1\":11,\"h2\":12,\"f1\":13,\"f2\":14,\"fg\":15,\"vt\":16,"
                          "\"f1s\":23,\"f2s\":24,\"h1s\":21,\"h2s\":22,\"fgs\":25,\"vts\":26}"));
    // Every counter at its maximum still fits, whole.
    uint32_t most[kCountedRelays];
    for (uint32_t& m : most) m = UINT32_MAX;
    relay_counters_json(relay_counters_restore(most, most), json);
    ASSERT_EQ(std::strlen(json), sizeof(json) - 1);
    ASSERT_EQ(json[sizeof(json) - 2], '}');
    PASS();
}

TEST(relay_counters_are_saved_at_ten_minutes_then_hourly_and_restored) {
    // review-1703 minor 7: the first copy ten minutes after a boot, then at most hourly.
    ASSERT_FALSE(relay_counters_save_due(599999u, 0u, false));
    ASSERT_TRUE(relay_counters_save_due(600000u, 0u, false));
    ASSERT_FALSE(relay_counters_save_due(600000u + 3599999u, 600000u, true));
    ASSERT_TRUE(relay_counters_save_due(600000u + 3600000u, 600000u, true));
    ASSERT_TRUE(relay_counters_save_due(1000u, UINT32_MAX - 3599000u, true));  // wrap-safe
    // The RAM store the loop and the shutdown hook share starts empty and unrestored.
    RelayCounterStore& store = relay_counter_store();
    ASSERT_FALSE(store.restored || store.saved_since_boot);
    const uint32_t saved_starts[kCountedRelays] = {11u, 2u, 30u, 29u, 7u, 41u};
    const uint32_t saved_run_s[kCountedRelays] = {700000u, 9000u, 86400u, 86000u, 54000u, 120000u};
    store.counters = relay_counters_restore(saved_starts, saved_run_s);
    store.restored = true;
    RelayCounters& c = relay_counter_store().counters;
    ASSERT_EQ(c.starts[0], 11u);
    ASSERT_EQ(c.starts[5], 41u);
    for (int i = 0; i < kCountedRelays; ++i) {
        ASSERT_EQ(c.run_s[i], saved_run_s[i]);
        ASSERT_EQ(c.run_ms_carry[i], 0u);
    }
    const bool off[kCountedRelays] = {false, false, false, false, false, false};
    const bool on[kCountedRelays] = {false, false, false, true, false, true};
    relay_counters_tick(c, off, on, 1000u);
    relay_counters_tick(c, on, on, 5000u);
    ASSERT_EQ(relay_counter_store().counters.starts[3], 30u);
    ASSERT_EQ(relay_counter_store().counters.run_s[kFan2Index], 86005u);
    PASS();
}

TEST(sensor_bus_restarts_after_an_hour_silent_whatever_the_clock) {
    const uint32_t window = 3600u * 1000u;
    ASSERT_FALSE(sensor_bus_restart_due(3700000u, 100000u, window));
    ASSERT_TRUE(sensor_bus_restart_due(3700001u, 100000u, window));
    // No probe since this boot: counted from the boot, so at most once an hour.
    ASSERT_FALSE(sensor_bus_restart_due(3600000u, 0u, window));
    ASSERT_TRUE(sensor_bus_restart_due(3600001u, 0u, window));
    ASSERT_FALSE(sensor_bus_restart_due(100000000u, 99990000u, window));
    // Across the millis() wrap (review-1703 minor 8): unsigned subtraction.
    ASSERT_FALSE(sensor_bus_restart_due(1000u, UINT32_MAX - 1000u, window));
    ASSERT_TRUE(sensor_bus_restart_due(3600000u, UINT32_MAX - 1000u, window));
    PASS();
}

TEST(doubly_blind_restarts_after_10_minutes_then_every_60) {
    DoublyBlindRestart s;
    bool restarted = false;
    // Not judged yet (boot wait): nothing changes, a set flag stays set.
    ASSERT_FALSE(doubly_blind_restart_step(s, restarted, false, true, 1000u));
    ASSERT_FALSE(s.was_blind);
    // Blind from t = 60 s: due only after 10 minutes of it.
    ASSERT_FALSE(doubly_blind_restart_step(s, restarted, true, true, 60000u));
    ASSERT_FALSE(doubly_blind_restart_step(s, restarted, true, true, 60000u + 600000u));
    ASSERT_TRUE(doubly_blind_restart_step(s, restarted, true, true, 60000u + 600001u));
    ASSERT_TRUE(restarted);
    // After the restart (new state, flag kept): 60 minutes, not 10.
    DoublyBlindRestart after;
    ASSERT_FALSE(doubly_blind_restart_step(after, restarted, false, true, 30000u));  // boot wait keeps the flag
    ASSERT_TRUE(restarted);
    ASSERT_FALSE(doubly_blind_restart_step(after, restarted, true, true, 60000u));
    ASSERT_FALSE(doubly_blind_restart_step(after, restarted, true, true, 60000u + 600001u));
    ASSERT_FALSE(doubly_blind_restart_step(after, restarted, true, true, 60000u + 3600000u));
    ASSERT_TRUE(doubly_blind_restart_step(after, restarted, true, true, 60000u + 3600001u));
    ASSERT_TRUE(restarted);
    // X2: one clear sample keeps the 60-minute window (a flapping reading cannot bring back 10 minutes).
    DoublyBlindRestart again;
    ASSERT_FALSE(doubly_blind_restart_step(again, restarted, true, true, 60000u));
    ASSERT_FALSE(doubly_blind_restart_step(again, restarted, true, false, 120000u));
    ASSERT_TRUE(restarted);
    ASSERT_FALSE(doubly_blind_restart_step(again, restarted, true, true, 180000u));
    ASSERT_FALSE(doubly_blind_restart_step(again, restarted, true, true, 180000u + 600001u));
    ASSERT_TRUE(doubly_blind_restart_step(again, restarted, true, true, 180000u + 3600001u));
    // 60 minutes of continuous clear readings restore the 10-minute window; a blind sample restarts that count.
    DoublyBlindRestart cleared;
    ASSERT_TRUE(restarted);
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, false, 0u));
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, false, 3000000u));
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, true, 3060000u));   // blind: count restarts
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, false, 3120000u));
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, false, 3120000u + 3599999u));
    ASSERT_TRUE(restarted);
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, false, 3120000u + 3600000u));
    ASSERT_FALSE(restarted);
    ASSERT_FALSE(doubly_blind_restart_step(cleared, restarted, true, true, 7000000u));
    ASSERT_TRUE(doubly_blind_restart_step(cleared, restarted, true, true, 7000000u + 600001u));
    // X3: a due restart waits while water runs and is retried at the next tick.
    DoublyBlindRestart wet;
    bool r3 = false;
    ASSERT_FALSE(doubly_blind_restart_step(wet, r3, true, true, 0u));
    ASSERT_FALSE(doubly_blind_restart_step(wet, r3, true, true, 600001u, true));
    ASSERT_FALSE(r3);
    ASSERT_TRUE(doubly_blind_restart_step(wet, r3, true, true, 660001u, false));
    ASSERT_TRUE(r3);
    // Across the millis() wrap.
    DoublyBlindRestart wrap;
    bool r2 = false;
    ASSERT_FALSE(doubly_blind_restart_step(wrap, r2, true, true, UINT32_MAX - 1000u));
    ASSERT_FALSE(doubly_blind_restart_step(wrap, r2, true, true, 598000u));
    ASSERT_TRUE(doubly_blind_restart_step(wrap, r2, true, true, 600000u));
    PASS();
}

// The relay chips. A port expander and its switches as the pinned driver has them: one write sends all eight outputs;
// a write that fails is dropped with the warning flag set, and the switch reports the new state; a chip that failed
// its setup gets no write; a switch callback runs only on a change of state.
struct FakeChip {
    uint8_t outputs = 0;   // what the relays really do
    uint8_t commanded = 0;  // the driver's mask, also what the switches report
    bool setup_failed = false, warning = false;
    int drop = 0;          // writes the bus will lose
    int edges = 0, callbacks = 0, writes = 0;
    void set(int bit, bool on) {
        const uint8_t before = commanded;
        commanded = uint8_t(on ? commanded | (1 << bit) : commanded & ~(1 << bit));
        if (commanded != before) callbacks++;
        if (setup_failed) return;
        write();
    }
    void write() {
        writes++;
        warning = drop > 0;
        if (drop > 0) { drop--; return; }
        edges += __builtin_popcount(outputs ^ commanded);
        outputs = commanded;
    }
    bool on(int bit) const { return commanded & (1 << bit); }
    // controls.yaml's send_again(): a chip given up at its setup is set up again once it answers a read.
    void send_again() {
        if (!setup_failed) return set(3, on(3));
        if (drop > 0) { drop--; return; }
        setup_failed = false;
        write();
    }
};

// One control pass in controls.yaml's order: read the flag, switch what is wanted on a change, then the rewrite.
static bool relay_pass(FakeChip& chip, RelayChip& c, uint32_t now_ms, uint8_t wanted) {
    const bool failed = chip.setup_failed || chip.warning;
    for (int bit = 0; bit < 8; bit++) {
        if (chip.on(bit) != bool(wanted & (1 << bit))) chip.set(bit, wanted & (1 << bit));
    }
    if (!relay_chip_step(c, now_ms, failed)) return false;
    chip.send_again();
    return true;
}

TEST(relay_chip_a_lost_command_is_sent_again_in_the_next_pass) {
    FakeChip chip;
    RelayChip c;
    relay_pass(chip, c, 1000u, 0x00);
    relay_pass(chip, c, 2000u, 0x80);
    ASSERT_EQ(chip.outputs, 0x80);
    chip.drop = 1;  // the OFF of a heater is lost: the switch reads OFF, the relay stays closed
    relay_pass(chip, c, 3000u, 0x00);
    ASSERT_EQ(chip.commanded, 0x00);
    ASSERT_EQ(chip.outputs, 0x80);
    const int callbacks = chip.callbacks;
    ASSERT_TRUE(relay_pass(chip, c, 4000u, 0x00));
    ASSERT_EQ(chip.outputs, 0x00);
    ASSERT_EQ(chip.callbacks, callbacks);  // the rewrite runs no callback
    ASSERT_EQ(c.failed_passes, 1u);
    ASSERT_FALSE(relay_pass(chip, c, 5000u, 0x00));
    ASSERT_FALSE(c.down);
    // A chip that lost its supply for a moment reports nothing: the periodic rewrite puts its outputs back.
    relay_pass(chip, c, 6000u, 0x18);
    chip.outputs = 0;
    for (uint32_t t = 7000u; t < 14000u; t += 1000u) ASSERT_FALSE(relay_pass(chip, c, t, 0x18));
    ASSERT_TRUE(relay_pass(chip, c, 14000u, 0x18));
    ASSERT_EQ(chip.outputs, 0x18);
    PASS();
}

TEST(relay_chip_a_rewrite_never_switches_against_the_command) {
    // The rewrite sends what this pass commands, not what was lost: an ON that is no longer wanted never reaches the relay.
    FakeChip chip;
    RelayChip c;
    relay_pass(chip, c, 1000u, 0x00);
    chip.drop = 1;
    relay_pass(chip, c, 2000u, 0x40);
    relay_pass(chip, c, 3000u, 0x00);
    ASSERT_EQ(chip.edges, 0);
    // With nothing lost the relays move exactly as commanded, whatever the rewrites; with losses, never to an output
    // that was not commanded, and they are right in the pass after the bus is back.
    for (const bool lossy : {false, true}) {
        FakeChip bus;
        RelayChip r;
        uint32_t seed = 7u, now = UINT32_MAX - 200000u;  // across the millis() wrap
        uint8_t wanted = 0, last = 0;
        int commanded_edges = 0;
        for (int pass = 0; pass < 20000; pass++, now += 1000u) {
            seed = seed * 1103515245u + 12345u;
            if ((seed >> 16) % 7 == 0) wanted ^= uint8_t(1u << ((seed >> 20) % 8));
            if (lossy && (seed >> 24) % 11 == 0) bus.drop = 1 + int((seed >> 28) % 3);
            commanded_edges += __builtin_popcount(wanted ^ last);
            const uint8_t before = bus.outputs;
            const bool was_clean = bus.drop == 0;
            relay_pass(bus, r, now, wanted);
            ASSERT_EQ((bus.outputs ^ before) & (bus.outputs ^ wanted) & ~(wanted ^ last), 0);  // no move away from the command
            if (was_clean) ASSERT_EQ(bus.outputs, wanted);
            last = wanted;
        }
        if (!lossy) {
            ASSERT_EQ(bus.edges, commanded_edges);
            ASSERT_EQ(r.failed_passes, 0u);
            ASSERT_TRUE(bus.writes > 20000 / 11);
        } else {
            ASSERT_TRUE(r.failed_passes > 100u);
        }
    }
    PASS();
}

TEST(relay_chip_failed_at_setup_gets_the_commanded_outputs_when_it_answers) {
    FakeChip chip;
    RelayChip c;
    chip.outputs = 0x80;  // the furnace was on before the restart, and the chip missed its setup
    chip.setup_failed = true;
    chip.drop = 20;       // and is silent for 20 passes more
    for (uint32_t t = 1; t <= 20; t++) relay_pass(chip, c, t * 1000u, 0x04);
    ASSERT_EQ(chip.outputs, 0x80);
    ASSERT_FALSE(c.down);  // not yet 30 s
    relay_pass(chip, c, 21000u, 0x04);
    ASSERT_EQ(chip.outputs, 0x04);  // in the first pass that it answers, with no restart
    relay_pass(chip, c, 22000u, 0x04);
    ASSERT_FALSE(c.failing);
    PASS();
}

TEST(relay_chip_down_is_reported_and_clears) {
    RelayChip chips[kRelayChips];
    char json[kRelayChipsJsonSize];
    relay_chips_json(chips, json);
    ASSERT_EQ(std::string(json), std::string("{\"v\":1,\"down\":[],\"failed_passes\":[0,0]}"));
    // 29 s of failures and a good write between start the count again.
    for (uint32_t t = 0; t < 30000u; t += 1000u) ASSERT_TRUE(relay_chip_step(chips[1], 5000u + t, true));
    relay_chip_step(chips[1], 35000u, false);
    // Down after 30 s without a break, tried every pass, and up again with the first write it takes.
    for (uint32_t t = 0; t <= 30000u; t += 1000u) {
        ASSERT_EQ(relay_chips_down_mask(chips), 0);
        ASSERT_TRUE(relay_chip_step(chips[1], 36000u + t, true));
    }
    ASSERT_EQ(relay_chips_down_mask(chips), 2);
    relay_chips_json(chips, json);
    ASSERT_EQ(std::string(json), std::string("{\"v\":1,\"down\":[\"0x25\"],\"failed_passes\":[0,61]}"));
    relay_chip_step(chips[1], 67000u, false);
    ASSERT_EQ(relay_chips_down_mask(chips), 0);
    chips[0].down = chips[1].down = true;
    chips[0].failed_passes = chips[1].failed_passes = UINT32_MAX;
    relay_chip_step(chips[0], 68000u, true);
    relay_chips_json(chips, json);
    ASSERT_EQ(std::string(json), std::string("{\"v\":1,\"down\":[\"0x21\",\"0x25\"],\"failed_passes\":[4294967295,4294967295]}"));
    PASS();
}

TEST(relay_chip_restart_only_for_both_and_never_a_loop) {
    ASSERT_FALSE(relay_bus_down(-1) || relay_bus_down(0) || relay_bus_down(1) || relay_bus_down(2));
    ASSERT_TRUE(relay_bus_down(3));
    // A bus that never answers again, over 12 hours: the state is lost at each restart, only the flag is kept.
    bool restarted = false;
    std::vector<uint32_t> at_min;
    uint32_t boot_min = 0;
    DoublyBlindRestart s;
    for (uint32_t m = 1; m <= 720; m++) {
        if (doubly_blind_restart_step(s, restarted, true, relay_bus_down(3), (m - boot_min) * 60000u)) {
            at_min.push_back(m);
            boot_min = m;
            s = DoublyBlindRestart{};
        }
    }
    ASSERT_EQ(at_min.front(), 12u);  // more than 10 minutes after the first tick
    for (size_t i = 1; i < at_min.size(); i++) ASSERT_TRUE(at_min[i] - at_min[i - 1] > 60u);
    ASSERT_TRUE(at_min.size() <= 12u);
    PASS();
}

TEST(humidity_reading_range) {
    ASSERT_NEAR(humidity_reading_pct(55.0f), 55.0f, 1e-6f);
    ASSERT_NEAR(humidity_reading_pct(0.0f), 0.0f, 1e-6f);
    ASSERT_TRUE(std::isnan(humidity_reading_pct(100.5f)));  // the case probe: no saturation band
    ASSERT_NEAR(humidity_reading_pct(100.5f, WALL_RH_SATURATION_MAX_PCT), 100.0f, 1e-6f);
    ASSERT_TRUE(std::isnan(humidity_reading_pct(NAN)));
    ASSERT_TRUE(std::isnan(humidity_reading_pct(INFINITY, WALL_RH_SATURATION_MAX_PCT)));
    ASSERT_TRUE(indoor_temp_valid(-19.9f) && !indoor_temp_valid(-20.0f) && !indoor_temp_valid(140.0f));
    PASS();
}

// Package 2.4 health readings: per-minute windows, each taken (read and reset) by its own sensor.
TEST(health_minute_low_window) {
    GhMinuteLow w;
    ASSERT_EQ(w.take(40000u), 40000u);  // empty window: the publish-time sample
    w.note(30000u);
    w.note(12000u);
    w.note(35000u);
    ASSERT_EQ(w.take(38000u), 12000u);  // the dip between publishes
    ASSERT_EQ(w.take(38000u), 38000u);  // the next window starts fresh
    w.note(50000u);
    ASSERT_EQ(w.take(20000u), 20000u);  // a lower publish-time sample counts too
    PASS();
}

TEST(health_loop_worst_minute_is_its_own_window) {
    gh_take_control_loop_max_us();
    gh_take_control_loop_minute_max_us();
    gh_take_control_loop_overrun_count();
    gh_record_control_loop_duration_us(9000u);
    gh_record_control_loop_duration_us(260000u);
    gh_record_control_loop_duration_us(12000u);
    ASSERT_EQ(gh_take_control_loop_minute_max_us(), 260000u);
    ASSERT_EQ(gh_take_control_loop_minute_max_us(), 0u);  // reset by the take
    gh_record_control_loop_duration_us(15000u);
    ASSERT_EQ(gh_take_control_loop_minute_max_us(), 15000u);
    ASSERT_EQ(gh_take_control_loop_max_us(), 260000u);  // the 15-minute log window is untouched
    ASSERT_EQ(gh_control_loop_last_us(), 15000u);
    ASSERT_EQ(gh_take_control_loop_overrun_count(), 1u);
    PASS();
}

int main() {
    printf("Running %zu running-alone tests\n", test_registry.size());
    for (const auto& t : test_registry) {
        const int before = tests_failed;
        t.fn();
        if (tests_failed != before) printf("  in test %s\n", t.name);
    }
    printf("\n%d passed, %d failed\n", tests_passed, tests_failed);
    return tests_failed == 0 ? 0 : 1;
}
