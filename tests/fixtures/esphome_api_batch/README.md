# ESPHome upstream API test fixtures

`2026.11.1/` and `2026.12.3/` hold the exact unmodified upstream sources of the ESPHome releases that the
build-time correction is bound to (`RELEASES` in `firmware/components/api_batch_patch/patch.py`, which has their
SHA-256), plus the selected callers the native tests compile (`list_entities.cpp`, `list_entities.h`). They are test
fixtures only. Upstream: https://github.com/esphome/esphome, folders `esphome/components/api`, `esphome/core` and
`esphome/components/esp32` at the tag of the release.

What the correction changes, and what it only verifies because upstream already guarantees it, is written at
`RELEASES`. `2026.12.3/` also has `entity_base.h`, `entity_base.cpp` and `preferences.cpp`, for the stored settings
(`../esphome_settings/README.md`).

# Licence

Every source file in `2026.11.1/` and `2026.12.3/` (the `.h` and `.cpp` files) is an unmodified copy of ESPHome C++ runtime code, which ESPHome publishes
under the GNU General Public License version 3; ESPHome's Python code is MIT.
`LICENSE-ESPHOME` is the exact upstream ESPHome licence file (identical at the
2026.11.1 and 2026.12.3 tags), carrying both licence texts. Upstream:
https://github.com/esphome/esphome/blob/2026.12.3/LICENSE
