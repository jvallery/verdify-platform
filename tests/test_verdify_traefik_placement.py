"""The production tier-2 proxy keeps its worker-pool HA contract."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "deploy/k8s/overlays/prod/traefik/verdify-traefik-deployment.yaml"


def load_documents() -> list[dict]:
    return [document for document in yaml.safe_load_all(SOURCE.read_text()) if document]


def deployment(documents: list[dict]) -> dict:
    return next(
        document
        for document in documents
        if document.get("kind") == "Deployment" and document.get("metadata", {}).get("name") == "verdify-traefik"
    )


def placement_violations(deployment: dict) -> list[str]:
    violations: list[str] = []
    spec = deployment.get("spec", {})
    pod = spec.get("template", {}).get("spec", {})

    expected_selector = {"agentfleet.vallery.net/control-plane": "false"}
    if pod.get("nodeSelector") != expected_selector:
        violations.append("verdify-traefik must require exactly the non-control-plane worker selector")

    strategy = spec.get("strategy", {})
    rolling = strategy.get("rollingUpdate", {})
    if (
        spec.get("replicas") != 2
        or strategy.get("type") != "RollingUpdate"
        or rolling.get("maxUnavailable") != 0
        or rolling.get("maxSurge") != 1
    ):
        violations.append("verdify-traefik must retain the two-replica zero-unavailable rollout")

    hostname_spread = {
        "maxSkew": 1,
        "nodeTaintsPolicy": "Honor",
        "topologyKey": "kubernetes.io/hostname",
        "whenUnsatisfiable": "DoNotSchedule",
        "matchLabelKeys": ["pod-template-hash"],
        "labelSelector": {"matchLabels": {"app.kubernetes.io/name": "verdify-traefik"}},
    }
    circuit_preference = {
        **hostname_spread,
        "topologyKey": "vallery.net/power-circuit",
        "whenUnsatisfiable": "ScheduleAnyway",
    }
    # #1997 (STD-HA-08): the same hard spread across Proxmox hosts.
    host_spread = {**hostname_spread, "topologyKey": "topology.vallery.net/proxmox-host"}
    spread = pod.get("topologySpreadConstraints") or []
    if spread[:1] != [hostname_spread]:
        violations.append("verdify-traefik must retain hard hostname spread")
    if spread[1:2] != [host_spread]:
        violations.append("verdify-traefik must retain hard Proxmox host spread")
    if spread[2:] != [circuit_preference]:
        violations.append("verdify-traefik must use the revision-scoped circuit preference")

    if any(item.get("key") == "dedicated" for item in pod.get("tolerations", [])):
        violations.append("verdify-traefik must not tolerate a dedicated worker")

    persistent_claims = [
        volume.get("persistentVolumeClaim", {}).get("claimName")
        for volume in pod.get("volumes", [])
        if volume.get("persistentVolumeClaim")
    ]
    if persistent_claims:
        violations.append("verdify-traefik must remain stateless")

    return violations


def test_source_contract_passes() -> None:
    assert placement_violations(deployment(load_documents())) == []


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("control_plane", "exactly the non-control-plane worker selector"),
        ("hard_hostname", "exactly the non-control-plane worker selector"),
        ("soft_spread", "retain hard hostname spread"),
        ("ignore_taints", "retain hard hostname spread"),
        ("soft_host", "retain hard Proxmox host spread"),
        ("missing_circuit", "revision-scoped circuit preference"),
        ("hard_circuit", "revision-scoped circuit preference"),
        ("allow_unavailable", "two-replica zero-unavailable rollout"),
        ("pvc", "must remain stateless"),
        ("dedicated_toleration", "must not tolerate a dedicated worker"),
    ],
)
def test_negative_placement_contracts(mutation: str, expected: str) -> None:
    documents = copy.deepcopy(load_documents())
    workload = deployment(documents)
    pod = workload["spec"]["template"]["spec"]

    if mutation == "control_plane":
        pod["nodeSelector"]["agentfleet.vallery.net/control-plane"] = "true"
    elif mutation == "hard_hostname":
        pod["nodeSelector"]["kubernetes.io/hostname"] = "vm-k3s-node5"
    elif mutation == "soft_spread":
        pod["topologySpreadConstraints"][0]["whenUnsatisfiable"] = "ScheduleAnyway"
    elif mutation == "ignore_taints":
        del pod["topologySpreadConstraints"][0]["nodeTaintsPolicy"]
    elif mutation == "soft_host":
        pod["topologySpreadConstraints"][1]["whenUnsatisfiable"] = "ScheduleAnyway"
    elif mutation == "missing_circuit":
        pod["topologySpreadConstraints"].pop()
    elif mutation == "hard_circuit":
        pod["topologySpreadConstraints"][-1]["whenUnsatisfiable"] = "DoNotSchedule"
    elif mutation == "allow_unavailable":
        workload["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] = 1
    elif mutation == "pvc":
        pod["volumes"] = [{"name": "data", "persistentVolumeClaim": {"claimName": "unexpected"}}]
    elif mutation == "dedicated_toleration":
        pod["tolerations"] = [{"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"}]
    else:
        raise AssertionError(f"unhandled mutation: {mutation}")

    assert expected in "\n".join(placement_violations(workload))
