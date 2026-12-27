"""Bounded, read-only backup metadata observation; no backup or restore is run."""

from __future__ import annotations

import json
import os
import re
import signal
import ssl
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

MAX_ENTRIES = 4096
MAX_INFO_BYTES = 65536
MAX_BACKUPS = 64
DUMP_NAME = re.compile(r"verdify-\d{8}T\d{6}Z\.sha256")
BACKUP_ID = re.compile(r"\d{8}T\d{6}")
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def readable_file(path: Path) -> os.stat_result:
    # No content scan: opening and reading one byte detects permissions/I/O errors.
    # O_NONBLOCK and O_NOFOLLOW also refuse a symlink or an unexpected FIFO.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("not a regular file")
        os.read(fd, 1)
        return metadata
    finally:
        os.close(fd)


def dump_metadata(directory: Path) -> tuple[float, int] | None:
    candidates = []
    with os.scandir(directory) as entries:
        for count, entry in enumerate(entries, 1):
            if count > MAX_ENTRIES:
                raise ValueError("directory limit exceeded")
            if DUMP_NAME.fullmatch(entry.name):
                candidates.append(entry.name)
    if not candidates:
        return None
    # The manifest is published last; never promote an in-progress .partial file.
    marker = directory / max(candidates)
    marker_stat = readable_file(marker)
    dump = readable_file(marker.with_suffix(".dump"))
    roles = readable_file(marker.with_suffix(".roles.sql"))
    if not marker_stat.st_size or not roles.st_size:
        raise ValueError("incomplete pair")
    return dump.st_mtime, dump.st_size


def listing(client, bucket: str, prefix: str, **kwargs) -> dict:
    # One response, never an unbounded paginator. Retention keeps this small.
    result = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1000, **kwargs)
    if result.get("IsTruncated"):
        raise ValueError("object listing limit exceeded")
    return result


def base_metadata(client, bucket: str, prefix: str) -> tuple[float, int] | None:
    roots = listing(client, bucket, prefix, Delimiter="/").get("CommonPrefixes", [])
    backups = sorted(
        (row["Prefix"] for row in roots if BACKUP_ID.fullmatch(row["Prefix"][len(prefix) :].rstrip("/"))),
        reverse=True,
    )
    if len(backups) > MAX_BACKUPS:
        raise ValueError("backup catalog limit exceeded")
    for root in backups:
        objects = listing(client, bucket, root).get("Contents", [])
        info = next((obj for obj in objects if obj["Key"] == root + "backup.info"), None)
        if info is None:
            continue  # Upload in progress; backup.info is its completion marker.
        response = client.get_object(Bucket=bucket, Key=info["Key"])
        try:
            raw = response["Body"].read(MAX_INFO_BYTES + 1)
        finally:
            response["Body"].close()
        if len(raw) > MAX_INFO_BYTES:
            raise ValueError("backup metadata limit exceeded")
        fields = dict(line.split("=", 1) for line in raw.decode().splitlines() if "=" in line)
        if fields.get("status") != "DONE":
            continue
        # This producer uses gzip. Include all split data and tablespace archives;
        # require the main data object, and never fall back past a broken DONE backup.
        archives = [obj for obj in objects if obj["Key"].endswith(".tar.gz")]
        if not any(obj["Key"] == root + "data.tar.gz" for obj in archives):
            raise FileNotFoundError("completed backup has no data archive")
        # HEAD proves metadata readability for each archive, without downloading it.
        sizes = [client.head_object(Bucket=bucket, Key=obj["Key"])["ContentLength"] for obj in archives]
        # Zero in any constituent makes the set unusable, even if others have bytes.
        size = sum(sizes) if all(sizes) else 0
        return info["LastModified"].timestamp(), size
    return None


def observe(reader, clock=time.time) -> dict:
    observed = clock()
    try:
        artifact = reader()
    except Exception as error:  # A failed observation replaces any old healthy receipt.
        print(f"artifact observation failed: {type(error).__name__}", flush=True)
        return {"observed": observed, "status": "unreadable"}
    if artifact is None:
        return {"observed": observed, "status": "missing"}
    timestamp, size = artifact
    return {"observed": observed, "status": "ok", "timestamp": timestamp, "size": size}


def publish(receipt: dict, artifact: str) -> None:
    service_account = SERVICE_ACCOUNT
    namespace = (service_account / "namespace").read_text().strip()
    name = f"verdify-backup-observation-{artifact}"
    url = f"https://kubernetes.default.svc/api/v1/namespaces/{namespace}/configmaps/{name}"
    request = urllib.request.Request(
        url,
        data=json.dumps({"data": {"receipt.json": json.dumps(receipt)}}).encode(),
        headers={
            "Content-Type": "application/merge-patch+json",
            "Authorization": "Bearer " + (service_account / "token").read_text().strip(),
        },
        method="PATCH",
    )
    context = ssl.create_default_context(cafile=str(service_account / "ca.crt"))
    # A new pod can run before its network policy is programmed. Retry only the
    # identical, idempotent receipt PATCH, never the artifact observation. Four
    # ten-second attempts plus three two-second gaps fit inside the Job deadline.
    for attempt in range(4):
        print(json.dumps({"event": "receipt_publication", "attempt": attempt + 1, "started": time.time()}), flush=True)
        try:
            with urllib.request.urlopen(request, context=context, timeout=10) as response:
                if response.status != 200:
                    raise RuntimeError("receipt publication failed")
            return
        except urllib.error.HTTPError as error:
            if (error.code != 429 and not 500 <= error.code < 600) or attempt == 3:
                raise RuntimeError(f"receipt publication rejected: HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            cause = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(cause, ssl.SSLError) or attempt == 3:
                raise RuntimeError(f"receipt publication failed: {type(cause).__name__}") from None
        time.sleep(2)


def main() -> None:
    artifact = os.environ["ARTIFACT"]
    if artifact == "dump":

        def reader():
            return dump_metadata(Path("/backups"))
    elif artifact == "base-backup":
        import boto3
        from botocore.config import Config

        destination = urlparse(os.environ["ARCHIVE_DESTINATION"])
        client = boto3.client(
            "s3",
            endpoint_url=os.environ["ARCHIVE_ENDPOINT"],
            config=Config(connect_timeout=5, read_timeout=5, retries={"total_max_attempts": 2}),
        )
        prefix = destination.path.strip("/") + "/" + os.environ["ARCHIVE_SERVER_NAME"] + "/base/"

        def reader():
            return base_metadata(client, destination.netloc, prefix)
    else:
        raise ValueError("unknown artifact")

    def timeout(_signum, _frame):
        raise TimeoutError("observation deadline")

    signal.signal(signal.SIGALRM, timeout)
    # SDK retries or an uninterruptible filesystem call can outlast this alarm;
    # the Job deadline is the outer bound, and stale receipts then fail closed.
    signal.alarm(90)
    receipt = observe(reader)
    signal.alarm(0)
    publish(receipt, artifact)
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
