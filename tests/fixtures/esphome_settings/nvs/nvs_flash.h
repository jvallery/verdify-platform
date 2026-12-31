#pragma once
// ESP-IDF 5.5.4's settings storage in a file ($SETTINGS_FILE): one line for each entry, with its type. Writing a key
// with another type replaces the old entry, unless CONFIG_NVS_LEGACY_DUP_KEYS_COMPATIBILITY keeps both.
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <string>
#include <utility>
#include <vector>
#include "esp_err.h"
#define ESP_ERR_NVS_NOT_FOUND 0x1102
#define ESP_ERR_NVS_TYPE_MISMATCH 0x1103
#define ESP_ERR_NVS_NOT_ENOUGH_SPACE 0x1105
#define ESP_ERR_NVS_INVALID_LENGTH 0x110c
#define ESP_ERR_NVS_NO_FREE_PAGES 0x110d
#define ESP_ERR_NVS_NEW_VERSION_FOUND 0x1110
#define NVS_KEY_NAME_MAX_SIZE 16
#define NVS_READWRITE 1
typedef uint32_t nvs_handle_t;
struct NvsFile {
  std::map<std::pair<std::string, std::string>, std::vector<uint8_t>> entries;  // (key, type)
  static const char *path() { return std::getenv("SETTINGS_FILE"); }
  NvsFile() {
    std::ifstream in(path());
    std::string key, type;
    for (size_t len; in >> key >> type >> len;) {
      std::vector<uint8_t> data(len);
      for (auto &byte : data) {
        unsigned value;
        in >> value;
        byte = value;
      }
      entries[{key, type}] = data;
    }
  }
  void write() const {
    std::ofstream out(path());
    for (const auto &[id, data] : entries) {
      out << id.first << ' ' << id.second << ' ' << data.size();
      for (unsigned byte : data)
        out << ' ' << byte;
      out << '\n';
    }
  }
};
inline NvsFile &nvs_file() {
  static NvsFile file;
  return file;
}
inline esp_err_t nvs_put(const char *key, const char *type, const void *data, size_t len) {
  auto &entries = nvs_file().entries;
#ifndef CONFIG_NVS_LEGACY_DUP_KEYS_COMPATIBILITY
  std::erase_if(entries, [&](const auto &entry) { return entry.first.first == key; });
#endif
  auto *bytes = static_cast<const uint8_t *>(data);
  entries[{key, type}] = std::vector<uint8_t>(bytes, bytes + len);
  nvs_file().write();
  return ESP_OK;
}
inline esp_err_t nvs_take(const char *key, const char *type, void *data, size_t len) {
  auto found = nvs_file().entries.find({key, type});
  if (found == nvs_file().entries.end())
    return ESP_ERR_NVS_NOT_FOUND;
  std::memcpy(data, found->second.data(), len);
  return ESP_OK;
}
inline esp_err_t nvs_flash_init() { return ESP_OK; }
inline esp_err_t nvs_flash_deinit() { return ESP_OK; }
inline esp_err_t nvs_flash_erase() { std::abort(); }  // No boot of these tests may erase the settings.
inline esp_err_t nvs_erase_all(nvs_handle_t) { std::abort(); }
inline esp_err_t nvs_open(const char *, int, nvs_handle_t *handle) { return *handle = 1, ESP_OK; }
inline void nvs_close(nvs_handle_t) {}
inline esp_err_t nvs_commit(nvs_handle_t) { return ESP_OK; }
inline esp_err_t nvs_get_blob(nvs_handle_t, const char *key, void *out, size_t *len) {
  auto found = nvs_file().entries.find({key, "blob"});
  if (found == nvs_file().entries.end())
    return ESP_ERR_NVS_NOT_FOUND;
  if (out != nullptr && *len < found->second.size())
    return ESP_ERR_NVS_INVALID_LENGTH;
  *len = found->second.size();
  return out == nullptr ? ESP_OK : nvs_take(key, "blob", out, *len);
}
inline esp_err_t nvs_set_blob(nvs_handle_t, const char *key, const void *data, size_t len) {
  return nvs_put(key, "blob", data, len);
}
inline esp_err_t nvs_get_u64(nvs_handle_t, const char *key, uint64_t *out) { return nvs_take(key, "u64", out, 8); }
inline esp_err_t nvs_set_u64(nvs_handle_t, const char *key, uint64_t value) { return nvs_put(key, "u64", &value, 8); }
inline esp_err_t nvs_get_i64(nvs_handle_t, const char *key, int64_t *out) { return nvs_take(key, "i64", out, 8); }
inline esp_err_t nvs_set_i64(nvs_handle_t, const char *key, int64_t value) { return nvs_put(key, "i64", &value, 8); }
