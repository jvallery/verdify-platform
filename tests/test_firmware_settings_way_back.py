"""An update from ESPHome 2026.11 to 2026.12, and the way back, keep the controller's stored settings.

The builds use the exact sources of both releases. Every run of one is a boot on the same storage.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "tests/fixtures/esphome_settings"
GUARDED = ROOT / "tests/fixtures/esphome_api_batch/2026.12.3"
SPEC = importlib.util.spec_from_file_location("settings_patch", ROOT / "firmware/components/api_batch_patch/patch.py")
PATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PATCH)

KEEP_FORM = "CONFIG_NVS_LEGACY_DUP_KEYS_COMPATIBILITY"
# Globals of every size the firmware stores: a bool, a uint16, a float or int, eight bytes and a record.
GLOBALS = {"101": "01", "102": "3412", "103": "0000a842", "104": "0102030405060708", "105": "ab" * 60}
CHANGED = {"101": "00", "102": "7856", "103": "00005c42", "104": "1112131415161718", "105": "cd" * 60}
# Restored switches of firmware/greenhouse/hardware.yaml and tunables.yaml: a fertilizer valve and an operator switch.
VALVE, OUT_OF_SERVICE = "Mister • West Wall (Fert.)", "GL Main Out Of Service"

OLD_ENTITY = """
// 2026.11.1 has the hash of an entity's name from its code generator.
namespace esphome {
struct EntityBase {
  explicit EntityBase(std::string name) : name_(std::move(name)) {}
  ESPPreferenceObject make_entity_preference_(size_t size, uint32_t version) {
    auto read = [this](size_t i) { return this->name_[i]; };
    return global_preferences->make_preference(size, fnv1_hash_object_id(this->name_.size(), read, true) ^ version);
  }
  std::string name_;
};
}  // namespace esphome
"""


def new_entity(header: str) -> str:
    """The parts of 2026.12.3's EntityBase that choose the key of a stored setting, from its own sources."""
    source = (GUARDED / "entity_base.cpp").read_text()
    keys = header[header.index("  uint32_t entity_preference_key_(") : header.index("  ProgmemStringRef name_;")]
    reader = source[
        source.index("namespace {\n// Reads name byte") : source.index("void EntityBase::configure_entity_")
    ]
    body = source[source.index("uint32_t EntityBase::calc_old_object_id_hash_()") :]
    body = body[
        : body.index("ESPPreferenceObject EntityBase::make_entity_preference_(size_t size, uint32_t version, bool")
    ]
    return (
        """
namespace esphome {
struct ProgmemStringRef {
  std::string text;
  const char *progmem_ptr() const { return this->text.data(); }
  size_t size() const { return this->text.size(); }
};
inline uint8_t progmem_read_byte(const uint8_t *at) { return *at; }
"""
        + reader
        + """
struct EntityBase {
  explicit EntityBase(std::string name) : name_{std::move(name)} {
    this->entity_key_ = fnv1_hash_bytes(this->name_.size(), name_reader(this->name_));
  }
  ESPPreferenceObject make_entity_preference_(size_t size, uint32_t version);
"""
        + keys
        + """
  ProgmemStringRef name_;
  uint32_t entity_key_{};
  struct { bool has_own_name{true}; } flags_;
};
"""
        + body
        + "}  // namespace esphome\n"
    )


def build(folder: Path, release: str, entity: str, *defines: str) -> Path:
    folder.mkdir()
    (folder / "entity.inc").write_text(entity)
    sources = SETTINGS / release / "esphome"
    preferences = {
        "2026.11.1": [sources / "components/esp32/preferences.cpp"],
        "2026.12.3": [GUARDED / "preferences.cpp", sources / "core/preferences.cpp"],
    }[release]
    # preferences.cpp includes "preferences.h" from its own folder.
    local = folder / "esp32_preferences.cpp"
    shutil.copyfile(preferences[0], local)
    includes = [folder, sources.parent, sources / "components/esp32", SETTINGS / "host"]
    # NVS_FLASH: another settings storage in place of the stand-in, for a comparison (README.md of the fixtures).
    storage = os.environ.get("NVS_FLASH", f"-I{SETTINGS / 'nvs'}").split()
    subprocess.run(
        [
            os.environ.get("CXX") or shutil.which("g++") or "clang++",
            "-std=c++20",
            "-g",
            "-DUSE_ESP32",
            "-DUSE_PREFERENCE_KEY_LOOKUP",
            *(f"-D{name}" for name in defines),
            *(f"-I{path}" for path in includes),
            SETTINGS / "host/boot.cpp",
            local,
            *preferences[1:],
            *storage,
            "-o",
            folder / "boot",
        ],
        check=True,
        timeout=120,
    )
    return folder / "boot"


@pytest.fixture(scope="module")
def builds(tmp_path_factory):
    folder = tmp_path_factory.mktemp("builds")
    header = (GUARDED / "entity_base.h").read_text()
    return {
        "2026.11": build(folder / "old", "2026.11.1", OLD_ENTITY),
        "2026.12": build(
            folder / "new", "2026.12.3", new_entity(PATCH.transform("core/entity_base.h", header)), KEEP_FORM
        ),
        "2026.12 as published": build(folder / "published", "2026.12.3", new_entity(header)),
    }


@pytest.fixture
def boot(builds, tmp_path):
    env = {**os.environ, "SETTINGS_FILE": str(tmp_path / "settings")}

    def run(name, save=None, load=()):
        steps = [f"save:{key}:{value}" for key, value in (save or {}).items()]
        steps += [f"load:{key}:{size}" for key, size in load]
        done = subprocess.run([builds[name], *steps], env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.split()

    return run


def sizes(values):
    return [(key, len(value) // 2) for key, value in values.items()]


def test_every_setting_survives_the_update_the_way_back_and_the_next_update(boot):
    first = {**GLOBALS, VALVE: "01", OUT_OF_SERVICE: "00"}
    second = {**CHANGED, VALVE: "00", OUT_OF_SERVICE: "01"}
    everything = sizes(first)
    boot("2026.11", save=first)
    assert boot("2026.12", load=everything) == list(first.values())
    # Changed under the new build: the old one goes on with these values, not with older or initial ones.
    boot("2026.12", save=second)
    assert boot("2026.11", load=everything) == list(second.values())
    boot("2026.11", save=first)
    assert boot("2026.12", load=everything) == list(first.values())


def test_as_published_2026_12_loses_settings_on_the_way_back(boot):
    """Why the correction and the option exist. When this fails, upstream has changed: review both again."""
    boot("2026.11", save={**GLOBALS, VALVE: "01"})
    assert boot("2026.12 as published", load=sizes(GLOBALS)) == list(GLOBALS.values())
    boot("2026.12 as published", load=[(VALVE, 1)])
    boot("2026.12 as published", save={**CHANGED, VALVE: "00"})
    # Up to eight bytes: unreadable for the old build. The valve: open again, as before the update.
    assert boot("2026.11", load=sizes(CHANGED)) == ["initial"] * 4 + [CHANGED["105"]]
    assert boot("2026.11", load=[(VALVE, 1)]) == ["01"]


def test_the_firmware_keeps_the_old_form():
    config = (ROOT / "firmware/greenhouse.yaml").read_text()
    assert re.findall(rf"^      {KEEP_FORM}: (.*)$", config, re.M) == ['"y"']
    assert f"!defined({KEEP_FORM})" in (GUARDED / "preferences.cpp").read_text()
