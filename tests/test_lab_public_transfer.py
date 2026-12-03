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
            return {"ETag": data["etag"], "Metadata": {"sha256": digest}, "ContentLength": len(data["body"])}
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
