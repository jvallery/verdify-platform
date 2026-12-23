"""Guarded source correction for the ESPHome DeferredBatch allocation abort.

corrected_sources() makes the corrected API batching/overflow files from the installed
ESPHome's own, for the one reviewed release (2026.11.1). Unknown source or release fails
closed; original/patched hashes identify exact provenance. The component in this folder
puts the files into the build. Run as a program after a compile, this file checks the
sources that were compiled:

    python3 firmware/components/api_batch_patch/patch.py firmware/.esphome/build/greenhouse

This is not a global allocator override or protocol change.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

SOURCE_DIR = Path(__file__).parent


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


# ESPHome 2026.11.1: its upstream hashes, transforms and patched hashes. Paths are
# relative to src/esphome. The guarantees of the retired 2026.6.5 port (removed in #1990)
# hold; where upstream 2026.11.1 already provides one, the file stays in the guarded set unchanged
# (upstream hash == patched hash) and that transform is dropped:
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
    return (SOURCE_DIR / "deferred_batch_2026_11_1.inc").read_text()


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
            (SOURCE_DIR / "api_heap_snapshot_2026_11_1.inc").read_text()
            + "\n  // Get reference to shared buffer for API connections",
        )
    if name == "components/api/api_overflow_buffer.h":
        return replace_once(
            text,
            "  bool empty() const { return this->count_ == 0; }",
            "  bool empty() const { return this->count_ == 0; }\n"
            + (SOURCE_DIR / "api_overflow_snapshot_2026_11_1.inc").read_text().rstrip("\n"),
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


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def corrected_sources(esphome: Path, version: str) -> dict[str, bytes]:
    """The files the correction changes, made from the installed ESPHome in this folder.

    Every guarded file is checked first, so an unknown one leaves nothing half corrected.
    """
    if version != UPSTREAM_VERSION_2026_11_1:
        raise ValueError(f"ESPHome version mismatch: review the API correction before upgrading to {version}")
    corrected = {}
    for name, expected in UPSTREAM_HASHES_2026_11_1.items():
        data = (esphome / name).read_bytes()
        if sha256(data) != expected:
            raise ValueError(f"ESPHome{UPSTREAM_VERSION_2026_11_1} API upstream hash mismatch: {name}")
        patched = transform_2026_11_1(name, data.decode()).encode()
        if sha256(patched) != PATCHED_HASHES_2026_11_1[name]:
            raise ValueError(f"source-owned API patch output hash mismatch: {name}")
        if patched != data:
            corrected[name] = patched
    return corrected


def verify(project: Path) -> None:
    """Refuse a generated project whose API sources are not the corrected ones."""
    for name, expected in PATCHED_HASHES_2026_11_1.items():
        if sha256((project / "src/esphome" / name).read_bytes()) != expected:
            raise ValueError(f"built without the verified API correction: {name}")


# Bound to the exact reviewed patch bytes; updated only with focused tests. A verified-only
# file keeps its upstream hash.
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


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
    print(f"The compiled API sources are the corrected ones of ESPHome {UPSTREAM_VERSION_2026_11_1}")
