"""Guarded source correction for the ESPHome DeferredBatch allocation abort.

corrected_sources() makes the corrected API batching/overflow files from the installed
ESPHome's own, for a reviewed release (RELEASES). Unknown source or release fails
closed; original/patched hashes identify exact provenance. The component in this folder
puts the files into the build. Run as a program after a compile, this file checks the
sources that were compiled:

    python3 firmware/components/api_batch_patch/patch.py firmware/.esphome/build/greenhouse

It also keeps the keys under which ESPHome stores the settings of entities, for the way back.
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


# For each reviewed ESPHome release: the SHA-256 of every guarded upstream file, and of the
# corrected one where the correction changes it. Paths are relative to src/esphome. Two
# releases stand here only while the job image and the release builder move from one to the
# other. Reviewed for both:
# - Send backlog allocation: APIOverflowBuffer is one contiguous APIBuffer whose
#   reserve()/append() allocate through RAMAllocator (nullptr on exhaustion, never
#   new/abort); enqueue_iov() returns false before any queued message changes, and the
#   frame helper fails that peer. api_overflow_buffer.cpp, api_buffer.cpp and
#   api_frame_helper.cpp are verified, not changed;
#   api_overflow_buffer.h gains only the snapshot readback.
# - Iterator progress: ComponentIterator::try_advance() stops at a refused step and
#   retries it on the next pass, so component_iterator.h/.cpp are verified, not changed.
# - APIBuffer exposes capacity(), so api_buffer.h is verified, not changed.
# - DeferredBatch is still a std::vector with push_back: it gets the fallible POD batch.
# New in 2026.12 is how settings are stored, and an update must be able to go back:
# - An entity's setting (the restored switches, valves and lamps included) moves to a key made
#   from its raw name and leaves a copy under the old key. A build of 2026.11 would read that
#   copy, so it would restore the state from before the update. entity_base.h keeps the old key.
# - Small values become integers, which a build of 2026.11 cannot read. That is off by
#   CONFIG_NVS_LEGACY_DUP_KEYS_COMPATIBILITY in greenhouse.yaml; preferences.cpp is verified
#   because that switch is in it.
# Both may go once no build of 2026.11 is kept as the way back (tests/test_firmware_settings_way_back.py).
RELEASES: dict[str, dict[str, tuple[str, str | None]]] = {
    "2026.11.1": {
        "components/api/api_server.h": (
            "54e979d754ae848de30b8924f1ba8b8fd023ebc45429af03fb8ceab922700dbe",
            "51478e7a3614cda45779fcf4fe2e27de5bf70197e394199bcc7d99e74d643a8e",
        ),
        "components/api/api_frame_helper.h": (
            "5d82b60e19a8b0f9417baaec4f5234172466df2588e6e27a90f5f23f995155ba",
            "2982d5ff4b76d7b85d63c17161c3e9edbd76688bf2c5a4ecb363e956b7d6f668",
        ),
        "components/api/api_buffer.h": (
            "9394e09cf1d6c48656d5729fb4230f6bf84c8c83b47b751d6c3e4344854a1f22",
            None,
        ),
        "components/api/api_overflow_buffer.cpp": (
            "e815698e8070e831b3730efef9522415fb25b4c1dd3899bf4e191226a1dbd75c",
            None,
        ),
        "components/api/api_overflow_buffer.h": (
            "30af5c1e7a2f05a2065a838bdf5eed6fefb14bb629294f8da4b3289755d107f9",
            "dae5514c3cc728030d859b19c311c502378663d002039b451db6e857fbdec31c",
        ),
        "components/api/api_deferred_batch.h": (
            "3be63b8dd40be9655139865c8bda6235521e02da2ed0e5e5361c06fcb1ec0933",
            "1175829f739c55a33c50ff53ee380274b701d9e3827e2ba07c1a6a676cc94427",
        ),
        "components/api/api_connection.h": (
            "5d870d40e9873faab826484c94da6304e92c73985c453bc85e1b38720f721bb2",
            "f6d21ebcc0d4448f24370ec739a2e452582349508dd74f7a98b0519941045256",
        ),
        "components/api/api_connection.cpp": (
            "4b52da2f3481ac5902c4a5d6af70c32ba7e8367f1c84dbf2885a9f36d10ea1a5",
            "f74148ed9b21e62844ae97eee3701b813ef3fc1d974f5813a89a2090ae76ec6e",
        ),
        "core/component_iterator.h": (
            "79177bb2ae03abe60604f9b6885bb235147bd86423a499fdbe072fad1cdcde4e",
            None,
        ),
        "components/api/api_buffer.cpp": (
            "95cd13117c3b8936762223f91830196e5e6013f2f92a5ec4e4df3026b92edc68",
            None,
        ),
        "components/api/api_frame_helper.cpp": (
            "23b5eb69fe3047643d4636000fd7bfba28714704215c59c96f0f3fc770fd580e",
            None,
        ),
        "core/component_iterator.cpp": (
            "fda240e0dcdf738659fe68b649604375529c71d6c61b0e2d8f09691f1e209c55",
            None,
        ),
    },
    "2026.12.3": {
        "components/api/api_server.h": (
            "3dd5662da0359b76e6d54fe3f929e1b8067f017f368a557d090238edaa13e461",
            "5be8e634c780256685b38152c80aee0628f99e26a486e3604ed2f981d8fba551",
        ),
        "components/api/api_frame_helper.h": (
            "1494ba187538522dc85f3b936b14a73ed8d0ad44477e41da294e896a39c51414",
            "022dc22ecc353aab11f7567af73fc8525c18c6b7fd29c1c202d931a4f65d242d",
        ),
        "components/api/api_buffer.h": (
            "9394e09cf1d6c48656d5729fb4230f6bf84c8c83b47b751d6c3e4344854a1f22",
            None,
        ),
        "components/api/api_overflow_buffer.cpp": (
            "3a518e6281391696e8dda794b90c17f5ce9c1b561873c577cb349fd56d94c94b",
            None,
        ),
        "components/api/api_overflow_buffer.h": (
            "30af5c1e7a2f05a2065a838bdf5eed6fefb14bb629294f8da4b3289755d107f9",
            "dae5514c3cc728030d859b19c311c502378663d002039b451db6e857fbdec31c",
        ),
        "components/api/api_deferred_batch.h": (
            "3be63b8dd40be9655139865c8bda6235521e02da2ed0e5e5361c06fcb1ec0933",
            "1175829f739c55a33c50ff53ee380274b701d9e3827e2ba07c1a6a676cc94427",
        ),
        "components/api/api_connection.h": (
            "427a16759fbfcb87512f044228e1129283e203613431fdb573fa5733b3786b18",
            "e122e433439d45ba0d4592fb17471f38eebc1dfb2de11a648cd626acc0a67316",
        ),
        "components/api/api_connection.cpp": (
            "4a4f8abbbeee5ea7b421cf05b1ad4957fcab94d5d4ad99c72c07c792679d53fd",
            "34b72ca915ab4efd7e708c3e2e24aba07449374676b521d4b3b2c36feb217763",
        ),
        "core/component_iterator.h": (
            "95db3d9ca49e21babeb9d0a94f38658f1fff123685be12821cd56748e90816bb",
            None,
        ),
        "components/api/api_buffer.cpp": (
            "95cd13117c3b8936762223f91830196e5e6013f2f92a5ec4e4df3026b92edc68",
            None,
        ),
        "components/api/api_frame_helper.cpp": (
            "67d426845437b938496aa1f2077767037fd20b3fce40d7937b5df69741924457",
            None,
        ),
        "core/component_iterator.cpp": (
            "fda240e0dcdf738659fe68b649604375529c71d6c61b0e2d8f09691f1e209c55",
            None,
        ),
        "core/entity_base.h": (
            "100fe018d2f73ddc98524f8941ac7126d9ea8c68b59e7960bdbe50a2abd2a445",
            "c4d8e6f4c40c0cf1fad8b62711be412103590bea14fb7fa4c4145b20e24451ce",
        ),
        "core/entity_base.cpp": (
            "21bf1ae287c61c42805b8bf3a6505e10cb0442bee0a1dc49212f5ce683601c36",
            None,
        ),
        "components/esp32/preferences.cpp": (
            "510c7e68ebbb9237d8d4693f0f10cabebec37cdc9f82af1d40b1d9e3cf011c40",
            None,
        ),
    },
}


def replacement_batch() -> str:
    return (SOURCE_DIR / "deferred_batch.inc").read_text()


def transform(name: str, text: str) -> str:
    if name in (
        "components/api/api_buffer.h",
        "components/api/api_buffer.cpp",
        "components/api/api_frame_helper.cpp",
        "components/api/api_overflow_buffer.cpp",
        "core/component_iterator.h",
        "core/component_iterator.cpp",
        "core/entity_base.cpp",
        "components/esp32/preferences.cpp",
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
            (SOURCE_DIR / "api_heap_snapshot.inc").read_text()
            + "\n  // Get reference to shared buffer for API connections",
        )
    if name == "components/api/api_overflow_buffer.h":
        return replace_once(
            text,
            "  bool empty() const { return this->count_ == 0; }",
            "  bool empty() const { return this->count_ == 0; }\n"
            + (SOURCE_DIR / "api_overflow_snapshot.inc").read_text().rstrip("\n"),
        )
    if name == "components/api/api_deferred_batch.h":
        text = replace_once(text, "#include <vector>", "#include <cstdlib>\n#include <cstring>\n#include <type_traits>")
        if text.count("// Generic batching mechanism for both state updates and entity info") != 1:
            raise ValueError("ESPHome API patch context mismatch")
        start = text.index("// Generic batching mechanism for both state updates and entity info")
        end = text.index("\n};\n", start) + len("\n};")
        return text[:start] + replacement_batch().rstrip() + text[end:]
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
    if name == "core/entity_base.h":
        return replace_once(
            text,
            "    return this->entity_key_ ^ this->device_id_or_zero_();",
            "    return this->old_preference_key_base_();  // Verdify: a build of 2026.11 finds the same setting.",
        )
    raise ValueError("unexpected ESPHome patch target")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def corrected_sources(esphome: Path, version: str) -> dict[str, bytes]:
    """The files the correction changes, made from the installed ESPHome in this folder.

    Every guarded file is checked first, so an unknown one leaves nothing half corrected.
    """
    if version not in RELEASES:
        raise ValueError(f"ESPHome version mismatch: review the API correction before upgrading to {version}")
    corrected = {}
    for name, (upstream, patched) in RELEASES[version].items():
        data = (esphome / name).read_bytes()
        if sha256(data) != upstream:
            raise ValueError(f"ESPHome{version} API upstream hash mismatch: {name}")
        output = transform(name, data.decode()).encode()
        if sha256(output) != (patched or upstream):
            raise ValueError(f"source-owned API patch output hash mismatch: {name}")
        if patched:
            corrected[name] = output
    return corrected


def verify(project: Path) -> str:
    """The release whose corrected sources a generated project has; refuse every other project."""
    root = project / "src/esphome"
    wrong = {
        version: [
            name
            for name, (upstream, patched) in files.items()
            if not (root / name).is_file() or sha256((root / name).read_bytes()) != (patched or upstream)
        ]
        for version, files in RELEASES.items()
    }
    version = min(wrong, key=lambda release: len(wrong[release]))
    if wrong[version]:
        raise ValueError(f"built without the verified API correction: {wrong[version][0]}")
    return version


if __name__ == "__main__":
    print(f"The compiled API sources are the corrected ones of ESPHome {verify(Path(sys.argv[1]))}")
