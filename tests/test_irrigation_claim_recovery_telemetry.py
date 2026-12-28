"""Native claim-recovery log fixtures remain ingestible and wired to production logs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from verdify_schemas.system_infra import ESP32LogRow

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("stage", ["suppressed", "recovered"])
def test_native_claim_recovery_log_is_accepted(stage):
    native = (ROOT / "firmware/test/test_irrigation_program.cpp").read_text()
    literals = re.findall(r'EXPECT_CLAIM_LOG\(\s*[^,]+,\s*"([^"\n]+)"\s*\)', native)
    messages = [message for message in literals if message.startswith(f"claims_clock {stage} ")]
    assert messages, f"Missing native EXPECT_CLAIM_LOG fixture for {stage}"
    for message in messages:
        row = ESP32LogRow.model_validate(
            {"ts": datetime(2026, 11, 1, tzinfo=UTC), "level": "WARNING", "tag": "irrig", "message": message}
        )
        assert row.ts.utcoffset() is not None
        assert (row.level, row.tag, row.message) == ("WARNING", "irrig", message)


def test_claim_recovery_wiring_requires_acquisition_and_emits_warning():
    firmware = (ROOT / "firmware/greenhouse.yaml").read_text()
    callback = firmware.split("    on_time_sync:", 1)[1].split("    on_time:", 1)[0]
    callback = re.sub(r"//[^\n]*", "", callback)
    callback = " ".join(callback.split())
    completed = "const bool completed = esp_sntp_get_sync_status() == SNTP_SYNC_STATUS_COMPLETED;"
    guard = (
        "if (!record_sntp_acquisition(completed, id(sntp_time).now().is_valid(), millis(), "
        "id(sntp_acquired), id(sntp_last_sync_ms))) return;"
    )
    assert callback.count("irr_esp_time_synced(") == 1
    assert callback.index(completed) < callback.index(guard) < callback.index("irr_esp_time_synced(")

    adapter = (ROOT / "firmware/lib/irrigation_engine_esphome.h").read_text()
    synced = adapter.split("inline void irr_esp_time_synced(", 1)[1].split("\n}", 1)[0]
    assert "synced_local_day = verdify_irr::irr_clock_from_epoch(epoch, utc_offset_min).local_day;" in synced
    tick = adapter.split("inline void irr_esp_tick(", 1)[1].split("\n}", 1)[0]
    assert tick.index("in.synced_local_day = g.synced_local_day;") < tick.index("irr_tick(g.eng, in, g.out);")
    assert re.search(
        r"if \(g\.out\.claim_recovery != 0\)\s*\{\s*"
        r"verdify_irr::irr_format_claim_recovery\(g\.out\.claim_recovery,\s*g\.out\.claim_future_day,\s*"
        r"g\.out\.claim_cutoff,\s*g\.text,\s*sizeof\(g\.text\)\);\s*"
        r'ESP_LOGW\("irrig", "%s", g\.text\);',
        tick,
    )
    config = yaml.safe_load((ROOT / "deploy/k8s/overlays/prod/device-write-configmap.yaml").read_text())
    assert config["data"]["ESP32_LOG_LEVEL"] == "WARN"
