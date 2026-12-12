#!/usr/bin/env python3
"""Atomic, redacted publication receipt on the shared Lab cache PVC."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

_CLASS = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _digest_file_hashes(files: dict[str, str]) -> str:
    canonical = json.dumps(files, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _manifest_hash(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data["files"]
    if (
        data["version"] != 1
        or not isinstance(files, dict)
        or not all(
            isinstance(key, str) and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
            for key, value in files.items()
        )
    ):
        raise ValueError("invalid committed publication manifest")
    return _digest_file_hashes(files)


def _fresh_until(attempt: dict, now: datetime, seconds: int) -> datetime:
    if not attempt or attempt.get("outcome") != "running":
        raise ValueError("publication requires a running attempt")
    captured = datetime.strptime(attempt["at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    deadline = captured + timedelta(seconds=seconds)
    # A v1 public bundle requires at least 60 seconds between its two UTC stamps.
    if captured > now or deadline < now.replace(microsecond=0) + timedelta(seconds=60):
        raise ValueError("invalid or stale publication capture")
    return deadline


def _load(path: Path) -> dict:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return {
            "schema_version": 1,
            "last_attempt": None,
            "last_success": None,
            "last_contention_at_utc": None,
            "served_public_sha256": None,
        }
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_nlink != 1:
        raise ValueError("invalid publication receipt")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("invalid publication receipt") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("invalid publication receipt")
    return value


def _store(path: Path, value: dict) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".publish-status.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", choices=("start", "failure", "success", "commit", "contention"))
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--class", dest="failure_class")
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--public-dir", type=Path, help="legacy option, unpublished files never set the served hash")
    parser.add_argument("--content-manifest", type=Path)
    parser.add_argument("--public-manifest", type=Path)
    parser.add_argument("--source-uri")
    parser.add_argument("--freshness-seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.event == "failure" and (not args.failure_class or not _CLASS.fullmatch(args.failure_class)):
        parser.error("failure requires a fixed class label")
    if args.event in ("success", "commit") and (args.candidate is None or not 60 <= args.freshness_seconds <= 1800):
        parser.error("success and commit require a private candidate path and bounded freshness")
    if args.event == "success" and (
        args.content_manifest is None or args.public_manifest is None or not args.source_uri
    ):
        parser.error("success requires manifests and source identity")

    state_dir = args.state_dir
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state_dir.is_symlink() or not state_dir.is_dir():
        raise ValueError("invalid publication state directory")
    status_path = state_dir / "publish-status.json"
    lock_path = state_dir / ".publish-status.lock"
    # A separate receipt lock lets a skipped contender append its classification
    # without interfering with the long-held cache/publication lock.
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock_metadata = os.fstat(lock_fd)
    if not stat.S_ISREG(lock_metadata.st_mode) or lock_metadata.st_uid != os.getuid() or lock_metadata.st_nlink != 1:
        os.close(lock_fd)
        raise ValueError("invalid publication receipt lock")
    with os.fdopen(lock_fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        value = _load(status_path)
        now = _now()
        if args.event == "contention":
            value["last_contention_at_utc"] = _stamp(now)
        elif args.event == "start":
            value["last_attempt"] = {"at_utc": _stamp(now), "outcome": "running", "failure_class": None}
        elif args.event == "failure":
            # The local build tree may already contain an unpublished generation.
            # Only the acknowledged receipt identifies the last publication.
            value["served_public_sha256"] = (value["last_success"] or {}).get("public_sha256")
            value["last_attempt"] = {
                "at_utc": _stamp(now),
                "outcome": "failed",
                "failure_class": args.failure_class,
            }
        elif args.event == "commit":
            # The wrapper still holds the exclusive writer lock. Preserve any
            # contention recorded between sealing the bundle and its PUT.
            candidate = _load(args.candidate)
            success = candidate.get("last_success")
            if not success or candidate["last_attempt"]["outcome"] != "succeeded":
                raise ValueError("missing successful publication candidate")
            sealed = datetime.strptime(success["at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            deadline = _fresh_until(value["last_attempt"], sealed, args.freshness_seconds)
            if sealed > now or now >= deadline or success["fresh_until_utc"] != _stamp(deadline):
                raise ValueError("stale or mismatched publication candidate")
            candidate["last_contention_at_utc"] = value.get("last_contention_at_utc")
            value = candidate
        else:
            deadline = _fresh_until(value["last_attempt"], now, args.freshness_seconds)
            public_hash = _manifest_hash(args.public_manifest)
            value["last_success"] = {
                "at_utc": _stamp(now),
                "fresh_until_utc": _stamp(deadline),
                "content_sha256": _manifest_hash(args.content_manifest),
                "public_sha256": public_hash,
                "source": "s3_content_prefix",
                "source_identity_sha256": "sha256:" + hashlib.sha256(args.source_uri.encode()).hexdigest(),
            }
            value["served_public_sha256"] = public_hash
            value["last_attempt"] = {"at_utc": _stamp(now), "outcome": "succeeded", "failure_class": None}
            if args.candidate.resolve().is_relative_to(state_dir.resolve()):
                raise ValueError("receipt candidate must be outside mirrored state")
            status_path = args.candidate
        _store(status_path, value)
        if args.event == "start":
            print(int(now.timestamp()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
