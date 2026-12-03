"""Validate the public file manifest and the matching consumer-facing publication receipt."""

import hashlib
import json
import re
from pathlib import PurePosixPath

MAX_MANIFEST = 16 * 1024 * 1024
MAX_FILE = 512 * 1024 * 1024
MAX_TREE = 1536 * 1024 * 1024


def manifest(raw: bytes) -> dict[str, str]:
    if len(raw) > MAX_MANIFEST:
        raise ValueError("manifest too large")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("files"), dict):
        raise ValueError("invalid manifest")
    files = value["files"]
    if not files or len(files) > 100000 or "index.html" not in files:
        raise ValueError("invalid public generation")
    for name, digest in files.items():
        if not isinstance(name, str) or not name or len(name) > 4096 or "\\" in name or "\x00" in name:
            raise ValueError("unsafe path")
        path = PurePosixPath(name)
        if path.is_absolute() or any(p in ("", ".", "..") for p in name.split("/")) or path.as_posix() != name:
            raise ValueError("unsafe path")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("invalid hash")
    return files


def check_receipt(raw: bytes, files: dict[str, str]) -> bytes:
    if len(raw) > 65536:
        raise ValueError("publication receipt too large")
    receipt = json.loads(raw)
    expected = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(files, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
    )
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema_version") != 1
        or receipt.get("served_public_sha256") != expected
    ):
        raise ValueError("publication receipt does not match the committed tree")
    return raw
