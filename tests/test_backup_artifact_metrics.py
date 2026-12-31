"""The scrape reports artifacts, even when the backup job claims success."""

import importlib.util
import io
import json
import os
import ssl
import sys
import urllib.error
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
import product_metrics as pm

spec = importlib.util.spec_from_file_location(
    "observe_artifact", ROOT / "deploy/k8s/components/db-backup/src/observe-artifact.py"
)
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)
NOW = 1_800_000_000
PREFIX = "barman/database/base/"
BACKUP = PREFIX + "20270101T010000/"


class Store:
    def __init__(self, timestamp=NOW - 60, size=1234):
        self.timestamp, self.size = timestamp, size
        self.missing = False
        self.unreadable = False
        self.truncated = False
        self.info = b"status=DONE\n"
        self.extra = []

    def list_objects_v2(self, **kwargs):
        assert kwargs["MaxKeys"] <= 4096
        if self.unreadable:
            raise PermissionError
        if kwargs.get("Delimiter"):
            return {
                "IsTruncated": self.truncated,
                "CommonPrefixes": [] if self.missing else [{"Prefix": BACKUP}],
            }
        return {
            "Contents": [
                {"Key": BACKUP + "backup.info", "LastModified": datetime.fromtimestamp(self.timestamp, UTC)},
                {"Key": BACKUP + "data.tar.gz"},
                *self.extra,
            ]
        }

    def get_object(self, **kwargs):
        assert kwargs["Key"].endswith("backup.info")  # Never download the backup.
        return {"Body": io.BytesIO(self.info)}

    def head_object(self, **kwargs):
        return {"ContentLength": self.size}


def pair(directory, timestamp=NOW - 60, size=1234):
    for suffix in ("sha256", "roles.sql", "dump"):
        path = directory / f"verdify-20270101T010000Z.{suffix}"
        path.write_bytes(b"x" * (size if suffix == "dump" else 1))
        os.utime(path, (timestamp, timestamp))


def rendered(tmp_path, artifact, receipt, now=NOW):
    directory = tmp_path / artifact
    directory.mkdir(exist_ok=True)
    (directory / "receipt.json").write_text(json.dumps(receipt))
    return pm.ProductMetrics(groups=(), backup_observations_path=tmp_path, clock=lambda: now).render()


@pytest.mark.parametrize("artifact", ["dump", "base-backup"])
@pytest.mark.parametrize("case", ["healthy", "old", "empty", "missing", "unreadable"])
def test_artifact_to_scrape_ignores_job_success(tmp_path, monkeypatch, artifact, case):
    timestamp = NOW - (27 * 3600 if case == "old" else 60)
    size = 0 if case == "empty" else 1234
    store = Store(timestamp, size)
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    if case != "missing":
        pair(dumps, timestamp, size)
    store.missing = case == "missing"
    store.unreadable = case == "unreadable"
    if case == "unreadable":

        def denied(_):
            raise PermissionError

        monkeypatch.setattr(observer, "readable_file", denied)
    reader = (
        (lambda: observer.dump_metadata(dumps))
        if artifact == "dump"
        else (lambda: observer.base_metadata(store, "archive", PREFIX))
    )
    receipt = observer.observe(reader, clock=lambda: NOW)
    # No job status is consulted: a successful backup Job cannot mask these cases.
    text = rendered(tmp_path, artifact, receipt)
    status = {"missing": "missing", "unreadable": "unreadable"}.get(case, "ok")
    assert f'verdify_backup_observation_status{{artifact="{artifact}",status="{status}"}} 1' in text
    assert f'verdify_backup_observation_timestamp_seconds{{artifact="{artifact}"}} {NOW}' in text
    if status == "ok":
        assert f'verdify_backup_artifact_timestamp_seconds{{artifact="{artifact}"}} {timestamp}' in text
        assert f'verdify_backup_artifact_size_bytes{{artifact="{artifact}"}} {size}' in text
        again = observer.observe(reader, clock=lambda: NOW + 600)
        assert again["timestamp"] == timestamp  # Observation never rejuvenates a backup.
    else:
        assert f'verdify_backup_artifact_timestamp_seconds{{artifact="{artifact}"}}' not in text


def test_dump_partial_and_broken_newer_pair(tmp_path):
    pair(tmp_path)
    (tmp_path / "verdify-20270102T010000Z.dump.partial").write_text("unfinished")
    assert observer.dump_metadata(tmp_path) == (NOW - 60, 1234)
    (tmp_path / "verdify-20270102T010000Z.sha256").write_text("published")
    assert observer.observe(lambda: observer.dump_metadata(tmp_path))["status"] == "unreadable"


def test_dump_symlink_and_enumeration_limits(tmp_path, monkeypatch):
    pair(tmp_path)
    dump = tmp_path / "verdify-20270101T010000Z.dump"
    dump.unlink()
    dump.symlink_to(tmp_path / "verdify-20270101T010000Z.roles.sql")
    assert observer.observe(lambda: observer.dump_metadata(tmp_path))["status"] == "unreadable"
    monkeypatch.setattr(observer, "MAX_ENTRIES", 1)
    with pytest.raises(ValueError, match="limit"):
        observer.dump_metadata(tmp_path)


def test_base_listing_and_metadata_are_bounded():
    store = Store()
    store.truncated = True
    assert observer.observe(lambda: observer.base_metadata(store, "archive", PREFIX))["status"] == "unreadable"
    store.truncated = False
    store.info = b"x" * (observer.MAX_INFO_BYTES + 1)
    assert observer.observe(lambda: observer.base_metadata(store, "archive", PREFIX))["status"] == "unreadable"


def test_base_size_includes_parts_and_tablespaces():
    store = Store(size=42)
    store.extra = [{"Key": BACKUP + "data_0001.tar.gz"}, {"Key": BACKUP + "12345.tar.gz"}]
    assert observer.base_metadata(store, "archive", PREFIX) == (NOW - 60, 126)


def test_base_incomplete_marker_is_not_a_completed_backup():
    store = Store()
    store.info = b"status=STARTED\n"
    assert observer.base_metadata(store, "archive", PREFIX) is None


def test_base_skips_failed_newer_backup_but_not_broken_done(monkeypatch):
    store = Store()
    original = store.list_objects_v2

    def listing(**kwargs):
        if kwargs.get("Delimiter"):
            return {"CommonPrefixes": [{"Prefix": BACKUP}, {"Prefix": PREFIX + "20270102T010000/"}]}
        if kwargs["Prefix"] != BACKUP:
            return {"Contents": [{"Key": kwargs["Prefix"] + "backup.info"}]}
        return original(**kwargs)

    original_get = store.get_object

    def get(**kwargs):
        if not kwargs["Key"].startswith(BACKUP):
            return {"Body": io.BytesIO(b"status=FAILED\n")}
        return original_get(**kwargs)

    monkeypatch.setattr(store, "list_objects_v2", listing)
    monkeypatch.setattr(store, "get_object", get)
    assert observer.base_metadata(store, "archive", PREFIX) == (NOW - 60, 1234)
    monkeypatch.setattr(store, "get_object", original_get)
    assert observer.observe(lambda: observer.base_metadata(store, "archive", PREFIX))["status"] == "unreadable"


def test_zero_tablespace_cannot_hide_in_nonzero_total(monkeypatch):
    store = Store()
    store.extra = [{"Key": BACKUP + "12345.tar.gz"}]
    monkeypatch.setattr(
        store, "head_object", lambda **kwargs: {"ContentLength": 0 if "12345" in kwargs["Key"] else 1234}
    )
    assert observer.base_metadata(store, "archive", PREFIX) == (NOW - 60, 0)


def test_only_partial_dump_is_missing(tmp_path):
    (tmp_path / "verdify-20270102T010000Z.dump.partial").write_text("unfinished")
    assert observer.dump_metadata(tmp_path) is None


@pytest.mark.parametrize("artifact", ["dump", "base-backup"])
def test_old_good_receipt_cannot_mask_reader_failure(tmp_path, artifact):
    receipt = {"observed": NOW - 3601, "status": "ok", "timestamp": NOW - 7200, "size": 1234}
    text = rendered(tmp_path, artifact, receipt)
    assert f'artifact="{artifact}",status="stale"' in text
    assert f'verdify_backup_artifact_size_bytes{{artifact="{artifact}"}}' not in text
    receipt = {"observed": NOW, "status": "unreadable"}
    text = rendered(tmp_path, artifact, receipt)
    assert f'artifact="{artifact}",status="unreadable"' in text
    assert f'verdify_backup_artifact_size_bytes{{artifact="{artifact}"}}' not in text


@pytest.mark.parametrize(
    "receipt",
    [
        None,
        [],
        {},
        {"observed": "NaN"},
        {"observed": NOW, "status": "other"},
        {"observed": 10**400},
        {"observed": NOW + 61, "status": "missing"},
        {"observed": NOW, "status": "ok", "timestamp": NOW - 60, "size": 10**400},
    ],
)
def test_bad_receipt_has_bounded_unavailable_status(tmp_path, receipt):
    text = rendered(tmp_path, "dump", receipt)
    assert 'artifact="dump",status="unavailable"' in text
    assert "verdify_backup_artifact_size_bytes{" not in text


def test_no_receipts_keeps_scrape_alive(tmp_path):
    text = pm.ProductMetrics(groups=(), backup_observations_path=tmp_path).render()
    assert text.count('status="unavailable"') == 2


def test_deeply_nested_receipt_keeps_scrape_alive(tmp_path):
    directory = tmp_path / "dump"
    directory.mkdir()
    (directory / "receipt.json").write_text("[" * 1500 + "]" * 1500)
    text = pm.ProductMetrics(groups=(), backup_observations_path=tmp_path).render()
    assert text.count('status="unavailable"') == 2


def test_observers_are_bounded_readers_with_narrow_receipt_ownership():
    docs = list(yaml.safe_load_all((ROOT / "deploy/k8s/components/db-backup/artifact-observer.yaml").read_text()))
    receipts = [doc for doc in docs if doc["kind"] == "ConfigMap"]
    assert len(receipts) == 2
    assert all("data" not in receipt for receipt in receipts)
    role = next(doc for doc in docs if doc["kind"] == "Role")
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["configmaps"],
            "verbs": ["patch"],
            "resourceNames": [receipt["metadata"]["name"] for receipt in receipts],
        }
    ]
    jobs = [doc for doc in docs if doc["kind"] == "CronJob"]
    assert len(jobs) == 2
    for job in jobs:
        assert job["spec"]["concurrencyPolicy"] == "Forbid"
        template = job["spec"]["jobTemplate"]["spec"]
        assert template["activeDeadlineSeconds"] == 180
        assert template["backoffLimit"] == 0
        pod = template["template"]["spec"]
        assert "fsGroup" not in pod["securityContext"]  # No recursive ownership change on the NAS.
        assert all(mount["readOnly"] for mount in pod["containers"][0]["volumeMounts"])
        # The mount keeps the pod from writing. On the claim, readOnly failed the first mount of every run.
        assert not any(
            volume["persistentVolumeClaim"].get("readOnly")
            for volume in pod["volumes"]
            if "persistentVolumeClaim" in volume
        )
        assert not any(env["name"].startswith(("PG", "DB_")) for env in pod["containers"][0]["env"])


@pytest.mark.parametrize(
    "failure", ["transient", "persistent", "forbidden", "not_found", "unauthorized", "tls", "busy"]
)
def test_publication_retries_only_transport_with_identical_receipt(tmp_path, monkeypatch, failure):
    for name, value in {"namespace": "example", "token": "test-only", "ca.crt": "test-ca"}.items():
        (tmp_path / name).write_text(value)
    monkeypatch.setattr(observer, "SERVICE_ACCOUNT", tmp_path)
    context = object()

    def ssl_context(*, cafile):
        assert cafile == str(tmp_path / "ca.crt")
        return context

    monkeypatch.setattr(observer.ssl, "create_default_context", ssl_context)
    requests, gaps = [], []
    monkeypatch.setattr(observer.time, "sleep", gaps.append)

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def send(request, **kwargs):
        assert kwargs == {"context": context, "timeout": 10}
        assert request.get_method() == "PATCH"
        assert request.full_url.endswith("/configmaps/verdify-backup-observation-dump")
        requests.append(request.data)
        if failure in {"forbidden", "not_found", "unauthorized"}:
            code = {"forbidden": 403, "not_found": 404, "unauthorized": 401}[failure]
            raise urllib.error.HTTPError(request.full_url, code, "rejected", {}, None)
        if failure == "tls":
            raise urllib.error.URLError(ssl.SSLCertVerificationError())
        if failure == "busy" and len(requests) <= 2:
            code = 429 if len(requests) == 1 else 503
            raise urllib.error.HTTPError(request.full_url, code, "busy", {}, None)
        if failure == "persistent" or len(requests) == 1:
            raise urllib.error.URLError(TimeoutError())
        return Response()

    monkeypatch.setattr(observer.urllib.request, "urlopen", send)
    receipt = {"observed": NOW, "status": "ok", "timestamp": NOW - 7200, "size": 1234}
    if failure in {"transient", "busy"}:
        observer.publish(receipt, "dump")
        assert len(requests) == (2 if failure == "transient" else 3)
        assert gaps == ([2] if failure == "transient" else [2, 2])
    else:
        with pytest.raises(RuntimeError, match="receipt publication"):
            observer.publish(receipt, "dump")
        assert len(requests) == (4 if failure == "persistent" else 1)
        assert gaps == ([2, 2, 2] if failure == "persistent" else [])
    assert len(set(requests)) == 1
    assert json.loads(json.loads(requests[0])["data"]["receipt.json"]) == receipt
