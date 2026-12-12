"""Per-pod cache boundary fixtures; no cluster, public service or large tree."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
spec = importlib.util.spec_from_file_location(
    "serving_cache", Path(__file__).resolve().parents[1] / "scripts/sync-lab-serving-cache.py"
)
cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache)


def body(files):
    return json.dumps({"version": 1, "files": files}).encode()


@pytest.mark.parametrize(
    "name", ["../secret", "/absolute", "x/../secret", "x//secret", "x/./secret", "x\\secret", "bad\x00name", ""]
)
def test_manifest_rejects_escape_and_ambiguous_paths(name):
    with pytest.raises(ValueError):
        cache.manifest(body({"index.html": "0" * 64, name: "1" * 64}))


@pytest.mark.parametrize(
    "raw",
    [b"{}", b'{"version":2,"files":{}}', body({"index.html": "not-a-hash"}), body({"missing-index.html": "0" * 64})],
)
def test_manifest_fails_closed(raw):
    with pytest.raises(ValueError):
        cache.manifest(raw)


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    root = tmp_path / "publisher"
    root.mkdir(mode=0o700)
    live = root / "public"
    live.mkdir()
    (live / "index.html").write_bytes(b"previous safe generation")
    data = b"new safe generation"
    files = {"index.html": hashlib.sha256(data).hexdigest()}
    raw = body(files)
    public_hash = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(files, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
    )
    status = json.dumps({"schema_version": 1, "served_public_sha256": public_hash}).encode()
    monkeypatch.setattr(cache, "fetch", lambda base, name, limit: raw if name == "manifest.json" else status)

    def transfer(base, name, target, expected):
        target.write_bytes(data)
        return len(data)

    monkeypatch.setattr(cache, "copy_file", transfer)
    return root, raw, status


def test_failed_transfer_preserves_the_previous_generation(prepared, monkeypatch):
    root, _, _ = prepared

    def fail(*args):
        raise ValueError("hash mismatch")

    monkeypatch.setattr(cache, "copy_file", fail)
    with pytest.raises(ValueError):
        cache.sync_once(root, "http://fixture")
    assert (root / "public/index.html").read_bytes() == b"previous safe generation"
    assert not list(root.glob(".candidate-*"))


def test_generation_change_preserves_previous_generation(prepared, monkeypatch):
    root, raw, status = prepared
    reads = 0

    def fetch(base, name, limit):
        nonlocal reads
        if name == "manifest.json":
            reads += 1
            return raw if reads == 1 else raw + b" "
        return status

    monkeypatch.setattr(cache, "fetch", fetch)
    with pytest.raises(ValueError, match="changed during transfer"):
        cache.sync_once(root, "http://fixture")
    assert (root / "public/index.html").read_bytes() == b"previous safe generation"


def test_public_guard_failure_preserves_previous_generation(prepared, monkeypatch):
    root, _, _ = prepared
    monkeypatch.setattr(cache.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    with pytest.raises(ValueError, match="public validation"):
        cache.sync_once(root, "http://fixture")
    assert (root / "public/index.html").read_bytes() == b"previous safe generation"


def test_receipt_must_match_the_committed_tree(prepared, monkeypatch):
    root, raw, _ = prepared
    monkeypatch.setattr(
        cache,
        "fetch",
        lambda base, name, limit: (
            raw if name == "manifest.json" else b'{"schema_version":1,"served_public_sha256":"wrong"}'
        ),
    )
    with pytest.raises(ValueError, match="receipt"):
        cache.sync_once(root, "http://fixture")
    assert (root / "public/index.html").read_bytes() == b"previous safe generation"


def test_unchanged_tree_refreshes_receipt_without_download_or_rescan(prepared, monkeypatch):
    root, raw, status = prepared
    state = root / "state"
    state.mkdir(mode=0o700)
    (state / "serving-manifest.json").write_bytes(raw)
    monkeypatch.setattr(cache, "copy_file", lambda *a: pytest.fail("unchanged tree downloaded"))
    monkeypatch.setattr(cache.subprocess, "run", lambda *a, **k: pytest.fail("unchanged tree rescanned"))
    assert cache.sync_once(root, "http://fixture") is False
    assert (state / "publish-status.json").read_bytes() == status


@pytest.mark.parametrize("response,elapsed,probes", [("unchanged", 120, 7), ("failed", 120, 1), ("changed", 15, 1)])
def test_receipt_probes_only_wake_the_validated_refresh(prepared, monkeypatch, response, elapsed, probes):
    root, raw, status = prepared
    state = root / "state"
    state.mkdir(mode=0o700)
    (state / "serving-manifest.json").write_bytes(raw)
    (state / "publish-status.json").write_bytes(status)
    sleeps = []
    reads = []

    def probe(base, name, limit, *, timeout):
        reads.append((name, limit, timeout))
        if response == "failed":
            raise OSError("unreachable")
        return status if response == "unchanged" else b"untrusted hint"

    monkeypatch.setattr(cache.time, "monotonic", lambda: sum(sleeps))
    monkeypatch.setattr(cache.time, "sleep", sleeps.append)
    monkeypatch.setattr(cache, "fetch", probe)
    cache.wait_for_refresh(root, "http://fixture")
    assert sum(sleeps) == elapsed
    assert reads == [("publication-status.json", 65536, 5)] * probes
    assert (state / "publish-status.json").read_bytes() == status
    assert (state / "serving-manifest.json").read_bytes() == raw
    assert (root / "public/index.html").read_bytes() == b"previous safe generation"


def test_untrusted_hint_triggers_full_validation_and_failure_backoff(prepared, monkeypatch):
    root, raw, status = prepared
    state = root / "state"
    state.mkdir(mode=0o700)
    (state / "serving-manifest.json").write_bytes(raw)
    monkeypatch.setattr(sys, "argv", ["cache-refresh", "--root", str(root)])
    requests = []
    sleeps = []

    def read(base, name, limit, **kwargs):
        requests.append(name)
        if name == "manifest.json":
            return raw
        return status if len(requests) == 2 else b"{}"

    def stop(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise StopIteration

    monkeypatch.setattr(cache, "fetch", read)
    monkeypatch.setattr(cache.time, "sleep", stop)
    with pytest.raises(StopIteration):
        cache.main()
    assert sleeps == [15, 120]
    assert requests == [
        "manifest.json",
        "publication-status.json",
        "publication-status.json",
        "manifest.json",
        "publication-status.json",
    ]
    assert (state / "publish-status.json").read_bytes() == status


@pytest.mark.skipif(
    sys.platform != "linux", reason="descriptor-bound renameat2 promotion is qualified by native Linux CI"
)
def test_valid_generation_promotes_through_the_actual_public_guard(prepared):
    root, raw, status = prepared
    assert cache.sync_once(root, "http://fixture") is True
    assert (root / "public/index.html").read_bytes() == b"new safe generation"
    assert (root / "state/serving-manifest.json").read_bytes() == raw
    assert (root / "state/publish-status.json").read_bytes() == status
    assert not list(root.glob(".candidate-*"))


def _refused():
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def test_refused_connection_is_retried_with_backoff_then_succeeds(tmp_path, monkeypatch):
    """#1959: a new pod's first requests are refused until the network policy admits its address."""
    calls = []
    sleeps = []

    def flaky(root, base):
        calls.append(base)
        if len(calls) < 3:
            raise _refused()
        return True

    monkeypatch.setattr(cache, "sync_once", flaky)
    monkeypatch.setattr(cache.time, "sleep", sleeps.append)

    assert cache.sync_with_admission_retry(tmp_path, "http://origin") is True
    assert len(calls) == 3
    assert sleeps == [1.0, 2.0]


def test_refused_connection_retry_is_bounded(tmp_path, monkeypatch):
    clock = {"now": 0.0}
    monkeypatch.setattr(cache.time, "monotonic", lambda: clock["now"])

    def advance(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(cache.time, "sleep", advance)

    def always_refused(root, base):
        raise _refused()

    monkeypatch.setattr(cache, "sync_once", always_refused)
    with pytest.raises(urllib.error.URLError):
        cache.sync_with_admission_retry(tmp_path, "http://origin", budget=60)
    assert clock["now"] <= 60


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError(TimeoutError("timed out")),
        ValueError("generation hash mismatch"),
        OSError("disk full"),
    ],
)
def test_other_failures_are_not_retried(tmp_path, monkeypatch, error):
    calls = []

    def failing(root, base):
        calls.append(1)
        raise error

    monkeypatch.setattr(cache, "sync_once", failing)
    monkeypatch.setattr(cache.time, "sleep", lambda _s: pytest.fail("slept on a non-refused failure"))
    with pytest.raises(type(error)):
        cache.sync_with_admission_retry(tmp_path, "http://origin")
    assert calls == [1]
