"""Does a new Longhorn volume fit? Read only: asked before a script makes a copy of the database that nobody deletes at once.

A replica fits on a disk that takes new replicas, has the tags the storage class asks for, stays above Longhorn's own
minimum of free space when the whole size is written, and stays within Longhorn's limit of promised space. Replicas of
one volume go to different machines, so the class needs as many machines with such a disk as it has replicas.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence

UNITS = {"": 1, "Ki": 1 << 10, "Mi": 1 << 20, "Gi": 1 << 30, "Ti": 1 << 40}


class NoRoom(RuntimeError):
    """The volume does not fit, or the cluster did not say so completely."""


def quantity(text: str) -> int:
    match = re.fullmatch(r"(\d+)(Ki|Mi|Gi|Ti|)", str(text))
    if not match:
        raise NoRoom(f"not a size: {text!r}")
    return int(match[1]) * UNITS[match[2]]


def _tags(text: str | None) -> set[str]:
    return {tag for tag in (text or "").split(",") if tag}


def machines_with_room(nodes: Sequence[dict], parameters: dict, size: int, promised: int, minimum: int) -> int:
    """How many machines have a disk for one replica of ``size`` bytes."""
    count = 0
    for node in nodes:
        spec, status = node.get("spec") or {}, node.get("status") or {}
        ready = {c.get("type"): c.get("status") for c in status.get("conditions") or []}
        if not spec.get("allowScheduling") or ready.get("Ready") != "True" or ready.get("Schedulable") == "False":
            continue
        if not _tags(parameters.get("nodeSelector")) <= set(spec.get("tags") or []):
            continue
        for name, disk in (spec.get("disks") or {}).items():
            now = (status.get("diskStatus") or {}).get(name) or {}
            if not disk.get("allowScheduling") or disk.get("evictionRequested"):
                continue
            if not _tags(parameters.get("diskSelector")) <= set(disk.get("tags") or []):
                continue
            total, free, used = (
                int(now.get(k) or 0) for k in ("storageMaximum", "storageAvailable", "storageScheduled")
            )
            limit = (total - int(disk.get("storageReserved") or 0)) * promised // 100
            if free - size > total * minimum // 100 and used + size <= limit:
                count += 1
                break
    return count


def require_room(kubectl: Sequence[str], storage_class: str, size: str, volumes: int = 1) -> str:
    """Raises NoRoom unless ``volumes`` new volumes of ``size`` fit; says in one line what it found."""

    def get(*args: str) -> dict:
        done = subprocess.run(
            [*kubectl, "--request-timeout=30s", *args, "-o", "json"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if done.returncode != 0:
            raise NoRoom("the cluster does not say how much room there is: " + done.stderr.strip()[-200:])
        return json.loads(done.stdout)

    parameters = get("get", "storageclass", storage_class).get("parameters") or {}
    longhorn = ("-n", "longhorn-system", "get")
    promised = int(get(*longhorn, "settings.longhorn.io", "storage-over-provisioning-percentage")["value"])
    minimum = int(get(*longhorn, "settings.longhorn.io", "storage-minimal-available-percentage")["value"])
    nodes = get(*longhorn, "nodes.longhorn.io")["items"]
    wanted = int(parameters.get("numberOfReplicas") or 3)
    # All of them on the same disks is the worst case.
    found = machines_with_room(nodes, parameters, quantity(size) * volumes, promised, minimum)
    if found < wanted:
        raise NoRoom(
            f"no room for {volumes} x {size} on {storage_class}: {found} machines have it, {wanted} are needed"
        )
    return f"room for {volumes} x {size} on {storage_class}: {found} machines have it, {wanted} are needed"
