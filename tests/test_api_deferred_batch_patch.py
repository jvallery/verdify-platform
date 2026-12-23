"""Native fault/backpressure qualification for the actual firmware POD buffer."""

import asyncio
import hashlib
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "firmware/components/api_batch_patch"
SPEC = importlib.util.spec_from_file_location("batch_patch", COMPONENT / "patch.py")
PATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PATCH)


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
    return subprocess.run([str(binary)], check=True, timeout=60)


def _upstream_2026_11_1(root):
    """The guarded files as ESPHome 2026.11.1 has them, in its package or in a generated project."""
    for name in PATCH.UPSTREAM_HASHES_2026_11_1:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE_2026_11_1 / Path(name).name, root / name)
    return root


def test_2026_11_1_fixtures_are_the_bound_upstream_sources():
    for name, digest in PATCH.UPSTREAM_HASHES_2026_11_1.items():
        assert hashlib.sha256((FIXTURE_2026_11_1 / Path(name).name).read_bytes()).hexdigest() == digest
    # 2026.11.1 is the one reviewed release (#1990): the 2026.6.5 table and its patches are gone.
    assert PATCH.UPSTREAM_VERSION_2026_11_1 == "2026.11.1"
    for retired in ("UPSTREAM_VERSION", "UPSTREAM_HASHES", "PATCHED_HASHES", "transform", "transform_iterator"):
        assert not hasattr(PATCH, retired), retired
    assert sorted(p.name for p in COMPONENT.glob("*.inc")) == [
        "api_heap_snapshot_2026_11_1.inc",
        "api_overflow_snapshot_2026_11_1.inc",
        "deferred_batch_2026_11_1.inc",
    ]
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


def _component(monkeypatch, tmp_path, version="2026.11.1", free=True):
    """The component on stand-ins for the ESPHome names it uses, and the files it registers for the build."""
    installed = _upstream_2026_11_1(tmp_path / "esphome")
    registered = {}

    def add_extra_build_file(name, path):
        if free:
            registered[name] = path
        return free

    class Core:
        @staticmethod
        def relative_internal_path(*parts):
            return tmp_path.joinpath(".esphome", *parts)

    for name, content in {
        "esphome": {"__file__": str(installed / "__init__.py")},
        "esphome.config_validation": {"Schema": dict},
        "esphome.components": {},
        "esphome.components.esp32": {"add_extra_build_file": add_extra_build_file},
        "esphome.const": {"__version__": version},
        "esphome.core": {"CORE": Core, "EsphomeError": type("EsphomeError", (Exception,), {})},
    }.items():
        module = types.ModuleType(name)
        vars(module).update(content, __path__=[])
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("api_batch_patch", COMPONENT / "__init__.py")
    component = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "api_batch_patch", component)
    spec.loader.exec_module(component)
    return component, installed, registered


def test_the_component_puts_the_corrected_files_into_the_build(monkeypatch, tmp_path, caplog):
    component, _, registered = _component(monkeypatch, tmp_path)
    with caplog.at_level(logging.INFO):
        asyncio.run(component.to_code({}))
    upstream, patched = PATCH.UPSTREAM_HASHES_2026_11_1, PATCH.PATCHED_HASHES_2026_11_1
    changed = [name for name in patched if patched[name] != upstream[name]]
    assert len(changed) == 6
    assert sorted(registered) == sorted(f"src/esphome/{name}" for name in changed)
    assert "Verified Verdify fallible DeferredBatch/overflow patch for ESPHome2026.11.1" in caplog.text
    # ESPHome copies its own sources into the project first and the registered files after them.
    project = tmp_path / "project"
    _upstream_2026_11_1(project / "src/esphome")
    for name, path in registered.items():
        shutil.copyfile(path, project / name)
    PATCH.verify(project)
    root = project / "src/esphome/components/api"
    deferred = (root / "api_deferred_batch.h").read_text()
    assert PATCH.replacement_batch_2026_11_1().rstrip() in deferred and "push_back" not in deferred
    assert "recorder_snapshot(" in (root / "api_server.h").read_text()
    assert "verdify_connection_id_" in (root / "api_connection.h").read_text()


def test_an_unreviewed_release_or_source_is_refused_before_anything_is_written(monkeypatch, tmp_path):
    def refused(folder, reason, change=None, **options):
        component, installed, registered = _component(monkeypatch, tmp_path / folder, **options)
        if change:
            (installed / change).write_bytes((installed / change).read_bytes() + b"\n")
        with pytest.raises(component.EsphomeError, match=reason):
            asyncio.run(component.to_code({}))
        assert not registered
        return tmp_path / folder / ".esphome"

    # 2026.6.5 was retired in #1990; 2026.12.2 is not reviewed yet.
    for version in ("2026.6.5", "2026.12.2"):
        assert not refused(version, "version mismatch", version=version).exists()
    # One more byte, in a file that is only verified and in one that is corrected.
    for change in ("core/component_iterator.h", "components/api/api_connection.h"):
        assert not refused(Path(change).name, "upstream hash mismatch", change=change).exists()
    refused("taken", "another component replaces", free=False)


def test_a_build_without_the_correction_is_refused(tmp_path):
    # What a build has when the configuration does not name the component, whichever toolchain compiles it (#2223).
    root = _upstream_2026_11_1(tmp_path / "src/esphome")

    def check():
        return subprocess.run([sys.executable, COMPONENT / "patch.py", tmp_path], capture_output=True, text=True)

    result = check()
    assert result.returncode != 0
    assert "built without the verified API correction: components/api/api_server.h" in result.stderr
    corrected = PATCH.corrected_sources(root, "2026.11.1")
    for name, data in corrected.items():
        (root / name).write_bytes(data)
    assert check().stdout == "The compiled API sources are the corrected ones of ESPHome 2026.11.1\n"
    # One file less than all of them is no correction either.
    shutil.copyfile(FIXTURE_2026_11_1 / "api_connection.cpp", root / "components/api/api_connection.cpp")
    assert "components/api/api_connection.cpp" in check().stderr
