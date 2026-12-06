"""Bounded, deterministic USTAR transport for one manifest-committed public tree.

The metadata precedes regular file members numbered in sorted manifest-path order.
Only validated manifest paths are used to build the private candidate.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tarfile
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from lab_cache_generation import MAX_FILE, MAX_MANIFEST, MAX_TREE, check_receipt, manifest

MAX_RECEIPT = 64 * 1024
MAX_FILES = 100_000
MAX_DIRECTORIES = 100_000
MAX_DEPTH = 128
BLOCK = tarfile.BLOCKSIZE
CHUNK = 1024 * 1024
MAX_BUNDLE = MAX_TREE + MAX_MANIFEST + MAX_RECEIPT + (MAX_FILES + 3) * 2 * BLOCK
DIR_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _keys_once(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate publication metadata key")
    return result


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("invalid publication timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _positive_receipt(raw, files):
    check_receipt(raw, files)
    record = json.loads(raw, object_pairs_hook=_keys_once)
    fields = {"schema_version", "served_public_sha256", "last_attempt", "last_success"}
    if set(record) - {"last_contention_at_utc"} != fields or type(record["schema_version"]) is not int:
        raise ValueError("unexpected publication receipt fields")
    attempt = record["last_attempt"]
    success = record["last_success"]
    success_fields = {
        "at_utc",
        "fresh_until_utc",
        "content_sha256",
        "public_sha256",
        "source",
        "source_identity_sha256",
    }
    if not isinstance(success, dict) or set(success) != success_fields:
        raise ValueError("invalid successful publication receipt")
    if attempt != {"at_utc": success["at_utc"], "outcome": "succeeded", "failure_class": None}:
        raise ValueError("publication attempt did not succeed")
    if success["source"] != "s3_content_prefix" or success["public_sha256"] != record["served_public_sha256"]:
        raise ValueError("publication source or generation mismatch")
    for key in ("source_identity_sha256", "content_sha256"):
        if not isinstance(success[key], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", success[key]):
            raise ValueError("invalid publication digest")
    lifetime = _timestamp(success["fresh_until_utc"]) - _timestamp(success["at_utc"])
    if not 60 <= lifetime.total_seconds() <= 86400:
        raise ValueError("invalid publication freshness interval")
    if record.get("last_contention_at_utc") is not None:
        _timestamp(record["last_contention_at_utc"])


def _validated(raw: bytes, receipt: bytes) -> dict[str, str]:
    if len(raw) > MAX_MANIFEST or len(receipt) > MAX_RECEIPT:
        raise ValueError("oversized publication metadata")
    supplied = json.loads(raw, object_pairs_hook=_keys_once)
    if not isinstance(supplied, dict) or set(supplied) != {"version", "files"} or type(supplied["version"]) is not int:
        raise ValueError("unexpected public manifest fields")
    del supplied
    files = manifest(raw)
    _positive_receipt(receipt, files)
    if len(files) > MAX_FILES:
        raise ValueError("generation has too many files")
    previous = []
    directories = 1
    for name in sorted(files):
        name.encode("utf-8")
        parts = name.split("/")[:-1]
        if len(parts) >= MAX_DEPTH or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValueError("unsafe public path")
        common = 0
        for left, right in zip(previous, parts, strict=False):
            if left != right:
                break
            common += 1
        directories += len(parts) - common
        if directories > MAX_DIRECTORIES:
            raise ValueError("generation has too many directories")
        previous = parts
    return files


def _identity(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _regular(s):
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError("expected a private regular file")


@contextmanager
def _directory(path):
    fd = os.open(path, DIR_FLAGS)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _source_file(root, name):
    parent = os.dup(root)
    try:
        *parts, leaf = name.split("/")
        for part in parts:
            child = os.open(part, DIR_FLAGS, dir_fd=parent)
            os.close(parent)
            parent = child
        with os.fdopen(os.open(leaf, READ_FLAGS, dir_fd=parent), "rb") as stream:
            _regular(os.fstat(stream.fileno()))
            yield stream
    finally:
        os.close(parent)


def _raise(error):
    raise error


def _inventory(root, expected):
    found = {}
    directories = 0
    total = 0
    for rel, children, names, fd in os.fwalk(".", dir_fd=root, follow_symlinks=False, onerror=_raise):
        directories += 1
        prefix = "" if rel == "." else rel.removeprefix("./") + "/"
        if directories > MAX_DIRECTORIES or prefix.count("/") >= MAX_DEPTH:
            raise ValueError("public directory limit")
        for child in children:
            if not stat.S_ISDIR(os.stat(child, dir_fd=fd, follow_symlinks=False).st_mode):
                raise ValueError("linked public directory")
        for leaf in names:
            path = prefix + leaf
            if path not in expected:
                raise ValueError("unlisted public file")
            info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
            _regular(info)
            total += info.st_size
            if info.st_size > MAX_FILE or total > MAX_TREE:
                raise ValueError("public size limit")
            found[path] = _identity(info)
    if found.keys() != expected.keys():
        raise ValueError("missing public file")
    return found


def _header(name, size):
    member = tarfile.TarInfo(name)
    member.size = size
    return member.tobuf(format=tarfile.USTAR_FORMAT)


def _copy_checked(source, dest, size, expected):
    remaining = size
    digest = hashlib.sha256()
    while remaining:
        chunk = source.read(min(CHUNK, remaining))
        if not chunk:
            raise ValueError("truncated public file")
        digest.update(chunk)
        dest.write(chunk)
        remaining -= len(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("public file hash mismatch")


def _entry(index):
    return f"files/{index:06d}"


def pack(public_dir: Path, manifest_bytes: bytes, receipt_bytes: bytes, output: Path) -> None:
    """Write a verified archive to a new file. A failed pack leaves output untouched."""
    files = _validated(manifest_bytes, receipt_bytes)
    if output.parent.resolve().is_relative_to(public_dir.resolve()):
        raise ValueError("publication archive must be outside the public tree")
    with _directory(public_dir) as root, tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        frozen = _inventory(root, files)
        stage = Path(tmp) / "bundle"
        with stage.open("xb") as dest:
            for label, raw in (("manifest.json", manifest_bytes), ("publication-status.json", receipt_bytes)):
                dest.write(_header(label, len(raw)))
                dest.write(raw)
                dest.write(bytes(-len(raw) % BLOCK))
            for idx, (name, expected) in enumerate(sorted(files.items())):
                with _source_file(root, name) as src:
                    info = os.fstat(src.fileno())
                    if _identity(info) != frozen[name]:
                        raise ValueError("public file changed before read")
                    dest.write(_header(_entry(idx), info.st_size))
                    _copy_checked(src, dest, info.st_size, expected)
                    if _identity(os.fstat(src.fileno())) != frozen[name]:
                        raise ValueError("public file changed during read")
                    dest.write(bytes(-info.st_size % BLOCK))
            dest.write(bytes(2 * BLOCK))
        if frozen != _inventory(root, files) or not os.path.samestat(os.fstat(root), public_dir.lstat()):
            raise ValueError("public generation replaced during pack")
        os.link(stage, output)


def _member_size(stream, name, limit):
    header = stream.read(BLOCK)
    try:
        member = tarfile.TarInfo.frombuf(header, "ascii", "strict")
    except (tarfile.HeaderError, UnicodeError) as error:
        raise ValueError("invalid publication archive header") from error
    if member.name != name or member.type != tarfile.REGTYPE or not 0 <= member.size <= limit:
        raise ValueError("unexpected public member or size")
    # Reject extended/sparse headers, links and metadata outside this writer's wire format.
    if header != _header(name, member.size):
        raise ValueError("noncanonical publication archive member")
    return member.size


def _padding(stream, size):
    count = -size % BLOCK
    if stream.read(count) != bytes(count):
        raise ValueError("invalid publication archive padding")


def _metadata(stream, name, limit):
    size = _member_size(stream, name, limit)
    raw = stream.read(size)
    if len(raw) != size:
        raise ValueError("truncated publication metadata")
    _padding(stream, size)
    return raw


def unpack(archive: Path, candidate: Path) -> tuple[bytes, bytes]:
    """Fill an existing empty private candidate atomically and return its metadata."""
    with _directory(candidate) as original, tempfile.TemporaryDirectory(dir=candidate.parent) as tmp:
        directory = os.fstat(original)
        if directory.st_mode & 0o077 or directory.st_uid != os.getuid() or os.listdir(original):
            raise ValueError("candidate must be an empty private directory")
        tree = Path(tmp) / "public"
        tree.mkdir(mode=0o700)
        with os.fdopen(os.open(archive, READ_FLAGS), "rb") as stream:
            info = os.fstat(stream.fileno())
            _regular(info)
            if info.st_size > MAX_BUNDLE:
                raise ValueError("publication archive size limit")
            raw = _metadata(stream, "manifest.json", MAX_MANIFEST)
            receipt = _metadata(stream, "publication-status.json", MAX_RECEIPT)
            files = _validated(raw, receipt)
            total = 0
            for idx, (name, expected) in enumerate(sorted(files.items())):
                size = _member_size(stream, _entry(idx), min(MAX_FILE, MAX_TREE - total))
                total += size
                dest = tree / name
                dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with dest.open("xb") as output:
                    _copy_checked(stream, output, size, expected)
                _padding(stream, size)
            if stream.read(2 * BLOCK) != bytes(2 * BLOCK) or stream.read(1):
                raise ValueError("invalid publication archive terminator")
            if _identity(os.fstat(stream.fileno())) != _identity(info) or not os.path.samestat(info, archive.lstat()):
                raise ValueError("publication archive replaced during read")
        if not os.path.samestat(directory, candidate.lstat()):
            raise ValueError("candidate replaced during unpack")
        os.replace(tree, candidate)
        return raw, receipt
