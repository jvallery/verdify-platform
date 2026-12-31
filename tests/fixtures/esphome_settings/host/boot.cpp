// One boot of a build: opens the stored settings and does what the arguments say, in their order. A global has a number
// as its key, an entity its name.
//   save:<key>:<hex>  load:<key>:<bytes>    load prints the value, or "initial" when nothing is stored
#include "esphome/core/log.h"
#include "esphome/core/preferences.h"
#include "nvs_flash.h"
#include <string>
#include <vector>
#include "entity.inc"  // esphome::EntityBase of this release, made by the test

int main(int argc, char **argv) {
  esphome::esp32::setup_preferences();
  for (int i = 1; i < argc; i++) {
    const std::string step = argv[i];
    const size_t first = step.find(':'), last = step.rfind(':');
    const std::string key = step.substr(first + 1, last - first - 1), value = step.substr(last + 1);
    const bool save = step.substr(0, first) == "save";
    const size_t len = save ? value.size() / 2 : std::stoul(value);
    esphome::EntityBase entity(key);
    auto pref = key.find_first_not_of("0123456789") == std::string::npos
                    ? esphome::global_preferences->make_preference(len, std::stoul(key), true)
                    : entity.make_entity_preference_(len, 0);
    std::vector<uint8_t> data(len);
    if (save) {
      for (size_t at = 0; at < len; at++)
        data[at] = std::stoul(value.substr(2 * at, 2), nullptr, 16);
      if (!pref.save(data.data(), len))
        return 1;
    } else if (!pref.load(data.data(), len)) {
      std::puts("initial");
    } else {
      for (uint8_t byte : data)
        std::printf("%02x", byte);
      std::puts("");
    }
  }
  return esphome::global_preferences->sync() ? 0 : 1;
}
