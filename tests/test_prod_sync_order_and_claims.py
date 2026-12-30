"""Render checks for the production overlay's sync order and claim protection (#2034 item B, #2062).

Argo CD applies one sync wave, then waits for it to be healthy before it applies the next, and it reads a
CronJob whose last run failed as Degraded. The lab publisher CronJob therefore sits in a wave after every
Deployment and StatefulSet, so a failed publisher run can no longer stop a production sync before a workload
is applied. Every PersistentVolumeClaim carries Prune=false,Delete=false (STD-IAC-23), so neither a prune
nor an Application delete removes a claim and its data. The Namespace carries the same, because deleting it
would take every object in it along.
"""

from __future__ import annotations

import pytest
from conftest import rendered_objects

WAVE = "argocd.argoproj.io/sync-wave"
SYNC_OPTIONS = "argocd.argoproj.io/sync-options"
WORKLOAD_KINDS = {"Deployment", "StatefulSet"}


@pytest.fixture(scope="module")
def prod() -> list[dict]:
    return rendered_objects()


def wave(document: dict) -> int:
    return int((document["metadata"].get("annotations") or {}).get(WAVE, "0"))


def test_publisher_cronjob_is_applied_after_every_workload(prod):
    publisher = [doc for doc in prod if doc["kind"] == "CronJob" and doc["metadata"]["name"] == "verdify-lab-publisher"]
    assert len(publisher) == 1
    publisher_wave = wave(publisher[0])
    workloads = [doc for doc in prod if doc["kind"] in WORKLOAD_KINDS]
    assert workloads
    late = [(doc["kind"], doc["metadata"]["name"], wave(doc)) for doc in workloads if wave(doc) >= publisher_wave]
    assert not late, f"workloads at or after the publisher's wave {publisher_wave}: {late}"


def test_every_claim_survives_prune_and_application_delete(prod):
    unprotected = [
        doc["metadata"]["name"]
        for doc in prod
        if doc["kind"] == "PersistentVolumeClaim"
        and not {"Prune=false", "Delete=false"}
        <= set(((doc["metadata"].get("annotations") or {}).get(SYNC_OPTIONS, "")).split(","))
    ]
    assert not unprotected


def test_production_namespace_survives_prune_and_application_delete(prod):
    namespaces = [doc for doc in prod if doc["kind"] == "Namespace"]
    assert [doc["metadata"]["name"] for doc in namespaces] == ["verdify-prod"]
    options = (namespaces[0]["metadata"].get("annotations") or {}).get(SYNC_OPTIONS, "")
    assert {"Prune=false", "Delete=false"} <= set(options.split(","))
