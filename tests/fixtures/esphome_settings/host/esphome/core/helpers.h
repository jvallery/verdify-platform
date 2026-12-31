#pragma once
// What the stored settings use of ESPHome's helpers, in its simplest form. The hash is copied from 2026.12.3.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <span>
#include <string>
#include <type_traits>
#include <vector>
namespace esphome {
using std::enable_if_t;
using std::is_trivially_copyable;
template<size_t N> class SmallInlineBuffer {
 public:
  void set(const uint8_t *data, size_t len) { this->data_.assign(data, data + len); }
  const uint8_t *data() const { return this->data_.data(); }
  size_t size() const { return this->data_.size(); }

 private:
  std::vector<uint8_t> data_;
};
template<size_t N> class SmallBufferWithHeapFallback {
 public:
  explicit SmallBufferWithHeapFallback(size_t len) : data_(len) {}
  uint8_t *get() { return this->data_.data(); }

 private:
  std::vector<uint8_t> data_;
};
static constexpr size_t UINT32_MAX_STR_SIZE = 11;
inline char *uint32_to_str_unchecked(char *buf, uint32_t value) {
  char text[UINT32_MAX_STR_SIZE];
  const int len = std::snprintf(text, sizeof(text), "%u", value);
  std::memcpy(buf, text, len);
  return buf + len;
}
inline size_t uint32_to_str(std::span<char, UINT32_MAX_STR_SIZE> buf, uint32_t value) {
  char *end = uint32_to_str_unchecked(buf.data(), value);
  *end = '\0';
  return end - buf.data();
}
constexpr uint32_t FNV1_OFFSET_BASIS = 2166136261UL;
constexpr uint32_t FNV1_PRIME = 16777619UL;
constexpr char to_snake_case_char(char c) { return (c == ' ') ? '_' : (c >= 'A' && c <= 'Z') ? c + ('a' - 'A') : c; }
constexpr char to_sanitized_char(char c) {
  return (c == '-' || c == '_' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) ? c : '_';
}
template<typename ReadByte>
inline uint32_t fnv1_hash_object_id(size_t len, ReadByte read_byte, bool per_code_point = false) {
  uint32_t hash = FNV1_OFFSET_BASIS;
  for (size_t i = 0; i < len; i++) {
    char c = read_byte(i);
    if (per_code_point && (static_cast<uint8_t>(c) & 0xC0) == 0x80)
      continue;  // UTF-8 continuation byte, already counted via its lead byte
    hash *= FNV1_PRIME;
    hash ^= static_cast<uint8_t>(to_sanitized_char(to_snake_case_char(c)));
  }
  return hash;
}
template<typename ReadByte> inline uint32_t fnv1_hash_bytes(size_t len, ReadByte read_byte) {
  uint32_t hash = FNV1_OFFSET_BASIS;
  for (size_t i = 0; i < len; i++) {
    hash *= FNV1_PRIME;
    hash ^= static_cast<uint8_t>(read_byte(i));
  }
  return hash;
}
}  // namespace esphome
