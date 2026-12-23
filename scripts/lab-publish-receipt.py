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
# How long a publication counts as fresh, from the start of its run. The job runs once an hour, so two runs in a row
# may fail or be skipped.
FRESH_SECONDS = 3 * 3600
# A run that finds the database closed ends quietly up to this age of the last publication.
RECENT = timedelta(hours=6)


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _digest_file_hashes(files: dict[str, str]) -> str:
    canonical = json.dumps(files, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _files(root: Path) -> dict[str, str]:
    """Every file below root with its SHA-256."""
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            with path.open("rb") as stream:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    if not files:
        raise ValueError("a publication needs files")
    return files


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
    parser.add_argument("event", choices=("start", "failure", "success", "commit", "contention", "recent"))
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--class", dest="failure_class")
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--content-dir", type=Path)
    parser.add_argument("--public-dir", type=Path)
    parser.add_argument("--public-manifest", type=Path, help="written by success: the files of --public-dir")
    parser.add_argument("--source-uri")
    parser.add_argument("--freshness-seconds", type=int, default=FRESH_SECONDS)
    args = parser.parse_args()
    if args.event == "failure" and (not args.failure_class or not _CLASS.fullmatch(args.failure_class)):
        parser.error("failure requires a fixed class label")
    if args.event in ("success", "commit") and (
        args.candidate is None or not 60 <= args.freshness_seconds <= FRESH_SECONDS
    ):
        parser.error("success and commit require a private candidate path and bounded freshness")
    if args.event == "success" and not (
        args.content_dir and args.public_dir and args.public_manifest and args.source_uri
    ):
        parser.error("success requires both trees, a path for the public manifest and the source identity")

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
        if args.event == "recent":
            last = value["last_success"]
            if last and now - datetime.strptime(last["at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) <= RECENT:
                return 0
            raise SystemExit("The lab site has not been published for more than six hours")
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
            public = _files(args.public_dir)
            public_hash = _digest_file_hashes(public)
            args.public_manifest.write_text(json.dumps({"version": 1, "files": public}), encoding="utf-8")
            value["last_success"] = {
                "at_utc": _stamp(now),
                "fresh_until_utc": _stamp(deadline),
                "content_sha256": _digest_file_hashes(_files(args.content_dir)),
                "public_sha256": public_hash,
                # A fixed word of the bundle format: servers of an older release accept no other (lab_public_bundle.py).
                "source": "s3_content_prefix",
                "source_identity_sha256": "sha256:" + hashlib.sha256(args.source_uri.encode()).hexdigest(),
            }
            value["served_public_sha256"] = public_hash
            value["last_attempt"] = {"at_utc": _stamp(now), "outcome": "succeeded", "failure_class": None}
            if args.candidate.resolve().is_relative_to(state_dir.resolve()):
                raise ValueError("receipt candidate must be outside mirrored state")
            status_path = args.candidate
        _store(status_path, value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
