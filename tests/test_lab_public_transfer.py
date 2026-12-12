"""The object-store receiver switches only after a complete, validated generation."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("lab_transfer", SCRIPTS / "lab-public-transfer.py")
transfer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transfer)


@pytest.fixture
def mirror(tmp_path, monkeypatch):
    root = tmp_path / "origin"
    data = {"body": b"generation one", "etag": '"one"'}
    calls = []

    def store(op, *args):
        calls.append((op, args))
        digest = hashlib.sha256(data["body"]).hexdigest()
        if op == "head-object":
            # The object store answers the publisher's `sha256` user metadata as `Sha256` (#1959).
            metadata = data.get("metadata", {"Sha256": digest})
            return {"ETag": data["etag"], "Metadata": metadata, "ContentLength": len(data["body"])}
        assert op == "get-object" and args[:2] == ("--if-match", data["etag"])
        Path(args[-1]).write_bytes(data.get("delivered", data["body"]))
        return {"ETag": data["etag"]}

    def unpack(path, candidate):
        content = path.read_bytes()
        (candidate / "index.html").write_bytes(content)
        return b'{"files":{}}', json.dumps({"test": content.decode()}).encode()

    def scan(args, **kwargs):
        assert args[1].endswith("check-public-output.py")
        assert Path(args[3]).parent == Path(args[5]).parent
        Path(args[3]).rename(Path(args[5]))

    monkeypatch.setattr(transfer, "object_store", store)
    monkeypatch.setattr(transfer, "unpack", unpack)
    monkeypatch.setattr(transfer.subprocess, "run", scan)
    return root, data, calls


def test_complete_generation_and_unchanged_read(mirror):
    root, data, calls = mirror
    assert transfer.receive(root)
    assert (root / "current/public/index.html").read_bytes() == data["body"]
    assert json.loads((root / "current/publication-status.json").read_bytes())["test"] == "generation one"
    assert not transfer.receive(root)
    assert [op for op, _ in calls] == ["head-object", "get-object", "head-object"]


def test_incomplete_get_preserves_active_files_and_receipt(mirror):
    root, data, _ = mirror
    assert transfer.receive(root)
    previous = (root / "current").readlink()
    data.update(body=b"generation two", etag='"two"', delivered=b"truncated")
    with pytest.raises(ValueError, match="incomplete"):
        transfer.receive(root)
    assert (root / "current").readlink() == previous
    assert (root / "current/public/index.html").read_bytes() == b"generation one"
    assert not list(root.glob(".incoming-*"))
    del data["delivered"]
    assert transfer.receive(root)
    assert (root / "current/public/index.html").read_bytes() == b"generation two"
    assert (root / previous / "public/index.html").read_bytes() == b"generation one"


def test_failed_privacy_scan_never_switches_current(mirror, monkeypatch):
    root, data, _ = mirror
    transfer.receive(root)
    previous = (root / "current").readlink()
    data.update(body=b"private", etag='"two"')

    def fail(*args, **kwargs):
        raise transfer.subprocess.CalledProcessError(1, "check-public-output.py")

    monkeypatch.setattr(transfer.subprocess, "run", fail)
    with pytest.raises(transfer.subprocess.CalledProcessError):
        transfer.receive(root)
    assert (root / "current").readlink() == previous
    assert not list(root.glob(".incoming-*"))


@pytest.mark.parametrize("acknowledged", [True, False])
@pytest.mark.parametrize("staged", [True, False])
def test_publish_requires_acknowledgement_of_one_verified_object(tmp_path, monkeypatch, acknowledged, staged):
    root = tmp_path / "writer"
    (root / "manifests").mkdir(parents=True)
    (root / "state").mkdir()
    (root / "manifests/public.json").write_bytes(b"manifest")
    (root / "state/publish-status.json").write_bytes(b"running" if staged else b"receipt")
    candidate = root / "candidate" if staged else None
    if candidate:
        candidate.write_bytes(b"receipt")

    def pack(public, manifest, receipt, out):
        assert (public, manifest, receipt) == (root / "public", b"manifest", b"receipt")
        out.write_bytes(b"verified")

    calls = []

    def store(operation, *args):
        calls.append(operation)
        assert args[0] == "--body" and Path(args[1]).read_bytes() == b"verified"
        assert args[2:] == (
            "--content-type",
            "application/x-tar",
            "--metadata",
            "sha256=" + hashlib.sha256(b"verified").hexdigest(),
        )
        return {"ETag": '"owned"'} if acknowledged else {}

    monkeypatch.setattr(transfer, "pack", pack)
    monkeypatch.setattr(transfer, "object_store", store)
    if acknowledged:
        transfer.publish(root, tmp_path, candidate)
    else:
        with pytest.raises(ValueError, match="acknowledgement"):
            transfer.publish(root, tmp_path, candidate)
    assert calls == ["put-object"]
    assert list(tmp_path.iterdir()) == [root]


def test_local_metadata_refuses_oversize_and_link(tmp_path):
    data = tmp_path / "manifest"
    data.write_bytes(b"12345")
    with pytest.raises(ValueError, match="invalid"):
        transfer.read_metadata(data, 4)
    assert transfer.read_metadata(data, 5) == b"12345"
    link = tmp_path / "link"
    link.symlink_to(data)
    with pytest.raises(OSError):
        transfer.read_metadata(link, 5)


def test_store_metadata_key_case_is_accepted(mirror):
    """#1959: the store returns the publisher's `sha256` user metadata as `Sha256`."""
    root, data, _ = mirror
    digest = hashlib.sha256(data["body"]).hexdigest()
    for metadata in ({"Sha256": digest}, {"sha256": digest}, {"SHA256": digest}):
        assert transfer.object_digest({"Metadata": metadata}) == digest
    assert transfer.receive(root)
    assert (root / "current/public/index.html").read_bytes() == data["body"]


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"Sha-256": "0" * 64},
        {"Sha256": "not-a-digest"},
        {"Sha256": "a" * 64, "sha256": "b" * 64},
    ],
)
def test_missing_malformed_or_ambiguous_digest_fails_closed(mirror, metadata):
    root, data, calls = mirror
    data["metadata"] = metadata
    with pytest.raises(ValueError, match="invalid public object metadata"):
        transfer.receive(root)
    assert [op for op, _ in calls] == ["head-object"]
    assert not (root / "current").exists()
