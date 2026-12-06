"""Guarded source correction for the ESPHome DeferredBatch allocation abort.

Patch only reviewed generated API batching/overflow sources before compilation. Each
reviewed ESPHome release (2026.6.5, 2026.11.1) has its own table, selected by the
ESPHOME_VERSION in src/esphome/core/version.h. Unknown source or release fails closed,
including partially patched files; original/patched hashes identify exact provenance.
This is not a global allocator override or protocol change.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

SOURCE_DIR = Path(__file__).parent if "__file__" in globals() else None
UPSTREAM_VERSION = "2026.6.5"
UPSTREAM_HASHES = {
    "api_server.h": "bae9b6416cd3e64310a1129d5518d8d987bd9191dc9c23f8fb7824f5c1e141a5",
    "api_frame_helper.h": "a6f3ca95be6bdebc3a4c5c3bdf552af299b90a43cb22c19ad32e13923d6fb196",
    "api_buffer.h": "bcd26cc82a5009c02276eff38dde24dd92e72890b696552492adc24a64aad7e9",
    "api_overflow_buffer.cpp": "81f7be6e141f043660ca87b7a1a81918caab4105d8968782880e3d02664e7cd6",
    "api_overflow_buffer.h": "d0692231e9f63d237836c3a784f092a2abeeacef45fa04856768d0336cce8b94",
    "api_connection.h": "43e5f3718d37a0aa153f49ece2f96e96de60ef839363fc9c9c97b6d1525cfdd3",
    "api_connection.cpp": "dc923e04b1e18e43661ce02e1af98d959cb9414c51587c872478fc0b8d524517",
}


CORE_UPSTREAM_HASH = "46bbeb1c1c6ac0e688677da9317a16a6293fe0ba6720d7cd26585b892a764615"
CORE_PATCHED_HASH = "d3f6d94a8e7b8f0cde0a107cba885e3f433cc0971b8e712220f8e3117a921220"


def transform_iterator(text: str) -> str:
    return replace_once(
        text,
        "  bool completed() const { return this->state_ == IteratorState::NONE; }",
        "  bool completed() const { return this->state_ == IteratorState::NONE; }\n"
        "  // State+index observes progress without changing layout or completion semantics.\n"
        "  uint32_t progress_token() const { return (static_cast<uint32_t>(this->state_) << 16) | this->at_; }",
    )


def replacement_batch() -> str:
    return (SOURCE_DIR / "patches/deferred_batch.inc").read_text()


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise ValueError("ESPHome API patch context mismatch")
    return text.replace(old, new, 1)


def function_span(text: str, signature: str) -> tuple[int, int]:
    start = text.index(signature)
    brace = text.index("{", start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return start, end


def guard_entry(text: str, signature: str, result: str = "") -> str:
    start, end = function_span(text, signature)
    body = text[start:end]
    brace = body.index("{") + 1
    body = body[:brace] + f"\n  if (this->flags_.remove)\n    return{result};\n" + body[brace:]
    return text[:start] + body + text[end:]


def guard_after_call(text: str, signature: str, call: str) -> str:
    start, end = function_span(text, signature)
    body = text[start:end]
    indent = call[: len(call) - len(call.lstrip())]
    body = replace_once(body, call, call + f"\n{indent}if (this->flags_.remove)\n{indent}  return;")
    return text[:start] + body + text[end:]


def transform(name: str, text: str) -> str:
    if name == "api_buffer.h":
        return replace_once(
            text,
            "  size_t size() const { return this->size_; }",
            "  size_t capacity_bytes() const { return this->capacity_; }\n"
            "  size_t size() const { return this->size_; }",
        )
    if name == "api_frame_helper.h":
        return replace_once(
            text,
            "  // Release excess memory from internal buffers after initial sync",
            "  size_t rx_capacity_bytes() const { return this->rx_buf_.capacity_bytes(); }\n"
            "  size_t overflow_allocated_bytes() const { return this->overflow_buf_.allocated_bytes(); }\n"
            "  size_t overflow_pending_bytes() const { return this->overflow_buf_.pending_bytes(); }\n"
            "  size_t overflow_count() const { return this->overflow_buf_.count(); }\n"
            "  // Release excess memory from internal buffers after initial sync",
        )
    if name == "api_server.h":
        return replace_once(
            text,
            "  // Get reference to shared buffer for API connections",
            (SOURCE_DIR / "patches/api_heap_snapshot.inc").read_text()
            + "\n  // Get reference to shared buffer for API connections",
        )
    if name == "api_connection.h":
        text = replace_once(text, "#include <vector>", "#include <cstdlib>\n#include <cstring>\n#include <type_traits>")
        text = replace_once(
            text,
            "  bool is_marked_for_removal() const { return this->flags_.remove; }",
            "  bool is_marked_for_removal() const { return this->flags_.remove; }\n"
            "  // Verdify gap log (review GL-1): a unique id per connection object, never reused (an address can be);\n"
            "  // APIServer::recorder_snapshot() reports the recorder's, so a reconnect is a new replay session.\n"
            "  static uint32_t next_verdify_connection_id_() {\n"
            "    static uint32_t last = 0;\n"
            "    return ++last == 0 ? ++last : last;\n"
            "  }\n"
            "  uint32_t verdify_connection_id_{next_verdify_connection_id_()};",
        )
        start = text.index("  // Generic batching mechanism for both state updates and entity info")
        end = text.index("\n  };", start) + len("\n  };")
        text = text[:start] + replacement_batch().rstrip() + text[end:]
        return replace_once(
            text,
            "    this->deferred_batch_.add_item(entity, message_type, estimated_size, aux_data_index);",
            "    if (this->flags_.remove ||\n"
            "        !this->deferred_batch_.add_item(entity, message_type, estimated_size, aux_data_index)) {\n"
            "      this->on_fatal_error();\n"
            "      return false;  // No completion/freshness may be inferred from an unqueued state.\n"
            "    }",
        )
    if name == "api_connection.cpp":
        text = replace_once(
            text,
            "  this->deferred_batch_.add_item_front(entity, message_type, estimated_size);",
            "  if (this->flags_.remove || !this->deferred_batch_.add_item_front(entity, message_type, estimated_size)) {\n"
            "    this->on_fatal_error();\n"
            "    return false;\n"
            "  }",
        )
        text = replace_once(
            text,
            "  while (!iterator.completed() && (this->deferred_batch_.size() - initial_size) < max_batch) {",
            "  while (!this->flags_.remove && !iterator.completed() &&\n"
            "         (this->deferred_batch_.size() - initial_size) < max_batch) {",
        )
        text = replace_once(
            text,
            "    iterator.advance();",
            "    const uint32_t before = iterator.progress_token();\n"
            "    iterator.advance();\n"
            "    // A direct service/completion send may return false without enqueueing.\n"
            "    // Preserve its index and return to controls/WDT instead of retrying forever.\n"
            "    if (iterator.progress_token() == before)\n"
            "      break;",
        )
        # OOM is terminal for this peer: no later callback, iterator flush,
        # completion, or connection-loop phase may encode/allocate afterwards.
        for signature, result in [
            ("bool APIConnection::send_message_smart_", " false"),
            ("void APIConnection::loop()", ""),
            ("void APIConnection::process_active_iterator_()", ""),
            ("void APIConnection::finalize_iterator_sync_()", ""),
            ("void APIConnection::process_iterator_batch_", ""),
            ("void APIConnection::process_batch_()", ""),
        ]:
            text = guard_entry(text, signature, result)
        text = guard_after_call(text, "void APIConnection::loop()", "    this->process_batch_();")
        text = guard_after_call(text, "void APIConnection::loop()", "    this->process_active_iterator_();")
        text = guard_after_call(text, "void APIConnection::finalize_iterator_sync_()", "    this->process_batch_();")
        text = replace_once(
            text,
            "  // If the batch is full, process it immediately",
            "  if (this->flags_.remove)\n    return;\n\n  // If the batch is full, process it immediately",
        )
        return text
    if name == "api_overflow_buffer.h":
        text = replace_once(
            text,
            "  uint8_t count() const { return this->count_; }",
            "  uint8_t count() const { return this->count_; }\n"
            + (SOURCE_DIR / "patches/api_overflow_snapshot.inc").read_text(),
        )
        text = replace_once(
            text, "#include <cstdint>", "#include <cstdint>\n#include <cstdlib>\n#include <type_traits>"
        )
        text = replace_once(
            text,
            "      delete[] entry->data;\n      delete entry;  // NOLINT(cppcoreguidelines-owning-memory)",
            "      ::free(entry->data);\n      ::free(entry);",
        )
        return replace_once(
            text, "Returns false if the queue is full", "Returns false if the queue is full or allocation fails"
        )
    if name == "api_overflow_buffer.cpp":
        text = replace_once(
            text,
            "  // NOLINTNEXTLINE(cppcoreguidelines-owning-memory)\n"
            "  auto *entry = new Entry{new uint8_t[buffer_size], buffer_size, 0};\n"
            "  this->queue_[this->tail_] = entry;",
            "  // Fallible POD storage; neither allocation failure may change the backlog.\n"
            "  static_assert(std::is_trivial_v<Entry>);\n"
            "  auto *entry = static_cast<Entry *>(::malloc(sizeof(Entry)));\n"
            "  if (entry == nullptr)\n"
            "    return false;\n"
            "  auto *data = static_cast<uint8_t *>(::malloc(buffer_size));\n"
            "  if (data == nullptr) {\n"
            "    ::free(entry);\n"
            "    return false;\n"
            "  }\n"
            "  *entry = Entry{data, buffer_size, 0};",
        )
        return replace_once(
            text,
            "  this->tail_ = (this->tail_ + 1) % API_MAX_SEND_QUEUE;",
            "  this->queue_[this->tail_] = entry;\n  this->tail_ = (this->tail_ + 1) % API_MAX_SEND_QUEUE;",
        )
    raise ValueError("unexpected ESPHome patch target")


# ESPHome 2026.11.1: its own upstream hashes, transforms and patched hashes. Paths are
# relative to src/esphome. The guarantees of the 2026.6.5 port hold; where upstream
# 2026.11.1 already provides one, the file stays in the guarded set unchanged
# (upstream hash == patched hash) and that transform is dropped for 2026.11.1 only:
# - Send backlog allocation: APIOverflowBuffer is one contiguous APIBuffer whose
#   reserve()/append() allocate through RAMAllocator (nullptr on exhaustion, never
#   new/abort); enqueue_iov() returns false before any queued message changes, and the
#   frame helper fails that peer. api_overflow_buffer.cpp, api_buffer.cpp and
#   api_frame_helper.cpp are verified, not changed;
#   api_overflow_buffer.h gains only the snapshot readback.
# - Iterator progress: ComponentIterator::try_advance() stops at a refused step and
#   retries it on the next pass, so component_iterator.h/.cpp are verified, not changed.
# - APIBuffer exposes capacity(), so api_buffer.h is verified, not changed.
# DeferredBatch moved to api_deferred_batch.h (still std::vector push_back), which
# joins the guarded set and gets the fallible POD batch.
UPSTREAM_VERSION_2026_11_1 = "2026.11.1"
UPSTREAM_HASHES_2026_11_1 = {
    "components/api/api_server.h": "54e979d754ae848de30b8924f1ba8b8fd023ebc45429af03fb8ceab922700dbe",
    "components/api/api_frame_helper.h": "5d82b60e19a8b0f9417baaec4f5234172466df2588e6e27a90f5f23f995155ba",
    "components/api/api_buffer.h": "9394e09cf1d6c48656d5729fb4230f6bf84c8c83b47b751d6c3e4344854a1f22",
    "components/api/api_overflow_buffer.cpp": "e815698e8070e831b3730efef9522415fb25b4c1dd3899bf4e191226a1dbd75c",
    "components/api/api_overflow_buffer.h": "30af5c1e7a2f05a2065a838bdf5eed6fefb14bb629294f8da4b3289755d107f9",
    "components/api/api_deferred_batch.h": "3be63b8dd40be9655139865c8bda6235521e02da2ed0e5e5361c06fcb1ec0933",
    "components/api/api_connection.h": "5d870d40e9873faab826484c94da6304e92c73985c453bc85e1b38720f721bb2",
    "components/api/api_connection.cpp": "4b52da2f3481ac5902c4a5d6af70c32ba7e8367f1c84dbf2885a9f36d10ea1a5",
    "core/component_iterator.h": "79177bb2ae03abe60604f9b6885bb235147bd86423a499fdbe072fad1cdcde4e",
    # Verified only: the definitions behind the two upstream guarantees above.
    "components/api/api_buffer.cpp": "95cd13117c3b8936762223f91830196e5e6013f2f92a5ec4e4df3026b92edc68",
    "components/api/api_frame_helper.cpp": "23b5eb69fe3047643d4636000fd7bfba28714704215c59c96f0f3fc770fd580e",
    "core/component_iterator.cpp": "fda240e0dcdf738659fe68b649604375529c71d6c61b0e2d8f09691f1e209c55",
}


def replacement_batch_2026_11_1() -> str:
    return (SOURCE_DIR / "patches/deferred_batch_2026_11_1.inc").read_text()


def transform_2026_11_1(name: str, text: str) -> str:
    if name in (
        "components/api/api_buffer.h",
        "components/api/api_buffer.cpp",
        "components/api/api_frame_helper.cpp",
        "components/api/api_overflow_buffer.cpp",
        "core/component_iterator.h",
        "core/component_iterator.cpp",
    ):
        return text  # Guarantee provided upstream; verified by hash only.
    if name == "components/api/api_frame_helper.h":
        return replace_once(
            text,
            "  // Release excess memory from internal buffers after initial sync",
            "  size_t rx_capacity_bytes() const { return this->rx_buf_.capacity(); }\n"
            "  size_t overflow_allocated_bytes() const { return this->overflow_buf_.allocated_bytes(); }\n"
            "  size_t overflow_pending_bytes() const { return this->overflow_buf_.pending_bytes(); }\n"
            "  size_t overflow_count() const { return this->overflow_buf_.count(); }\n"
            "  // Release excess memory from internal buffers after initial sync",
        )
    if name == "components/api/api_server.h":
        return replace_once(
            text,
            "  // Get reference to shared buffer for API connections",
            (SOURCE_DIR / "patches/api_heap_snapshot_2026_11_1.inc").read_text()
            + "\n  // Get reference to shared buffer for API connections",
        )
    if name == "components/api/api_overflow_buffer.h":
        return replace_once(
            text,
            "  bool empty() const { return this->count_ == 0; }",
            "  bool empty() const { return this->count_ == 0; }\n"
            + (SOURCE_DIR / "patches/api_overflow_snapshot_2026_11_1.inc").read_text().rstrip("\n"),
        )
    if name == "components/api/api_deferred_batch.h":
        text = replace_once(text, "#include <vector>", "#include <cstdlib>\n#include <cstring>\n#include <type_traits>")
        if text.count("// Generic batching mechanism for both state updates and entity info") != 1:
            raise ValueError("ESPHome API patch context mismatch")
        start = text.index("// Generic batching mechanism for both state updates and entity info")
        end = text.index("\n};\n", start) + len("\n};")
        return text[:start] + replacement_batch_2026_11_1().rstrip() + text[end:]
    if name == "components/api/api_connection.h":
        text = replace_once(
            text,
            "  bool is_marked_for_removal() const { return this->flags_.remove; }",
            "  bool is_marked_for_removal() const { return this->flags_.remove; }\n"
            "  // Verdify gap log (review GL-1): a unique id per connection object, never reused (an address can be);\n"
            "  // APIServer::recorder_snapshot() reports the recorder's, so a reconnect is a new replay session.\n"
            "  static uint32_t next_verdify_connection_id_() {\n"
            "    static uint32_t last = 0;\n"
            "    return ++last == 0 ? ++last : last;\n"
            "  }\n"
            "  uint32_t verdify_connection_id_{next_verdify_connection_id_()};",
        )
        return replace_once(
            text,
            "    this->deferred_batch_.add_item(entity, message_type, estimated_size, aux_data_index);",
            "    if (this->flags_.remove)\n"
            "      return false;  // Nothing is queued for a peer marked for removal.\n"
            "    if (!this->deferred_batch_.add_item(entity, message_type, estimated_size, aux_data_index)) {\n"
            "      this->fatal_out_of_memory_();\n"
            "      return false;  // No completion/freshness may be inferred from an unqueued state.\n"
            "    }",
        )
    if name == "components/api/api_connection.cpp":
        text = replace_once(
            text,
            "  this->deferred_batch_.add_item_front(entity, message_type, estimated_size);",
            "  if (this->flags_.remove)\n"
            "    return false;\n"
            "  if (!this->deferred_batch_.add_item_front(entity, message_type, estimated_size)) {\n"
            "    this->fatal_out_of_memory_();\n"
            "    return false;\n"
            "  }",
        )
        # OOM is terminal for this peer: no later callback, iterator pass, flush,
        # completion, or connection-loop phase may encode/allocate afterwards.
        for signature, result in [
            ("bool APIConnection::send_message_smart_", " false"),
            ("void APIConnection::loop()", ""),
            ("void APIConnection::process_active_iterator_()", ""),
            ("void APIConnection::finalize_iterator_sync_()", ""),
            ("void APIConnection::process_iterator_batch_", ""),
            ("void APIConnection::process_batch_()", ""),
        ]:
            text = guard_entry(text, signature, result)
        text = guard_after_call(text, "void APIConnection::loop()", "    this->process_batch_();")
        text = guard_after_call(text, "void APIConnection::loop()", "    this->process_active_iterator_();")
        text = guard_after_call(text, "void APIConnection::finalize_iterator_sync_()", "    this->process_batch_();")
        text = replace_once(
            text,
            "  // Flush immediately once enough is queued (not guaranteed every pass);",
            "  if (this->flags_.remove)\n    return;\n\n"
            "  // Flush immediately once enough is queued (not guaranteed every pass);",
        )
        # An encode that hit OOM mid-batch marks removal; do not write (and so
        # possibly allocate send backlog for) the messages encoded before it.
        return replace_once(
            text,
            "  if (items_processed > 0) {\n    // Add footer space for the last message",
            "  if (this->flags_.remove)\n    return;\n\n"
            "  if (items_processed > 0) {\n    // Add footer space for the last message",
        )
    raise ValueError("unexpected ESPHome patch target")


def esphome_version(project: Path) -> str:
    lines = (project / "src/esphome/core/version.h").read_text().splitlines()
    for version in (UPSTREAM_VERSION, UPSTREAM_VERSION_2026_11_1):
        if f'#define ESPHOME_VERSION "{version}"' in lines:
            return version
    raise ValueError("ESPHome version mismatch; review the API correction before upgrading")


def apply(project: Path) -> None:
    if esphome_version(project) == UPSTREAM_VERSION_2026_11_1:
        apply_2026_11_1(project)
        return
    targets = project / "src/esphome/components/api"
    prepared = {}
    for name, expected in UPSTREAM_HASHES.items():
        path = targets / name
        data = path.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        # Repeated PlatformIO compile may see our exact prior output. Never
        # accept an arbitrary marker or unknown upstream/partially edited file.
        patched_digest = PATCHED_HASHES[name]
        if actual == patched_digest:
            continue
        if actual != expected:
            raise ValueError(f"ESPHome{UPSTREAM_VERSION} API upstream hash mismatch: {name}")
        patched = transform(name, data.decode()).encode()
        if hashlib.sha256(patched).hexdigest() != patched_digest:
            raise ValueError("source-owned API patch output hash mismatch")
        prepared[path] = patched
    iterator = project / "src/esphome/core/component_iterator.h"
    current = iterator.read_bytes()
    digest = hashlib.sha256(current).hexdigest()
    if digest != CORE_PATCHED_HASH:
        if digest != CORE_UPSTREAM_HASH:
            raise ValueError("ESPHome iterator upstream hash mismatch")
        patched = transform_iterator(current.decode()).encode()
        if hashlib.sha256(patched).hexdigest() != CORE_PATCHED_HASH:
            raise ValueError("source-owned iterator output hash mismatch")
        prepared[iterator] = patched
    for path, data in prepared.items():
        path.write_bytes(data)
    print(f"Verified Verdify fallible DeferredBatch/overflow patch for ESPHome{UPSTREAM_VERSION}")


def apply_2026_11_1(project: Path) -> None:
    root = project / "src/esphome"
    prepared = {}
    # Verify every guarded file before writing any: a mismatch leaves the tree untouched.
    for name, expected in UPSTREAM_HASHES_2026_11_1.items():
        path = root / name
        data = path.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        # Repeated PlatformIO compile may see our exact prior output. Never
        # accept an arbitrary marker or unknown upstream/partially edited file.
        patched_digest = PATCHED_HASHES_2026_11_1[name]
        if actual == patched_digest:
            continue
        if actual != expected:
            raise ValueError(f"ESPHome{UPSTREAM_VERSION_2026_11_1} API upstream hash mismatch: {name}")
        patched = transform_2026_11_1(name, data.decode()).encode()
        if hashlib.sha256(patched).hexdigest() != patched_digest:
            raise ValueError("source-owned API patch output hash mismatch")
        prepared[path] = patched
    for path, data in prepared.items():
        path.write_bytes(data)
    print(f"Verified Verdify fallible DeferredBatch/overflow patch for ESPHome{UPSTREAM_VERSION_2026_11_1}")


# Bound to the exact reviewed patch bytes. Updated only with focused tests.
PATCHED_HASHES = {
    "api_buffer.h": "6c5b083ae0b491eea76d01c71b1f3fbb55d73e8dadcb26559dd6e237261f1948",
    "api_frame_helper.h": "5c16bfe0f51ec1c3afe233d0e54abb716193f2fcf4756ea6d41fd34779bd7966",
    "api_server.h": "f10f6422eb4b7346936909af09823cacce90e2705a089c7378ad67fbf1dfbbdd",
    "api_overflow_buffer.cpp": "370db5e67ad5c4145e6f1f7d93558a1502cb9680064f4cf28bbdae511d289003",
    "api_overflow_buffer.h": "efe581f47eacaa5edd12914cacc112b5f02f99c0f3df89f6b65fe950bce266f8",
    "api_connection.h": "d440d47068e314d6372e7e1295837bf0803b42959ae2e526257411ab7c041390",
    "api_connection.cpp": "29c45da79cf5d6a8c3db0eb1c91f4997ed6c04fc0bc83687d4e200a542fbde9d",
}

# ESPHome 2026.11.1 patched bytes; a verified-only file keeps its upstream hash.
PATCHED_HASHES_2026_11_1 = {
    "components/api/api_server.h": "51478e7a3614cda45779fcf4fe2e27de5bf70197e394199bcc7d99e74d643a8e",
    "components/api/api_frame_helper.h": "2982d5ff4b76d7b85d63c17161c3e9edbd76688bf2c5a4ecb363e956b7d6f668",
    "components/api/api_buffer.h": UPSTREAM_HASHES_2026_11_1["components/api/api_buffer.h"],
    "components/api/api_overflow_buffer.cpp": UPSTREAM_HASHES_2026_11_1["components/api/api_overflow_buffer.cpp"],
    "components/api/api_overflow_buffer.h": "dae5514c3cc728030d859b19c311c502378663d002039b451db6e857fbdec31c",
    "components/api/api_deferred_batch.h": "1175829f739c55a33c50ff53ee380274b701d9e3827e2ba07c1a6a676cc94427",
    "components/api/api_connection.h": "f6d21ebcc0d4448f24370ec739a2e452582349508dd74f7a98b0519941045256",
    "components/api/api_connection.cpp": "f74148ed9b21e62844ae97eee3701b813ef3fc1d974f5813a89a2090ae76ec6e",
    "core/component_iterator.h": UPSTREAM_HASHES_2026_11_1["core/component_iterator.h"],
    "components/api/api_buffer.cpp": UPSTREAM_HASHES_2026_11_1["components/api/api_buffer.cpp"],
    "components/api/api_frame_helper.cpp": UPSTREAM_HASHES_2026_11_1["components/api/api_frame_helper.cpp"],
    "core/component_iterator.cpp": UPSTREAM_HASHES_2026_11_1["core/component_iterator.cpp"],
}

if "Import" in globals():
    Import("env")  # noqa: F821 — PlatformIO/SCons supplied, no runtime device API.
    project = Path(env.subst("$PROJECT_DIR"))  # noqa: F821
    SOURCE_DIR = project.resolve().parents[2]  # firmware/.esphome/build/greenhouse
    apply(project)
elif __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=Path)
    apply(parser.parse_args().project)
