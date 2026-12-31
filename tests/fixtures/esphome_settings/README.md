# How ESPHome stores settings: fixtures

`2026.11.1/` and `2026.12.3/` hold exact, unmodified ESPHome sources (GNU GPL version 3, like the files in
`../esphome_api_batch/`, whose `LICENSE-ESPHOME` applies here too). `../esphome_api_batch/2026.12.3/` has the rest of
that release's files: `preferences.cpp`, `entity_base.h` and `entity_base.cpp`.

`host/` has small stand-ins for the ESPHome and ESP-IDF headers that those files include, and `boot.cpp`, the program
that `tests/test_firmware_settings_way_back.py` builds with each release. `nvs/` is a stand-in for ESP-IDF's settings
storage. One run of the program is one boot; the storage is a file, so the next run, of either release, finds it.

`nvs/` was compared with the real thing on December 30, 2026: the same test, built on the unmodified `nvs_flash` of
ESP-IDF 5.5.4, gave the same results.
