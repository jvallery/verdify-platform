"""Selected-source ownership counters on each reviewed ESPHome: partial sends and retained capacity."""

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("owner_patch", ROOT / "firmware/components/api_batch_patch/patch.py")
PATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PATCH)
FIXTURES = ROOT / "tests/fixtures/esphome_api_batch"
each_release = pytest.mark.parametrize("release", sorted(PATCH.RELEASES))


def strip(text):
    return "\n".join(x for x in text.splitlines() if not x.startswith('#include "') and x != "#pragma once")


def compile_and_run(tmp_path, name, source):
    path = tmp_path / (name + ".cpp")
    path.write_text(source)
    compiler = os.environ.get("CXX") or shutil.which("g++" if sys.platform == "linux" else "clang++")
    assert compiler
    native_flags = ["-fno-pie", "-no-pie"] if sys.platform == "linux" else []
    binary = tmp_path / name
    subprocess.run(
        [
            compiler,
            *native_flags,
            "-std=c++20",
            "-fno-exceptions",
            "-fsanitize=address,undefined",
            "-g",
            str(path),
            "-o",
            str(binary),
        ],
        check=True,
        timeout=60,
    )
    subprocess.run([str(binary)], check=True, timeout=60)


@each_release
def test_selected_source_snapshot_no_allocations_or_mutation(tmp_path, release):
    fixture = FIXTURES / release
    # The exact upstream APIBuffer and send backlog, the patched backlog readback, the fallible
    # DeferredBatch and the frame helper's patched accessors, read by the patched heap and recorder snapshots.
    overflow_h = PATCH.transform(
        "components/api/api_overflow_buffer.h", (fixture / "api_overflow_buffer.h").read_text()
    )
    helper = PATCH.transform("components/api/api_frame_helper.h", (fixture / "api_frame_helper.h").read_text())
    accessors = ""
    for signature in [
        "  size_t rx_capacity_bytes()",
        "  size_t overflow_allocated_bytes()",
        "  size_t overflow_pending_bytes()",
        "  size_t overflow_count()",
    ]:
        start, end = PATCH.function_span(helper, signature)
        accessors += helper[start:end] + "\n"
    server_h = PATCH.transform("components/api/api_server.h", (fixture / "api_server.h").read_text())
    snapshot = (ROOT / "firmware/components/api_batch_patch/api_heap_snapshot.inc").read_text()
    assert snapshot in server_h
    source = (
        r"""
#include <algorithm>
#include <array>
#include <cassert>
#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <new>
#include <span>
#include <type_traits>
#include <vector>
// ESPHome's helper, which 2026.12 uses for the length of a queued message.
template<typename T> T encode_value_le(const uint8_t *bytes) { return T(bytes[0] | (bytes[1] << 8)); }
#include <sys/types.h>
#include <sys/uio.h>
#define USE_API
#define USE_EVENT
#define API_MAX_SEND_QUEUE 8
#define ESPHOME_ALWAYS_INLINE __attribute__((always_inline))
static size_t new_calls = 0, alloc_calls = 0;
void *operator new(size_t n) { ++new_calls; auto *p = std::malloc(n); if (!p) std::abort(); return p; }
void *operator new[](size_t n) { return ::operator new(n); }
void operator delete(void *p) noexcept { std::free(p); }
void operator delete[](void *p) noexcept { std::free(p); }
void operator delete(void *p, size_t) noexcept { std::free(p); }
void operator delete[](void *p, size_t) noexcept { std::free(p); }
void *counting_realloc(void *p, size_t n) { ++alloc_calls; return ::realloc(p, n); }
namespace esphome {
template<typename T> struct RAMDeleter { void operator()(T *p) const { ::free(p); } };
template<typename T> struct RAMDeleter<T[]> { void operator()(T *p) const { ::free(p); } };
template<typename T> using RAMUniquePtr = std::unique_ptr<T, RAMDeleter<T>>;
template<class T> struct RAMAllocator {
  T *reallocate(T *p, size_t n) { ++alloc_calls; return static_cast<T *>(::realloc(p, n * sizeof(T))); }
};
namespace socket {
struct Socket {
  std::vector<uint8_t> bytes;
  ssize_t next = 99999;
  ssize_t write(const void *p, size_t n) {
    if (next <= 0) { errno = EAGAIN; return next; }
    size_t sent = std::min(n, static_cast<size_t>(next));
    auto *s = static_cast<const uint8_t *>(p);
    bytes.insert(bytes.end(), s, s + sent);
    return sent;
  }
};
}  // namespace socket
}  // namespace esphome
"""
        + strip((fixture / "api_buffer.h").read_text())
        + "\n"
        + strip((fixture / "api_buffer.cpp").read_text())
        + "\n"
        + strip(overflow_h)
        + "\n"
        + strip((fixture / "api_overflow_buffer.cpp").read_text())
        + r"""
struct EntityBase {};
struct EventResponse { static constexpr uint16_t MESSAGE_TYPE = 99; };
#define realloc counting_realloc
"""
        + PATCH.replacement_batch()
        + r"""
#undef realloc
struct APIConnection {
  enum class ActiveIterator { NONE, LIST_ENTITIES, INITIAL_STATE };
  struct Flags { bool remove{false}; } flags_;
  ActiveIterator active_iterator_{ActiveIterator::NONE};
  DeferredBatch deferred_batch_;
  uint32_t verdify_connection_id_{0};
  struct Helper {
    const char *client_name_{"Home Assistant 2026.11.1"};
    const char *get_client_name() const { return client_name_; }
    esphome::api::APIBuffer rx_buf_;
    esphome::api::APIOverflowBuffer overflow_buf_;
"""
        + accessors
        + r"""
  };
  std::unique_ptr<Helper> helper_;
};
struct Server {
  esphome::api::APIBuffer shared_write_buffer_;
  std::array<std::unique_ptr<APIConnection>, 20> clients;
  size_t n{0};
  auto active_clients() const { return std::span(clients.data(), n); }
"""
        + snapshot
        + r"""
};
int main() {
  Server server;
  auto empty = server.heap_snapshot(); assert(empty.peers == 0 && empty.shared_bytes == 0);
  assert(server.shared_write_buffer_.resize(1390)); server.shared_write_buffer_.clear();
  // Peer creation/removal is synthetic; the snapshot reads the exact upstream backlog and APIBuffer
  // implementations and the fallible DeferredBatch.
  for (size_t i = 0; i < 20; ++i) {
    server.clients[i] = std::make_unique<APIConnection>();
    server.clients[i]->helper_ = std::make_unique<APIConnection::Helper>();
  }
  server.n = 20;
  auto &a = *server.clients[0], &b = *server.clients[1];
  a.active_iterator_ = APIConnection::ActiveIterator::LIST_ENTITIES;
  b.flags_.remove = true;
  EntityBase entities[620];
  for (auto &entity : entities) assert(a.deferred_batch_.add_item(&entity, 1, 20));
  a.deferred_batch_.remove_front(610);
  assert(b.helper_->rx_buf_.resize(500)); b.helper_->rx_buf_.clear();
  unsigned char bytes[100]{}; iovec iov{bytes, 100};
  assert(a.helper_->overflow_buf_.enqueue_iov(&iov, 1, 100, 0));   // 100 unsent
  assert(b.helper_->overflow_buf_.enqueue_iov(&iov, 1, 100, 20));  // 80 unsent after a partial write
  esphome::socket::Socket sock; sock.next = 30;
  a.helper_->overflow_buf_.try_drain(&sock);  // 70 unsent
  const size_t before_alloc = alloc_calls, before_new = new_calls;
  const auto *items = a.deferred_batch_.items;
  // Review GL-1: the recorder among the clients, by its Hello name; the oldest of several, never a removed one.
  for (size_t i = 0; i < 20; ++i) server.clients[i]->verdify_connection_id_ = uint32_t(100 + i);
  auto is_rec = [](const char *n) { return std::strcmp(n, "verdify-ingestor") == 0; };
  assert(server.recorder_snapshot(+is_rec).connection_id == 0);
  b.helper_->client_name_ = "verdify-ingestor";  // removed: not the recorder
  a.helper_->client_name_ = "verdify-ingestor";
  server.clients[7]->helper_->client_name_ = "verdify-ingestor";
  for (size_t repeat = 0; repeat < 10000; ++repeat) {
    auto rec = server.recorder_snapshot(+is_rec);
    assert(rec.connection_id == 100 && rec.syncing == 1 && rec.batch_items == 10);
    assert(rec.pending_bytes == 70 && rec.pending_bytes == a.helper_->overflow_pending_bytes());
    assert(rec.overflow_bytes == 256 && rec.overflow_bytes == a.helper_->overflow_allocated_bytes());
    auto out = server.heap_snapshot();
    assert(out.peers == 20 && out.removing == 1 && out.syncing == 1);
    assert(out.overflow_entries == 2);
    assert(out.overflow_bytes == 2 * 256);  // one contiguous backlog per peer, its retained storage
    assert(out.pending_bytes == 150 && out.batch_items == 10);
    assert(out.batch_bytes == 1024 * sizeof(DeferredBatch::BatchItem));
    assert(out.rx_bytes == 500 && out.shared_bytes == 1390);
  }
  assert(alloc_calls == before_alloc && new_calls == before_new);
  assert(a.deferred_batch_.items == items && a.deferred_batch_.size() == 10);
  // A drain sends every byte but keeps the backlog's storage; release() returns it.
  sock.next = 99999; a.helper_->overflow_buf_.try_drain(&sock);
  b.helper_->overflow_buf_.try_drain(&sock);
  auto sent = server.heap_snapshot();
  assert(sent.overflow_entries == 0 && sent.pending_bytes == 0 && sent.overflow_bytes == 2 * 256);
  a.helper_->overflow_buf_.release(); b.helper_->overflow_buf_.release();
  a.deferred_batch_.clear(); a.deferred_batch_.release_buffer();
  b.helper_->rx_buf_.release();
  a.flags_.remove = true;
  { auto rec = server.recorder_snapshot(+is_rec); assert(rec.connection_id == 107 && rec.syncing == 0 && rec.batch_items == 0); }
  a.flags_.remove = false;
  auto drained = server.heap_snapshot();
  assert(drained.overflow_entries == 0 && drained.overflow_bytes == 0 && drained.pending_bytes == 0);
  assert(drained.batch_bytes == 0 && drained.rx_bytes == 0 && drained.shared_bytes == 1390);
  for (auto &client : server.clients) client.reset(); server.n = 0;
  auto removed = server.heap_snapshot(); assert(removed.peers == 0 && removed.shared_bytes == 1390);
  server.shared_write_buffer_.release(); assert(server.heap_snapshot().shared_bytes == 0);
}
"""
    )
    compile_and_run(tmp_path, "heap-owner", source)


@each_release
def test_new_header_sources_exact_and_idempotent(release):
    # The snapshot's headers: exact upstream bytes in, exact reviewed bytes out.
    for name in [
        "components/api/api_buffer.h",
        "components/api/api_frame_helper.h",
        "components/api/api_server.h",
        "components/api/api_overflow_buffer.h",
    ]:
        upstream, reviewed = PATCH.RELEASES[release][name]
        raw = (FIXTURES / release / Path(name).name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == upstream
        patched = PATCH.transform(name, raw.decode()).encode()
        assert hashlib.sha256(patched).hexdigest() == (reviewed or upstream)


def test_counter_logs_only_existing_snapshot_events():
    config = (ROOT / "firmware/greenhouse.yaml").read_text()
    controls = (ROOT / "firmware/greenhouse/controls.yaml").read_text()
    assert config.count("heap_snapshot()") == 1
    # The 15-minute heap_profile log. The gap log's replay gate reads the recorder's own connection through
    # recorder_snapshot() (review GL-1), in the control pass (liveness) and the 250 ms pump (the gate); both
    # snapshots are allocation-free and read-only.
    assert controls.count("heap_snapshot()") == 1
    assert controls.count("recorder_snapshot(gap_log::is_recorder_client)") == 2
    assert controls.count("gap_log::ReplayConditions c;") == 1
    assert "return heap_kb < 15.0f;" in config
    assert "gh_take_control_loop_overrun_count()" in controls
    for text in [config, controls]:
        assert "api_pending_b=%u" in text and "api_shared_b=%u" in text


def test_the_wifi_driver_takes_at_most_16_buffers_each_way():
    # ESP-IDF's default of 32 each way can take more than the whole free heap on a link that stalls (#2121).
    config = (ROOT / "firmware/greenhouse.yaml").read_text()
    options = config.split("    sdkconfig_options:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    for way in ("RX", "TX"):
        assert f'      CONFIG_ESP_WIFI_DYNAMIC_{way}_BUFFER_NUM: "16"' in options
