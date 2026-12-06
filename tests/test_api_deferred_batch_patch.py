"""Native fault/backpressure qualification for the actual firmware POD buffer."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("batch_patch", ROOT / "firmware/build_api_batch_patch.py")
PATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PATCH)


def test_native_deferred_batch_faults_and_full_bursts(tmp_path):
    source = (
        r"""
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <type_traits>
#include <utility>
#include <vector>
static bool fail_next = false;
static size_t calls = 0, requested = 0;
void *fault_realloc(void *p, size_t bytes) {
  ++calls; requested = bytes;
  if (fail_next) { fail_next = false; return nullptr; }
  return ::realloc(p, bytes);
}
struct EntityBase { int key; };
struct EventResponse { static constexpr uint8_t MESSAGE_TYPE = 99; };
#define USE_EVENT
#define realloc fault_realloc
struct Owner {
"""
        + PATCH.replacement_batch()
        + r"""
};
#undef realloc
int main() {
  EntityBase entities[620];
  for (int i=0;i<620;++i) entities[i].key=i;
  using Batch = Owner::DeferredBatch;
  // A full registered-state burst is accepted without an arbitrary cap, even
  // while transport is blocked. Once writable, drain exact FIFO in34slices.
  Batch burst;
  for (int i=0;i<620;++i) assert(burst.add_item(&entities[i], 1, 24));
  assert(burst.size()==620);
  auto *pending=burst.items;
  for (int i=0;i<620;++i) assert(burst.add_item(&entities[i], 1, 24));
  assert(burst.size()==620 && burst.items==pending);
  int expected=0;
  while (!burst.empty()) {
    size_t n=burst.size()<34 ? burst.size() : 34;
    for (size_t i=0;i<n;++i) assert(burst[i].entity->key==expected++);
    burst.remove_front(n);
  }
  assert(expected==620);
  burst.release_buffer(); assert(burst.capacity==0 && burst.items==nullptr);
  // A subsequent routine620stateburst also survives and drains normally.
  for (int i=0;i<620;++i) assert(burst.add_item(&entities[i], 1, 24));
  burst.release_buffer(); assert(burst.size()==620); // no pending discard
  burst.clear(); burst.release_buffer();
  assert(burst.empty() && burst.capacity==0 && burst.batch_start_time==0);
  // InitialOOM leaves no phantom item. LaterOOM leaves original pointer,
  // count, values and priority order untouched; dedup succeeds withoutalloc.
  Batch oom;
  fail_next=true; assert(!oom.add_item(&entities[0],1,24));
  assert(oom.empty() && oom.items==nullptr && oom.capacity==0);
  assert(oom.add_item(&entities[0],1,24));
  auto *old=oom.items; auto cap=oom.capacity; auto c=calls;
  fail_next=true;
  assert(oom.add_item(&entities[0],1,24)); assert(calls==c);
  assert(!oom.add_item(&entities[1],1,24));
  assert(oom.items==old && oom.capacity==cap && oom.size()==1 && oom[0].entity==&entities[0]);
  fail_next=true; assert(!oom.add_item_front(&entities[2],3,8));
  assert(oom.items==old && oom.size()==1 && oom[0].entity==&entities[0]);
  assert(oom.add_item_front(&entities[2],3,8));
  assert(oom[0].entity==&entities[2] && oom[1].entity==&entities[0]);
  assert(oom.add_item(&entities[0],99,8,7));
  assert(oom.add_item(&entities[0],99,8,7));
  assert(oom.size()==4 && oom[2].aux_data_index==7 && oom[3].aux_data_index==7);
  // Arithmetic ceiling is addressablebytes, not an invented entity cap.
  Batch limits;
  limits.item_count=Batch::MAX_ITEMS; limits.capacity=Batch::MAX_ITEMS;
  c=calls; assert(!limits.append_({nullptr,0,0,0})); assert(calls==c);
  limits.item_count=Batch::MAX_ITEMS/2+1; limits.capacity=limits.item_count;
  fail_next=true; assert(!limits.append_({nullptr,0,0,0}));
  assert(requested==Batch::MAX_ITEMS*sizeof(Batch::BatchItem));
  limits.item_count=0; limits.capacity=0;
}
"""
    )
    cpp = tmp_path / "batch.cpp"
    cpp.write_text(source)
    compiler = os.environ.get("CXX") or shutil.which("g++" if sys.platform == "linux" else "clang++")
    native_flags = ["-fno-pie", "-no-pie"] if sys.platform == "linux" else []
    assert compiler
    binary = tmp_path / "batch"
    subprocess.run(
        [
            compiler,
            *native_flags,
            "-std=c++20",
            "-fno-exceptions",
            "-fsanitize=address,undefined",
            "-g",
            str(cpp),
            "-o",
            str(binary),
        ],
        check=True,
        timeout=60,
    )
    subprocess.run([str(binary)], check=True, timeout=15)


def test_actual_callers_fail_closed_after_allocation_failure(tmp_path):
    fixture = ROOT / "tests/fixtures/esphome_api_batch"
    header = PATCH.transform("api_connection.h", (fixture / "api_connection.h").read_text())
    cpp = PATCH.transform("api_connection.cpp", (fixture / "api_connection.cpp").read_text())

    def extract(text, signature):
        start, end = PATCH.function_span(text, signature)
        return text[start:end]

    schedule = extract(header, "  bool schedule_message_(")
    methods = "\n".join(
        extract(cpp, name)
        for name in [
            "bool APIConnection::schedule_message_front_",
            "bool APIConnection::send_message_smart_",
            "void APIConnection::process_iterator_batch_",
            "void APIConnection::finalize_iterator_sync_",
        ]
    )
    source = (
        r"""
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <type_traits>
#include <utility>
static bool fail_next=false;
void *fault_realloc(void *p,size_t n) { if(fail_next){fail_next=false;return nullptr;}return ::realloc(p,n); }
struct EntityBase { int key; };
struct FakeBuffer {};
struct ProtoWriteBuffer { FakeBuffer *p; };
struct FakeHelper {
 int writes=0, releases=0;
 bool can_write_without_blocking(){++writes;return true;}
 void release_buffers(){++releases;}
};
struct FakeParent { FakeBuffer buffer; FakeBuffer &get_shared_buffer_ref(){return buffer;} };
struct ComponentIterator;
struct APIConnection {
#define realloc fault_realloc
"""
        + PATCH.replacement_batch()
        + r"""
#undef realloc
 struct {bool remove=false, should_try_send_immediately=false;} flags_;
 DeferredBatch deferred_batch_;
 FakeHelper helper_storage; FakeHelper *helper_=&helper_storage;
 FakeParent parent_storage; FakeParent *parent_=&parent_storage;
 int schedules=0, encodes=0, sends=0;
 bool immediate=false, fail_drain=false;
 static constexpr uint32_t MAX_BATCH_PACKET_SIZE=1390;
 void on_fatal_error(){flags_.remove=true;}
 bool schedule_batch_(){++schedules;return true;}
 size_t get_max_batch_size_(){return 34;}
 bool should_send_immediately_(uint8_t){return immediate;}
 void prepare_first_message_buffer(FakeBuffer &,uint8_t){++encodes;}
 bool dispatch_message_(const DeferredBatch::BatchItem &,uint32_t,bool){++encodes;return true;}
 bool send_buffer(ProtoWriteBuffer,uint8_t){++sends;return true;}
 // Transport sink: no packet is acknowledged while blocked. The actual
 // iterator and schedule methods below decide whether it may be called.
 void process_batch_(){++encodes;if(fail_drain)flags_.remove=true;}
 bool schedule_message_front_(EntityBase *,uint8_t,uint8_t);
 bool send_message_smart_(EntityBase *,uint8_t,uint8_t,uint8_t=DeferredBatch::AUX_DATA_UNUSED);
 void process_iterator_batch_(ComponentIterator &);
 void finalize_iterator_sync_();
"""
        + schedule
        + r"""
};
struct ComponentIterator {
 APIConnection &conn;EntityBase &next;int advances=0;bool done=false;
 bool completed(){return done;}
 uint32_t progress_token() const {return done?1:0;}
 void advance(){++advances;if(conn.schedule_message_(&next,1,24))done=true;}
};
"""
        + methods
        + r"""
int main(){
 EntityBase e[65];
 APIConnection c;
 for(int i=0;i<64;++i)assert(c.schedule_message_(&e[i],1,24));
 auto *original=c.deferred_batch_.items;
 fail_next=true;ComponentIterator iterator{c,e[64]};
 c.process_iterator_batch_(iterator);
 assert(c.flags_.remove && iterator.advances==1 && !iterator.completed());
 assert(c.encodes==0 && c.deferred_batch_.size()==64 && c.deferred_batch_.items==original);
 auto schedules=c.schedules;
 c.immediate=true;
 assert(!c.send_message_smart_(&e[64],1,24));
 assert(!c.schedule_message_front_(nullptr,3,8));
 c.process_iterator_batch_(iterator);c.finalize_iterator_sync_();
 assert(c.encodes==0 && c.sends==0 && c.helper_storage.writes==0 && c.schedules==schedules);
 assert(c.helper_storage.releases==0 && !c.flags_.should_try_send_immediately);
 // A transport failure during finalize must not advance completion/release.
 APIConnection transport;
 assert(transport.schedule_message_(&e[0],1,24));transport.fail_drain=true;
 transport.finalize_iterator_sync_();
 assert(transport.flags_.remove && transport.encodes==1);
 assert(!transport.flags_.should_try_send_immediately && transport.helper_storage.releases==0);
 // Healthy immediate publication remains functional.
 APIConnection healthy;healthy.immediate=true;
 assert(healthy.send_message_smart_(&e[0],1,24));
 assert(healthy.encodes==2 && healthy.sends==1 && !healthy.flags_.remove);
}
"""
    )
    path = tmp_path / "callers.cpp"
    path.write_text(source)
    compiler = os.environ.get("CXX") or shutil.which("g++" if sys.platform == "linux" else "clang++")
    native_flags = ["-fno-pie", "-no-pie"] if sys.platform == "linux" else []
    binary = tmp_path / "callers"
    subprocess.run(
        [
            compiler,
            *native_flags,
            "-std=c++20",
            "-fno-exceptions",
            "-fsanitize=address,undefined",
            str(path),
            "-o",
            str(binary),
        ],
        check=True,
        timeout=60,
    )
    subprocess.run([str(binary)], check=True, timeout=15)


def test_exact_upstream_patch_and_repeat_build(tmp_path):
    import hashlib

    fixture = ROOT / "tests/fixtures/esphome_api_batch"
    api = tmp_path / "src/esphome/components/api"
    api.mkdir(parents=True)
    core = tmp_path / "src/esphome/core"
    core.mkdir()
    (core / "version.h").write_text('#define ESPHOME_VERSION "2026.6.5"\n')
    shutil.copyfile(ROOT / "tests/fixtures/esphome_api_batch/component_iterator.h", core / "component_iterator.h")
    for name, digest in PATCH.UPSTREAM_HASHES.items():
        data = (fixture / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        (api / name).write_bytes(data)
    PATCH.apply(tmp_path)
    assert hashlib.sha256((core / "component_iterator.h").read_bytes()).hexdigest() == PATCH.CORE_PATCHED_HASH
    for name, digest in PATCH.PATCHED_HASHES.items():
        assert hashlib.sha256((api / name).read_bytes()).hexdigest() == digest
    PATCH.apply(tmp_path)


def test_unknown_upstream_is_rejected_before_any_write(tmp_path):
    api = tmp_path / "src/esphome/components/api"
    api.mkdir(parents=True)
    core = tmp_path / "src/esphome/core"
    core.mkdir()
    (core / "version.h").write_text('#define ESPHOME_VERSION "2026.6.5"\n')
    shutil.copyfile(ROOT / "tests/fixtures/esphome_api_batch/component_iterator.h", core / "component_iterator.h")
    for name in PATCH.UPSTREAM_HASHES:
        (api / name).write_text("unreviewed upstream")
    try:
        PATCH.apply(tmp_path)
    except ValueError as exc:
        assert "hash mismatch" in str(exc)
    else:
        raise AssertionError("unknown upstream accepted")
    assert all((api / name).read_text() == "unreviewed upstream" for name in PATCH.UPSTREAM_HASHES)


def test_unreviewed_esphome_version_is_rejected(tmp_path):
    core = tmp_path / "src/esphome/core"
    core.mkdir(parents=True)
    (core / "version.h").write_text('#define ESPHOME_VERSION "2026.7.0"\n')
    try:
        PATCH.apply(tmp_path)
    except ValueError as exc:
        assert "version mismatch" in str(exc)
    else:
        raise AssertionError("unreviewed ESPHome version accepted")


def test_platformio_scons_without_file_global(tmp_path):
    # SCons executes extra scripts without__file__; prove the real build entry.
    project = tmp_path / ".esphome/build/greenhouse"
    api = project / "src/esphome/components/api"
    api.mkdir(parents=True)
    core = project / "src/esphome/core"
    core.mkdir()
    (core / "version.h").write_text('#define ESPHOME_VERSION "2026.6.5"\n')
    shutil.copyfile(ROOT / "tests/fixtures/esphome_api_batch/component_iterator.h", core / "component_iterator.h")
    for name in PATCH.UPSTREAM_HASHES:
        shutil.copyfile(ROOT / "tests/fixtures/esphome_api_batch" / name, api / name)
    (tmp_path / "patches").mkdir()
    for snippet in (ROOT / "firmware/patches").glob("*.inc"):
        shutil.copyfile(snippet, tmp_path / "patches" / snippet.name)

    class BuildEnv:
        def subst(self, name):
            assert name == "$PROJECT_DIR"
            return str(project)

    namespace = {"Import": lambda name: None, "env": BuildEnv()}
    # Execute this repository-owned build script exactly as SCons does.
    exec(compile((ROOT / "firmware/build_api_batch_patch.py").read_text(), "extra_script", "exec"), namespace)  # noqa: S102
    import hashlib

    for name, digest in PATCH.PATCHED_HASHES.items():
        assert hashlib.sha256((api / name).read_bytes()).hexdigest() == digest


# ESPHome 2026.11.1: the same guarantees on the exact upstream 2026.11.1 sources.
FIXTURE_2026_11_1 = ROOT / "tests/fixtures/esphome_api_batch/2026.11.1"


def _compile_and_run(tmp_path, name, source, extra=()):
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
            *extra,
            str(path),
            "-o",
            str(binary),
        ],
        check=True,
        timeout=60,
    )
    return subprocess.run([str(binary)], check=True, timeout=15)


def _tree_2026_11_1(project):
    root = project / "src/esphome"
    (root / "core").mkdir(parents=True)
    (root / "components/api").mkdir(parents=True)
    (root / "core/version.h").write_text('#define ESPHOME_VERSION "2026.11.1"\n')
    for name in PATCH.UPSTREAM_HASHES_2026_11_1:
        shutil.copyfile(FIXTURE_2026_11_1 / Path(name).name, root / name)
    return root


def _snapshot(root):
    return {p: p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_2026_11_1_fixtures_are_the_bound_upstream_sources():
    import hashlib

    for name, digest in PATCH.UPSTREAM_HASHES_2026_11_1.items():
        assert hashlib.sha256((FIXTURE_2026_11_1 / Path(name).name).read_bytes()).hexdigest() == digest
    # Each release keeps its own table; no 2026.6.5 value is reused or changed.
    assert PATCH.UPSTREAM_VERSION == "2026.6.5" and PATCH.UPSTREAM_VERSION_2026_11_1 == "2026.11.1"
    assert not set(PATCH.UPSTREAM_HASHES.values()) & set(PATCH.UPSTREAM_HASHES_2026_11_1.values())
    # Guarantees upstream 2026.11.1 already provides are verified, not transformed.
    for name in [
        "components/api/api_buffer.h",
        "components/api/api_buffer.cpp",
        "components/api/api_frame_helper.cpp",
        "components/api/api_overflow_buffer.cpp",
        "core/component_iterator.h",
        "core/component_iterator.cpp",
    ]:
        assert PATCH.PATCHED_HASHES_2026_11_1[name] == PATCH.UPSTREAM_HASHES_2026_11_1[name]
    upstream_iterator = (FIXTURE_2026_11_1 / "component_iterator.h").read_text()
    assert "if (!this->advance_step_())\n        break;" in upstream_iterator
    upstream_buffer = (FIXTURE_2026_11_1 / "api_buffer.cpp").read_text()
    assert (
        "RAMAllocator<uint8_t>().reallocate" in upstream_buffer
        and "if (grown == nullptr)\n    return false;" in upstream_buffer
    )
    # A refused backlog message fails that peer in the upstream frame helper.
    helper = (FIXTURE_2026_11_1 / "api_frame_helper.cpp").read_text()
    refused = helper.index("if (!this->overflow_buf_.enqueue_iov(")
    assert "this->state_ = State::FAILED;" in helper[refused : refused + 300]
    # The batch itself is still std::vector there, hence the fallible replacement.
    assert "this->items.push_back(" in (FIXTURE_2026_11_1 / "api_deferred_batch.h").read_text()


def test_2026_11_1_upstream_vector_batch_aborts_on_allocation_failure(tmp_path):
    # Offline reproduction of the no-exceptions throwing-new contract on the exact
    # upstream 2026.11.1 DeferredBatch: an allocation failure aborts the process.
    upstream = (FIXTURE_2026_11_1 / "api_deferred_batch.h").read_text()
    start = upstream.index("struct DeferredBatch {")
    end = upstream.index("\n};\n", start) + len("\n};")
    source = (
        r"""
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <limits>
#include <new>
#include <vector>
static int calls = 0, fail_at = 0;
void *operator new(size_t n) { if (++calls == fail_at) std::abort(); auto *p = std::malloc(n); if (!p) std::abort(); return p; }
void operator delete(void *p) noexcept { std::free(p); }
void operator delete(void *p, size_t) noexcept { std::free(p); }
struct EntityBase { int key; };
"""
        + upstream[start:end]
        + r"""
int main() { EntityBase e[4]; DeferredBatch b; fail_at = 1; b.add_item(&e[0], 1, 24); return 0; }
"""
    )
    try:
        _compile_and_run(tmp_path, "upstream_batch", source)
    except subprocess.CalledProcessError as exc:
        assert exc.returncode != 0
    else:
        raise AssertionError("upstream vector batch survived an allocation failure")


def test_2026_11_1_native_deferred_batch_faults_order_and_full_bursts(tmp_path):
    patched = PATCH.transform_2026_11_1(
        "components/api/api_deferred_batch.h", (FIXTURE_2026_11_1 / "api_deferred_batch.h").read_text()
    )
    assert PATCH.replacement_batch_2026_11_1().rstrip() in patched and "std::vector" not in patched
    source = (
        r"""
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <type_traits>
static bool fail_next = false;
static size_t calls = 0, requested = 0;
void *fault_realloc(void *p, size_t bytes) {
  ++calls; requested = bytes;
  if (fail_next) { fail_next = false; return nullptr; }
  return ::realloc(p, bytes);
}
struct EntityBase { int key; };
struct EventResponse { static constexpr uint16_t MESSAGE_TYPE = 99; };
#define USE_EVENT
#define realloc fault_realloc
"""
        + PATCH.replacement_batch_2026_11_1()
        + r"""
#undef realloc
int main() {
  static_assert(sizeof(DeferredBatch::BatchItem::message_type) == 2);  // 2026.11.1 widened message types
  EntityBase entities[620];
  for (int i=0;i<620;++i) entities[i].key=i;
  // A full registered-state burst is accepted without an arbitrary cap, then drains FIFO in 34 slices.
  DeferredBatch burst;
  for (int i=0;i<620;++i) assert(burst.add_item(&entities[i], 300, 24));
  auto *pending=burst.items;
  for (int i=0;i<620;++i) assert(burst.add_item(&entities[i], 300, 24));
  assert(burst.size()==620 && burst.items==pending && burst.contains(&entities[7], 300) && !burst.contains(&entities[7], 301));
  int expected=0;
  while (!burst.empty()) {
    size_t n=burst.size()<34 ? burst.size() : 34;
    for (size_t i=0;i<n;++i) assert(burst[i].entity->key==expected++ && burst[i].message_type==300);
    burst.remove_front(n);
  }
  assert(expected==620);
  burst.release_buffer(); assert(burst.capacity==0 && burst.items==nullptr);
  for (int i=0;i<620;++i) assert(burst.add_item(&entities[i], 1, 24));
  burst.release_buffer(); assert(burst.size()==620);  // no pending discard
  burst.clear(); burst.release_buffer();
  assert(burst.empty() && burst.capacity==0 && burst.batch_start_time==0);
  // Initial OOM leaves no phantom item; later OOM leaves pointer, count, values and order untouched;
  // a duplicate succeeds without allocating.
  DeferredBatch oom;
  fail_next=true; assert(!oom.add_item(&entities[0],1,24));
  assert(oom.empty() && oom.items==nullptr && oom.capacity==0);
  assert(oom.add_item(&entities[0],1,24));
  auto *old=oom.items; auto cap=oom.capacity; auto c=calls;
  fail_next=true;
  assert(oom.add_item(&entities[0],1,24)); assert(calls==c);
  assert(!oom.add_item(&entities[1],1,24));
  assert(oom.items==old && oom.capacity==cap && oom.size()==1 && oom[0].entity==&entities[0]);
  fail_next=true; assert(!oom.add_item_front(&entities[2],3,8));
  assert(oom.items==old && oom.size()==1 && oom[0].entity==&entities[0]);
  // Events are never deduplicated; the front item shifts the queue and keeps its order
  // (two events of one entity must not swap, as upstream 2026.11.1 requires).
  assert(oom.add_item(&entities[0],99,8,7));
  assert(oom.add_item(&entities[0],99,8,5));
  assert(oom.add_item_front(&entities[2],3,8));
  assert(oom.size()==4 && oom[0].entity==&entities[2] && oom[0].aux_data_index==DeferredBatch::AUX_DATA_UNUSED);
  assert(oom[1].entity==&entities[0] && oom[1].message_type==1);
  assert(oom[2].aux_data_index==7 && oom[3].aux_data_index==5);
  DeferredBatch single; assert(single.add_item_front(&entities[3],3,8) && single.size()==1 && single[0].entity==&entities[3]);
  // The arithmetic ceiling is addressable bytes, not an invented entity cap.
  DeferredBatch limits;
  limits.item_count=DeferredBatch::MAX_ITEMS; limits.capacity=DeferredBatch::MAX_ITEMS;
  c=calls; assert(!limits.append_({nullptr,0,0,0})); assert(calls==c);
  limits.item_count=DeferredBatch::MAX_ITEMS/2+1; limits.capacity=limits.item_count;
  fail_next=true; assert(!limits.append_({nullptr,0,0,0}));
  assert(requested==DeferredBatch::MAX_ITEMS*sizeof(DeferredBatch::BatchItem));
  limits.item_count=0; limits.capacity=0;
}
"""
    )
    _compile_and_run(tmp_path, "batch_2026_11_1", source)


def test_2026_11_1_actual_callers_fail_closed_after_allocation_failure(tmp_path):
    header = PATCH.transform_2026_11_1(
        "components/api/api_connection.h", (FIXTURE_2026_11_1 / "api_connection.h").read_text()
    )
    cpp = PATCH.transform_2026_11_1(
        "components/api/api_connection.cpp", (FIXTURE_2026_11_1 / "api_connection.cpp").read_text()
    )

    def extract(text, signature):
        start, end = PATCH.function_span(text, signature)
        return text[start:end]

    schedule = extract(header, "  bool schedule_message_(")
    methods = "\n".join(
        extract(cpp, name)
        for name in [
            "bool APIConnection::schedule_message_front_",
            "bool APIConnection::send_message_smart_",
            "void APIConnection::process_iterator_batch_",
            "void APIConnection::finalize_iterator_sync_",
            "void APIConnection::process_batch_multi_",
        ]
    )
    source = (
        r"""
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <new>
#include <span>
#include <type_traits>
#include <utility>
static bool fail_next=false;
void *fault_realloc(void *p,size_t n) { if(fail_next){fail_next=false;return nullptr;}return ::realloc(p,n); }
struct EntityBase { int key; };
#define realloc fault_realloc
"""
        + PATCH.replacement_batch_2026_11_1()
        + r"""
#undef realloc
#define LOG_STR(x) x
static constexpr size_t MAX_INITIAL_BATCH_SIZE = 34;
static constexpr size_t MAX_MESSAGES_PER_BATCH = 34;
enum class APIError : uint16_t { OK = 0, WOULD_BLOCK = 1001 };
struct MessageInfo {
  uint16_t offset, payload_size, message_type; uint8_t header_size;
  MessageInfo(uint16_t type, uint16_t off, uint16_t size, uint8_t hdr)
      : offset(off), payload_size(size), message_type(type), header_size(hdr) {}
};
struct APIBuffer { size_t n=0; size_t size() const {return n;} bool resize(size_t m){n=m;return true;} };
struct ProtoWriteBuffer { APIBuffer *p; };
struct FakeHelper {
 int writes=0, releases=0, batch_writes=0;
 bool can_write_without_blocking(){++writes;return true;}
 void release_buffers(){++releases;}
 APIError write_protobuf_messages(ProtoWriteBuffer, std::span<const MessageInfo> m){batch_writes+=m.size();return APIError::OK;}
};
struct FakeParent { APIBuffer buffer; APIBuffer &get_shared_buffer_ref(){return buffer;} };
struct ComponentIterator;
struct APIConnection {
 struct {bool remove=false, should_try_send_immediately=false;} flags_;
 DeferredBatch deferred_batch_;
 FakeHelper helper_storage; FakeHelper *helper_=&helper_storage;
 FakeParent parent_storage; FakeParent *parent_=&parent_storage;
 int schedules=0, encodes=0, sends=0, ooms=0, fatals=0, clears=0, oom_at_encode=0;
 uint8_t batch_header_size_=6;
 bool immediate=false, fail_drain=false;
 static constexpr uint32_t MAX_BATCH_PACKET_SIZE=1390;
 void on_fatal_error(){flags_.remove=true;}
 void fatal_out_of_memory_(){++ooms;flags_.remove=true;}
 void fatal_error_with_log_(const char *, APIError){++fatals;flags_.remove=true;}
 bool schedule_batch_(){++schedules;return true;}
 void clear_batch_(){++clears;deferred_batch_.clear();}
 bool should_send_immediately_(uint16_t){return immediate;}
 bool prepare_first_message_buffer(size_t){++encodes;return true;}
 uint16_t dispatch_message_(const DeferredBatch::BatchItem &,uint32_t,bool){
   ++encodes; if(oom_at_encode && encodes==oom_at_encode){fatal_out_of_memory_();return 0;}
   parent_->buffer.n+=24; return 24;}
 bool send_buffer(ProtoWriteBuffer,uint16_t){++sends;return true;}
 // Transport sink for the flush; the actual callers below decide whether it may run.
 void process_batch_(){++encodes;if(fail_drain)flags_.remove=true;}
 bool schedule_message_front_(EntityBase *,uint16_t,uint8_t);
 bool send_message_smart_(EntityBase *,uint16_t,uint8_t,uint8_t=DeferredBatch::AUX_DATA_UNUSED);
 void process_iterator_batch_(ComponentIterator &);
 void finalize_iterator_sync_();
 void process_batch_multi_(APIBuffer &shared_buf, size_t num_items, uint8_t header_padding, uint8_t footer_size);
"""
        + schedule
        + r"""
};
// The 2026.11.1 iterator contract (try_advance stops at a refused step); the
// actual iterator is compiled in test_api_iterator_backpressure.
struct ComponentIterator {
 APIConnection &conn;EntityBase &next;int advances=0;bool done=false;bool fatal_in_step=false;
 bool completed() const {return done;}
 void try_advance(size_t steps){
   while(steps-- && !done){
     ++advances;
     if(!conn.schedule_message_(&next,1,24))break;
     if(fatal_in_step)conn.on_fatal_error();  // e.g. a direct send in the same step failed the peer
     done=true;
   }
 }
};
"""
        + methods
        + r"""
int main(){
 EntityBase e[65];
 // The 33rd item needs the batch to grow from 32; that allocation fails.
 APIConnection c;
 for(int i=0;i<32;++i)assert(c.schedule_message_(&e[i],1,24));
 auto *original=c.deferred_batch_.items; auto capacity=c.deferred_batch_.capacity;
 fail_next=true;ComponentIterator iterator{c,e[64]};
 c.process_iterator_batch_(iterator);
 assert(c.flags_.remove && c.ooms==1 && iterator.advances==1 && !iterator.completed());
 assert(c.encodes==0 && c.deferred_batch_.size()==32 && c.deferred_batch_.items==original);
 assert(c.deferred_batch_.capacity==capacity && c.deferred_batch_[31].entity==&e[31]);
 // Removal is terminal: nothing encodes, sends, queues, allocates or completes afterwards.
 auto schedules=c.schedules;
 c.immediate=true;
 assert(!c.send_message_smart_(&e[64],1,24));
 assert(!c.schedule_message_front_(nullptr,3,8));
 assert(!c.schedule_message_(&e[64],1,24));
 c.process_iterator_batch_(iterator);c.finalize_iterator_sync_();
 assert(iterator.advances==1 && c.encodes==0 && c.sends==0 && c.helper_storage.writes==0 && c.schedules==schedules);
 assert(c.helper_storage.releases==0 && !c.flags_.should_try_send_immediately && c.ooms==1);
 assert(c.deferred_batch_.size()==32 && c.deferred_batch_.items==original);
 // A front insert that cannot grow is fatal and leaves the queue as it was.
 APIConnection front;
 for(int i=0;i<4;++i)assert(front.schedule_message_(&e[i],1,24));
 fail_next=true;assert(!front.schedule_message_front_(nullptr,3,8));
 assert(front.flags_.remove && front.ooms==1 && front.deferred_batch_.size()==4 && front.deferred_batch_[0].entity==&e[0]);
 // A peer failed inside an iterator step is not flushed, even with a full batch.
 APIConnection full;
 for(int i=0;i<33;++i)assert(full.schedule_message_(&e[i],1,24));
 ComponentIterator failing{full,e[64]};failing.fatal_in_step=true;
 full.process_iterator_batch_(failing);
 assert(full.flags_.remove && full.deferred_batch_.size()==34 && full.encodes==0);
 // A transport failure during finalize must not advance completion/release.
 APIConnection transport;
 assert(transport.schedule_message_(&e[0],1,24));transport.fail_drain=true;
 transport.finalize_iterator_sync_();
 assert(transport.flags_.remove && transport.encodes==1);
 assert(!transport.flags_.should_try_send_immediately && transport.helper_storage.releases==0);
 // An encode OOM mid-batch writes nothing (no send backlog allocation) and keeps the batch.
 APIConnection multi;
 for(int i=0;i<5;++i)assert(multi.schedule_message_(&e[i],1,24));
 multi.oom_at_encode=3;
 multi.process_batch_multi_(multi.parent_storage.buffer,5,6,0);
 assert(multi.flags_.remove && multi.ooms==1 && multi.helper_storage.batch_writes==0);
 assert(multi.deferred_batch_.size()==5 && multi.clears==0 && multi.fatals==0);
 // Healthy paths remain functional.
 APIConnection batch;
 for(int i=0;i<5;++i)assert(batch.schedule_message_(&e[i],1,24));
 batch.process_batch_multi_(batch.parent_storage.buffer,5,6,0);
 assert(!batch.flags_.remove && batch.helper_storage.batch_writes==5 && batch.clears==1 && batch.deferred_batch_.empty());
 APIConnection healthy;healthy.immediate=true;
 assert(healthy.send_message_smart_(&e[0],1,24));
 assert(healthy.encodes==2 && healthy.sends==1 && !healthy.flags_.remove);
 APIConnection ok;ComponentIterator fine{ok,e[0]};ok.process_iterator_batch_(fine);
 assert(fine.completed() && ok.deferred_batch_.size()==1 && !ok.flags_.remove);
}
"""
    )
    _compile_and_run(tmp_path, "callers_2026_11_1", source)


def test_2026_11_1_send_backlog_allocation_failure_and_snapshot(tmp_path):
    # The overflow transform is dropped for 2026.11.1: prove on the exact upstream
    # backlog that an allocation failure refuses the message and leaves the
    # backlog unchanged, and that the snapshot readback keeps its meaning.
    h = PATCH.transform_2026_11_1(
        "components/api/api_overflow_buffer.h", (FIXTURE_2026_11_1 / "api_overflow_buffer.h").read_text()
    )
    cpp = (FIXTURE_2026_11_1 / "api_overflow_buffer.cpp").read_text()
    buf_h = (FIXTURE_2026_11_1 / "api_buffer.h").read_text()
    buf_cpp = (FIXTURE_2026_11_1 / "api_buffer.cpp").read_text()

    def strip(text):
        return "\n".join(x for x in text.splitlines() if not x.startswith('#include "') and x != "#pragma once")

    source = (
        r"""
#include <algorithm>
#include <cassert>
#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <vector>
#include <sys/types.h>
#include <sys/uio.h>
#define USE_API
#define API_MAX_SEND_QUEUE 8
#define ESPHOME_ALWAYS_INLINE __attribute__((always_inline))
static bool fail_next = false;
namespace esphome {
template<typename T> struct RAMDeleter { void operator()(T *p) const { ::free(p); } };
template<typename T> struct RAMDeleter<T[]> { void operator()(T *p) const { ::free(p); } };
template<typename T> using RAMUniquePtr = std::unique_ptr<T, RAMDeleter<T>>;
template<class T> struct RAMAllocator {
  T *reallocate(T *p, size_t n) {
    if (fail_next) { fail_next = false; return nullptr; }
    return static_cast<T *>(::realloc(p, n * sizeof(T)));
  }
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
        + strip(buf_h)
        + "\n"
        + strip(buf_cpp)
        + "\n"
        + strip(h)
        + "\n"
        + strip(cpp)
        + r"""
using esphome::api::APIOverflowBuffer;
int main() {
  APIOverflowBuffer q; esphome::socket::Socket s;
  assert(q.count()==0 && q.allocated_bytes()==0 && q.pending_bytes()==0);
  char a[100], b[300]; std::memset(a, 'a', sizeof a); std::memset(b, 'b', sizeof b);
  iovec va{a, sizeof a}, vb{b, sizeof b};
  // Initial allocation failure: refused, nothing queued, nothing retained.
  fail_next = true; assert(!q.enqueue_iov(&va, 1, sizeof a, 0));
  assert(q.empty() && q.count()==0 && q.allocated_bytes()==0 && q.pending_bytes()==0);
  assert(q.enqueue_iov(&va, 1, sizeof a, 10));  // 90 unsent bytes after a partial write
  assert(q.count()==1 && q.pending_bytes()==90 && q.allocated_bytes()==256);
  // Growth failure: refused, the queued message and its storage are unchanged.
  fail_next = true; assert(!q.enqueue_iov(&vb, 1, sizeof b, 0));
  assert(q.count()==1 && q.pending_bytes()==90 && q.allocated_bytes()==256);
  assert(q.enqueue_iov(&vb, 1, sizeof b, 0));
  assert(q.count()==2 && q.pending_bytes()==390 && q.allocated_bytes()==512);
  // A partial drain keeps the retained size and counts only unsent payload.
  s.next = 40; assert(q.try_drain(&s)==40);
  assert(q.count()==2 && q.pending_bytes()==350 && q.allocated_bytes()==512);
  s.next = 99999; assert(q.try_drain(&s)==0);
  assert(q.empty() && q.count()==0 && q.pending_bytes()==0 && q.allocated_bytes()==512);
  assert(s.bytes.size()==390 && s.bytes[0]=='a' && s.bytes[89]=='a' && s.bytes[90]=='b');
  q.release(); assert(q.allocated_bytes()==0);
}
"""
    )
    _compile_and_run(tmp_path, "backlog_2026_11_1", source)


def test_exact_upstream_2026_11_1_patch_and_repeat_build(tmp_path, capsys):
    import hashlib

    root = _tree_2026_11_1(tmp_path)
    PATCH.apply(tmp_path)
    for name, digest in PATCH.PATCHED_HASHES_2026_11_1.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
    assert "Verified Verdify fallible DeferredBatch/overflow patch for ESPHome2026.11.1" in capsys.readouterr().out
    deferred = (root / "components/api/api_deferred_batch.h").read_text()
    assert PATCH.replacement_batch_2026_11_1().rstrip() in deferred and "push_back" not in deferred
    assert "recorder_snapshot(" in (root / "components/api/api_server.h").read_text()
    assert "verdify_connection_id_" in (root / "components/api/api_connection.h").read_text()
    # A second apply (a repeated PlatformIO compile) verifies and changes nothing.
    before = _snapshot(tmp_path)
    PATCH.apply(tmp_path)
    assert _snapshot(tmp_path) == before


def test_2026_11_1_unknown_upstream_is_rejected_before_any_write(tmp_path):
    root = _tree_2026_11_1(tmp_path)
    # One reviewed file differs (the iterator header): nothing may be written.
    (root / "core/component_iterator.h").write_text("unreviewed iterator")
    before = _snapshot(tmp_path)
    try:
        PATCH.apply(tmp_path)
    except ValueError as exc:
        assert "hash mismatch" in str(exc)
    else:
        raise AssertionError("unknown upstream accepted")
    assert _snapshot(tmp_path) == before
    # A 2026.6.5 file in a 2026.11.1 tree is refused the same way.
    root = _tree_2026_11_1(tmp_path / "mixed")
    shutil.copyfile(
        ROOT / "tests/fixtures/esphome_api_batch/api_connection.h", root / "components/api/api_connection.h"
    )
    before = _snapshot(tmp_path / "mixed")
    try:
        PATCH.apply(tmp_path / "mixed")
    except ValueError as exc:
        assert "hash mismatch" in str(exc)
    else:
        raise AssertionError("2026.6.5 source accepted for 2026.11.1")
    assert _snapshot(tmp_path / "mixed") == before


def test_2026_11_1_platformio_scons_without_file_global(tmp_path):
    import hashlib

    project = tmp_path / ".esphome/build/greenhouse"
    root = _tree_2026_11_1(project)
    (tmp_path / "patches").mkdir()
    for snippet in (ROOT / "firmware/patches").glob("*.inc"):
        shutil.copyfile(snippet, tmp_path / "patches" / snippet.name)

    class BuildEnv:
        def subst(self, name):
            assert name == "$PROJECT_DIR"
            return str(project)

    namespace = {"Import": lambda name: None, "env": BuildEnv()}
    exec(compile((ROOT / "firmware/build_api_batch_patch.py").read_text(), "extra_script", "exec"), namespace)  # noqa: S102
    for name, digest in PATCH.PATCHED_HASHES_2026_11_1.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
