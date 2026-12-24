"""scripts/longhorn_room.py: a copy of the database is made only when the storage says that it fits."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "longhorn_room_under_test", Path(__file__).resolve().parents[1] / "scripts/longhorn_room.py"
)
room = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(room)
GIB = 1 << 30
CLASS = {"numberOfReplicas": "2", "diskSelector": "nvme", "nodeSelector": "plane"}


def node(free=400, used=1000, **disk):
    return {
        "spec": {
            "allowScheduling": True,
            "tags": ["plane"],
            "disks": {"d": {"allowScheduling": True, "tags": ["nvme"], **disk}},
        },
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}, {"type": "Schedulable", "status": "True"}],
            "diskStatus": {
                "d": {"storageMaximum": 900 * GIB, "storageAvailable": free * GIB, "storageScheduled": used * GIB}
            },
        },
    }


@pytest.mark.parametrize(
    "machine, fits",
    [
        (node(), 1),
        (node(free=270), 0),  # 220 GiB would stay free, and Longhorn keeps 225
        (node(used=2210), 0),  # 2.5 times 900 GiB may be promised
        (node(allowScheduling=False), 0),
        (node(evictionRequested=True), 0),
        (node(tags=["bulk"]), 0),
        ({**node(), "status": {}}, 0),
    ],
)
def test_what_counts_as_room(machine, fits):
    assert room.machines_with_room([machine], CLASS, 50 * GIB, 250, 25) == fits


@pytest.mark.parametrize("machines, volumes, fits", [(2, 1, True), (1, 1, False), (2, 4, False)])
def test_every_replica_needs_a_machine_of_its_own(monkeypatch, machines, volumes, fits):
    def run(args, **_):
        answer = {
            "storageclass": {"parameters": CLASS},
            "nodes.longhorn.io": {"items": [node()] * machines},
            "storage-over-provisioning-percentage": {"value": "250"},
            "storage-minimal-available-percentage": {"value": "25"},
        }
        return subprocess.CompletedProcess(args, 0, json.dumps(next(v for k, v in answer.items() if k in args)), "")

    monkeypatch.setattr(room.subprocess, "run", run)
    if fits:
        assert "2 machines have it" in room.require_room(["kubectl"], "c", "50Gi", volumes)
    else:
        with pytest.raises(room.NoRoom, match="no room"):
            room.require_room(["kubectl"], "c", "50Gi", volumes)


def test_no_answer_is_no_room(monkeypatch):
    monkeypatch.setattr(room.subprocess, "run", lambda args, **_: subprocess.CompletedProcess(args, 1, "", "refused"))
    with pytest.raises(room.NoRoom, match="does not say"):
        room.require_room(["kubectl"], "c", "50Gi")
