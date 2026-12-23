#!/usr/bin/env python3
"""Publish or receive the one public artifact using the caller's scoped object-store identity."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from lab_cache_generation import MAX_MANIFEST
from lab_public_bundle import MAX_BUNDLE, MAX_RECEIPT, pack, unpack

KEY = "publication.tar"


def object_store(operation: str, *args: str) -> dict:
    bucket = os.environ["LAB_PUBLIC_BUCKET"]
    endpoint = os.environ["LAB_PUBLIC_S3_ENDPOINT_URL"]
    url = urlsplit(endpoint)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("invalid object-store endpoint")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        raise ValueError("invalid public bucket name")
    if not all(os.environ.get(key) for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")):
        raise ValueError("scoped object-store identity missing")
    command = [
        "aws",
        "--endpoint-url",
        endpoint,
        "--output",
        "json",
        "s3api",
        operation,
        "--bucket",
        bucket,
        "--key",
        KEY,
        *args,
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        timeout=360,
        check=False,
        env={**os.environ, "AWS_PAGER": "", "AWS_EC2_METADATA_DISABLED": "true"},
    )
    if result.returncode:
        raise OSError(f"public object {operation} failed")
    return json.loads(result.stdout)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_metadata(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("invalid local publication metadata")
        data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError("local publication metadata changed")
        return data


def publish(root: Path, scratch: Path, manifest: Path, receipt: Path) -> None:
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        body = Path(directory) / KEY
        pack(root / "public", read_metadata(manifest, MAX_MANIFEST), read_metadata(receipt, MAX_RECEIPT), body)
        digest = sha256(body)
        result = object_store(
            "put-object", "--body", str(body), "--content-type", "application/x-tar", "--metadata", "sha256=" + digest
        )
        if not result.get("ETag"):
            raise ValueError("public object write has no acknowledgement")
        print(f"public transfer committed sha256={digest} bytes={body.stat().st_size}", flush=True)


def object_digest(head: dict) -> str:
    """The publisher's sha256 user metadata, whatever case the store returns its key in.

    S3 user metadata keys are case-insensitive; the store answers this one as `Sha256`
    (#1959). Two keys that differ only in case and carry different values are refused.
    """
    metadata = head.get("Metadata") or {}
    if not isinstance(metadata, dict):
        return ""
    values = {value for key, value in metadata.items() if isinstance(key, str) and key.lower() == "sha256"}
    return values.pop() if len(values) == 1 else ""


def verify_private(path: Path) -> None:
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError("unsafe origin directory")


def receive(root: Path) -> bool:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    verify_private(root)
    # Reclaim only this mirror's interrupted staging directories inside its own emptyDir.
    for stale in root.glob(".incoming-*"):
        verify_private(stale)
        shutil.rmtree(stale)
    head = object_store("head-object")
    etag = head.get("ETag")
    digest = object_digest(head)
    size = head.get("ContentLength")
    if not etag or not re.fullmatch(r"[0-9a-f]{64}", digest) or type(size) is not int or not 0 < size <= MAX_BUNDLE:
        raise ValueError("invalid public object metadata")
    current = root / "current"
    target = None
    if current.exists() or current.is_symlink():
        target = os.readlink(current)
        if not re.fullmatch(r"generation-[0-9a-f]{64}", target):
            raise ValueError("unsafe active generation")
        verify_private(root / target)
        if target == "generation-" + digest:
            return False
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=root) as directory:
        scratch = Path(directory)
        archive = scratch / KEY
        result = object_store("get-object", "--if-match", etag, str(archive))
        if result.get("ETag") != etag or archive.stat().st_size != size or sha256(archive) != digest:
            raise ValueError("public object changed or incomplete")
        staged = scratch / "generation"
        staged.mkdir(mode=0o700)
        candidate = staged / "candidate"
        candidate.mkdir(mode=0o700)
        raw, status = unpack(archive, candidate)
        archive.unlink()
        # This scanner retains the file descriptors for the exact bytes it atomically promotes.
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("check-public-output.py")),
                "--root",
                str(candidate),
                "--promote-to",
                str(staged / "public"),
            ],
            capture_output=True,
            timeout=600,
            check=True,
        )
        (staged / "manifest.json").write_bytes(raw)
        (staged / "publication-status.json").write_bytes(status)
        destination = root / ("generation-" + digest)
        if destination.exists():
            # A process can stop between the validated directory rename and the serving switch.
            verify_private(destination)
            if current.is_symlink() and os.readlink(current) == destination.name:
                return False
            shutil.rmtree(destination)
        staged.rename(destination)
        link = scratch / "current"
        link.symlink_to(destination.name)
        os.replace(link, current)
        # Requests that already opened a file retain their descriptors. Keep one full predecessor.
        keep = {destination.name}
        if target is not None:
            keep.add(target)
        for previous in root.glob("generation-*"):
            if previous.name not in keep and re.fullmatch(r"generation-[0-9a-f]{64}", previous.name):
                verify_private(previous)
                shutil.rmtree(previous)
        print(f"public transfer installed sha256={digest} bytes={size}", flush=True)
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("publish", "receive"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--manifest", type=Path, help="the files of ROOT/public, for publish")
    parser.add_argument("--receipt", type=Path, help="the receipt of this publication, for publish")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.mode == "publish" and not (args.manifest and args.receipt):
        parser.error("publish requires --manifest and --receipt")
    while True:
        try:
            if args.mode == "publish":
                publish(args.root, args.scratch or Path(tempfile.gettempdir()), args.manifest, args.receipt)
                return 0
            receive(args.root)
            if args.once:
                return 0
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"public transfer {args.mode} failed ({type(exc).__name__})", file=sys.stderr, flush=True)
            if args.mode == "publish" or args.once:
                return 1
        time.sleep(120)


if __name__ == "__main__":
    raise SystemExit(main())
