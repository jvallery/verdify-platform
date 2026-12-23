"""Public bundle format, generation integrity, privacy and rollback boundary."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import lab_public_bundle as bundle  # noqa: E402


def metadata(files):
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    raw = json.dumps({"version": 1, "files": digests}).encode()
    public = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(digests, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
    )
    at = "2026-01-02T03:04:05Z"
    receipt = {
        "schema_version": 1,
        "last_contention_at_utc": None,
        "last_attempt": {"at_utc": at, "outcome": "succeeded", "failure_class": None},
        "last_success": {
            "at_utc": at,
            "fresh_until_utc": "2026-01-02T03:24:05Z",
            "public_sha256": public,
            "content_sha256": "sha256:" + "1" * 64,
            "source": "s3_content_prefix",
            "source_identity_sha256": "sha256:" + "2" * 64,
        },
        "served_public_sha256": public,
    }
    return raw, json.dumps(receipt).encode()


@pytest.fixture
def sample(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    files = {"index.html": b"home page", "sub/" + "z" * 110: b"nested page"}
    for name, data in files.items():
        dest = root / name
        dest.parent.mkdir(exist_ok=True)
        dest.write_bytes(data)
    raw, receipt = metadata(files)
    archive = tmp_path / "bundle.tar"
    fresh = tmp_path / "candidate"
    fresh.mkdir(mode=0o700)
    return root, files, raw, receipt, archive, fresh


def test_round_trip_numbered_ustar_deterministic(sample):
    root, files, raw, receipt, archive, fresh = sample
    bundle.pack(root, raw, receipt, archive)
    second = archive.with_suffix(".repeat")
    bundle.pack(root, raw, receipt, second)
    assert archive.read_bytes() == second.read_bytes()
    with tarfile.open(archive, mode="r:") as transport:
        assert transport.getnames() == ["manifest.json", "publication-status.json", "files/000000", "files/000001"]
        for index, name in enumerate(sorted(files)):
            assert transport.extractfile(f"files/{index:06d}").read() == files[name]
    assert bundle.unpack(archive, fresh) == (raw, receipt)
    assert {p.relative_to(fresh).as_posix(): p.read_bytes() for p in fresh.rglob("*") if p.is_file()} == files


@pytest.mark.parametrize("case", ["extra", "missing", "changed", "leaf-link", "directory-link", "hardlink", "fifo"])
def test_pack_rejects_uncommitted_or_nonregular_files(sample, case):
    root, _, raw, receipt, archive, _ = sample
    index = root / "index.html"
    if case == "extra":
        (root / "extra").write_text("unlisted")
    elif case == "missing":
        index.unlink()
    elif case == "changed":
        index.write_text("different")
    elif case == "leaf-link":
        moved = index.rename(root.parent / "moved")
        index.symlink_to(moved)
    elif case == "directory-link":
        subdir = root / "sub"
        moved = subdir.rename(root.parent / "moved")
        subdir.symlink_to(moved, target_is_directory=True)
    elif case == "hardlink":
        os.link(index, root.parent / "second-name")
    else:
        index.unlink()
        os.mkfifo(index)
    with pytest.raises((OSError, ValueError)):
        bundle.pack(root, raw, receipt, archive)
    assert not archive.exists()


def test_pack_detects_same_bytes_inode_replacement(sample, monkeypatch):
    root, files, raw, receipt, archive, _ = sample
    copy = bundle._copy_checked

    def replace(source, dest, size, digest):
        copy(source, dest, size, digest)
        substitute = root.parent / "replacement"
        substitute.write_bytes(files["index.html"])
        os.replace(substitute, root / "index.html")

    monkeypatch.setattr(bundle, "_copy_checked", replace)
    with pytest.raises(ValueError, match="changed|replaced"):
        bundle.pack(root, raw, receipt, archive)
    assert not archive.exists()


@pytest.mark.parametrize(
    "case",
    [
        "unsuccessful",
        "extra",
        "unredacted",
        "wrong-source",
        "bad-digest",
        "wrong-tree",
        "wrong-time",
        "invalid-date",
        "excess-lifetime",
        "duplicate",
        "minimal",
    ],
)
def test_rejects_nonpositive_or_nonpublic_receipt(sample, case):
    root, _, raw, receipt, archive, _ = sample
    record = json.loads(receipt)
    if case == "unsuccessful":
        record["last_attempt"]["outcome"] = "failed"
    elif case == "extra":
        record["other"] = "unlisted"
    elif case == "unredacted":
        record["last_success"]["source_uri"] = "unlisted"
    elif case == "wrong-source":
        record["last_success"]["source"] = "local"
    elif case == "bad-digest":
        record["last_success"]["content_sha256"] = "unknown"
    elif case == "wrong-tree":
        record["last_success"]["public_sha256"] = "sha256:" + "3" * 64
    elif case == "wrong-time":
        record["last_attempt"]["at_utc"] = "2026-01-02T03:03:05Z"
    elif case == "invalid-date":
        record["last_contention_at_utc"] = "2026-01-36T03:04:05Z"
    elif case == "excess-lifetime":
        record["last_success"]["fresh_until_utc"] = "2027-01-02T03:24:05Z"
    elif case == "minimal":
        record = {k: record[k] for k in ("schema_version", "served_public_sha256")}
    supplied = json.dumps(record).encode()
    if case == "duplicate":
        supplied = supplied.replace(b'"schema_version": 1', b'"schema_version": 0, "schema_version": 1')
    with pytest.raises(ValueError):
        bundle.pack(root, raw, supplied, archive)
    assert not archive.exists()


def alter_header(data, pos, update):
    member = tarfile.TarInfo.frombuf(bytes(data[pos : pos + 512]), "ascii", "strict")
    update(member)
    data[pos : pos + 512] = member.tobuf(format=tarfile.USTAR_FORMAT)


@pytest.mark.parametrize(
    "case", ["payload", "extra", "absent", "link", "renamed", "mode", "length", "pad", "junk", "truncated"]
)
def test_unpack_rejects_mutated_archives_without_publishing(sample, case):
    root, _, raw, receipt, archive, fresh = sample
    bundle.pack(root, raw, receipt, archive)
    data = bytearray(archive.read_bytes())
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as reader:
        first, last = reader.getmembers()[-2:]
    if case == "payload":
        data[first.offset_data] ^= 1
    elif case == "extra":
        data[-1024:-1024] = bundle._header("unexpected", 0)
    elif case == "absent":
        del data[last.offset : -1024]
    elif case == "link":
        alter_header(data, first.offset, lambda item: setattr(item, "type", tarfile.SYMTYPE))
    elif case == "renamed":
        alter_header(data, first.offset, lambda item: setattr(item, "name", "other"))
    elif case == "mode":
        alter_header(data, first.offset, lambda item: setattr(item, "mode", 0o777))
    elif case == "length":
        alter_header(data, first.offset, lambda item: setattr(item, "size", bundle.MAX_FILE + 1))
    elif case == "pad":
        data[first.offset_data + first.size] = 1
    elif case == "junk":
        data.extend(b"unlisted bytes")
    else:
        data.pop()
    archive.write_bytes(data)
    with pytest.raises((ValueError, OSError)):
        bundle.unpack(archive, fresh)
    assert list(fresh.iterdir()) == []


@pytest.mark.parametrize(
    "key,limit",
    [
        ("MAX_FILE", 2),
        ("MAX_TREE", 10),
        ("MAX_FILES", 1),
        ("MAX_DIRECTORIES", 1),
        ("MAX_DEPTH", 1),
        ("MAX_MANIFEST", 20),
        ("MAX_RECEIPT", 20),
        ("MAX_BUNDLE", 50),
    ],
)
def test_reader_enforces_limits(sample, monkeypatch, key, limit):
    root, _, raw, receipt, archive, fresh = sample
    bundle.pack(root, raw, receipt, archive)
    monkeypatch.setattr(bundle, key, limit)
    with pytest.raises(ValueError):
        bundle.unpack(archive, fresh)
    assert list(fresh.iterdir()) == []


def test_preserves_existing_output_and_candidate(sample):
    root, _, raw, receipt, archive, fresh = sample
    bundle.pack(root, raw, receipt, archive)
    prior = archive.read_bytes()
    with pytest.raises(FileExistsError):
        bundle.pack(root, raw, receipt, archive)
    assert archive.read_bytes() == prior
    existing = fresh / "keep"
    existing.write_bytes(b"existing")
    with pytest.raises(ValueError):
        bundle.unpack(archive, fresh)
    assert existing.read_bytes() == b"existing"


def test_requires_private_candidate_and_external_output(sample):
    root, _, raw, receipt, archive, fresh = sample
    with pytest.raises(ValueError):
        bundle.pack(root, raw, receipt, root / "output")
    bundle.pack(root, raw, receipt, archive)
    fresh.chmod(0o755)
    with pytest.raises(ValueError):
        bundle.unpack(archive, fresh)


@pytest.mark.parametrize("seconds", [59, 3 * 3600 + 1])
def test_writer_refuses_out_of_range_capture_lifetime(tmp_path, seconds):
    writer = Path(bundle.__file__).with_name("lab-publish-receipt.py")
    result = subprocess.run(
        [
            sys.executable,
            str(writer),
            "success",
            "--candidate",
            str(tmp_path / "candidate.json"),
            "--state-dir",
            str(tmp_path / "state"),
            "--freshness-seconds",
            str(seconds),
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2 and b"bounded freshness" in result.stderr
    assert not list(tmp_path.iterdir())


def test_release_writer_receipt_round_trip(sample):
    root, _, raw, _, archive, fresh = sample
    manifest_path = root.parent / "public-manifest.json"
    state = root.parent / "state"
    candidate = root.parent / "candidate.json"
    writer = Path(bundle.__file__).with_name("lab-publish-receipt.py")
    subprocess.run([sys.executable, str(writer), "start", "--state-dir", str(state)], check=True)
    subprocess.run(
        [
            sys.executable,
            str(writer),
            "success",
            "--candidate",
            str(candidate),
            "--state-dir",
            str(state),
            "--content-dir",
            str(root),
            "--public-dir",
            str(root),
            "--public-manifest",
            str(manifest_path),
            "--source-uri",
            "s3://fixture/public-content",
        ],
        check=True,
    )
    assert json.loads(manifest_path.read_bytes()) == json.loads(raw)
    raw = manifest_path.read_bytes()
    assert json.loads((state / "publish-status.json").read_bytes())["last_success"] is None
    receipt = candidate.read_bytes()
    assert b"s3://" not in receipt
    bundle.pack(root, raw, receipt, archive)
    assert bundle.unpack(archive, fresh) == (raw, receipt)


@pytest.mark.parametrize("name", ["../other", "unsafe\nname", "./item", "has//slash", "/absolute", "control\x7fname"])
def test_manifest_path_is_validated_before_public_tree_use(sample, name):
    root, files, _, _, archive, fresh = sample
    raw, receipt = metadata(files | {name: b"bytes"})
    with pytest.raises(ValueError):
        bundle.pack(root, raw, receipt, archive)
    assert not archive.exists()
    assert list(fresh.iterdir()) == []
