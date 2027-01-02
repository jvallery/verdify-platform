#!/usr/bin/env python3
"""The complete migration inventory, checked before a ledger is written from it.

Two programs write a ledger without running the migrations: db/migrate.sh, which builds an empty database from the schema
snapshot, and scripts/gen-ledger-backfill.sh, which makes the audited baseline. Both take their rows from here, never from
the files that happen to be there: a file that is missing would leave its row out without an error.

  db/ledger/baseline-manifest.json   every migration up to 361, with its SHA-256. It is closed: no entry ever changes.
  scripts/migration-register.json    249 and every one from 254 on. A new migration goes only there.

Each file has to be there with its hash, and no other file may be. ``not_carried`` in the manifest is the one way for a
checkout to lack a file, and only for a file of the audited baseline: each database that gets a ledger row for one has its
effect already, and the delivery never runs it again. Its ledger row keeps the original hash.

``image_only`` names the files that only the migrate image has: db/Dockerfile.migrate takes them from an earlier image by
digest. A checkout may lack them when it says --checkout. Without it, as in the image, each has to be there with its hash.

Prints one line for each migration, in the order of the ledger: file name, number, SHA-256. With --audited only those of the
audited baseline. An inconsistent inventory prints nothing and ends with 1. Standard library only; it runs in the image too.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The newest migration when production got its ledger (scripts/gen-ledger-backfill.sh).
AUDITED_LAST = 206
# The newest one that the manifest names. The register has those after it.
MANIFEST_LAST = 361
# From this one on every migration is in the register too.
REGISTERED_FROM = 254
# SHA-256 of the manifest's "<sha256>  <file>" lines. A changed entry of a file that is not carried has no file to differ from.
MANIFEST_SHA256 = "95ef0398e6d367272685ff8a8d7366180b7a226f6c7834aa1ec3d1de2b037113"
NAME = re.compile(r"[0-9]{3}[a-zA-Z]?-[a-zA-Z0-9._-]+\.sql")


class InventoryError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise InventoryError(message)


def number(name):
    return int(name[:3])


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "a key is there twice")
    return dict(pairs)


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise InventoryError(f"{path.name} is missing or cannot be read") from None


def entries(items, source):
    """{file: SHA-256} of a list of entries, which has to be in the order of the ledger and without a repeat."""
    require(isinstance(items, list) and items, f"{source} has no list of files")
    for item in items:
        require(
            isinstance(item, dict)
            and isinstance(item.get("file"), str)
            and NAME.fullmatch(item["file"])
            and isinstance(item.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]),
            f"{source} has an invalid entry",
        )
    names = [item["file"] for item in items]
    require(all(a < b for a, b in zip(names, names[1:], strict=False)), f"{source} is out of order or repeats a file")
    return {item["file"]: item["sha256"] for item in items}


def inventory(root=ROOT, checkout=False):
    """{file: SHA-256} of every migration, after each check. Only a checkout may lack the files of ``image_only``."""
    manifest = read(root / "db/ledger/baseline-manifest.json")
    require(
        isinstance(manifest, dict) and set(manifest) == {"files", "not_carried", "image_only"},
        "the manifest has unexpected fields",
    )
    known = entries(manifest["files"], "the manifest")
    lines = "".join(f"{sha}  {name}\n" for name, sha in known.items())
    require(hashlib.sha256(lines.encode()).hexdigest() == MANIFEST_SHA256, "the manifest differs from its pin")

    register = entries(read(root / "scripts/migration-register.json"), "the register")
    expected = MANIFEST_LAST + 1
    for name, sha in register.items():
        seq = number(name)
        require(seq == 249 or seq >= REGISTERED_FROM, f"{name} is outside the register")
        if seq > MANIFEST_LAST:
            # Both a file and its register entry can be lost. The schema header anchors the end of this sequence.
            require(seq == expected, f"expected migration {expected}, found {name}")
            expected += 1
        else:
            require(name in known, f"{name} is registered but not in the manifest")
        require(known.setdefault(name, sha) == sha, f"{name} has two hashes")
    for name in known:
        if number(name) == 249 or number(name) >= REGISTERED_FROM:
            require(name in register, f"{name} is not registered")

    absent = manifest["not_carried"]
    require(isinstance(absent, list) and all(isinstance(name, str) for name in absent), "not_carried is not a list")
    require(len(set(absent)) == len(absent), "not_carried repeats a file")
    for name in absent:
        require(name in known and number(name) <= AUDITED_LAST, "not_carried names a file outside the audited baseline")
    elsewhere = manifest["image_only"]
    require(
        isinstance(elsewhere, list) and all(isinstance(name, str) for name in elsewhere), "image_only is not a list"
    )
    require(len(set(elsewhere)) == len(elsewhere), "image_only repeats a file")
    for name in elsewhere:
        require(name in known and number(name) > AUDITED_LAST, "image_only names no file after the audited baseline")

    files = {path.name: path for path in (root / "db/migrations").glob("*.sql")}
    for name in sorted(files.keys() - known.keys()):
        raise InventoryError(f"{name} is in no list")
    for name, sha in known.items():
        if name not in files:
            require(name in absent or (checkout and name in elsewhere), f"{name} is missing")
            continue
        path = files[name]
        require(path.is_file() and not path.is_symlink(), f"{name} is not a regular file")
        require(hashlib.sha256(path.read_bytes()).hexdigest() == sha, f"{name} differs from its hash")
    last = max(known)
    with (root / "db/schema.sql").open("rb") as schema:
        header = f"-- Campaign schema: db/migrations/{last} {known[last]}\n"
        require(schema.readline() == header.encode(), "renew the campaign schema before building the database")
    return dict(sorted(known.items()))


def main(argv):
    if len(set(argv)) != len(argv) or not set(argv) <= {"--audited", "--checkout"}:
        sys.exit("usage: migration-baseline.py [--audited] [--checkout]")
    try:
        known = inventory(checkout="--checkout" in argv)
    except (InventoryError, OSError) as exc:
        reason = exc if isinstance(exc, InventoryError) else "a file cannot be read"
        sys.exit(f"migration inventory refused: {reason}")
    for name, sha in known.items():
        if "--audited" not in argv or number(name) <= AUDITED_LAST:
            print(name, number(name), sha)


if __name__ == "__main__":
    main(sys.argv[1:])
