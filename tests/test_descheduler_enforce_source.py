"""The verdify-descheduler source stays armed and local-registry only (#802, #1363).

Live has run in enforce mode since #234 GATE 6. A `--dry-run` (or `suspend: true`)
in this source would silently disarm it on the next sync of the manual
verdify-descheduler Application.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _documents() -> list[dict]:
    rendered = subprocess.run(
        ["kustomize", "build", str(ROOT / "deploy/k8s/descheduler")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [d for d in yaml.safe_load_all(rendered) if d]


def _cronjob() -> dict:
    jobs = [d for d in _documents() if d["kind"] == "CronJob"]
    assert [j["metadata"]["name"] for j in jobs] == ["descheduler"]
    return jobs[0]


def test_descheduler_source_is_enforcing_and_pulls_custody_copies() -> None:
    cronjob = _cronjob()
    assert cronjob["spec"]["suspend"] is False
    pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]
    assert pod["metadata"]["annotations"]["descheduler.alpha.kubernetes.io/evict"] == "true"
    spec = pod["spec"]
    assert spec["imagePullSecrets"] == [{"name": "zot-origin-cluster-pull"}]
    (container,) = spec["containers"]
    assert container["args"] == [
        "--policy-config-file=/policy-dir/policy.yaml",
        "--descheduling-interval=0",
        "--v=4",
    ]
    assert not any("dry-run" in part for part in container.get("command", []) + container["args"])
    for image in [c["image"] for c in spec["containers"] + spec.get("initContainers", [])]:
        assert image.startswith("registry.vallery.net/jvallery/mirror-"), image
        assert "@sha256:" in image, image


def test_the_namespace_reaches_only_the_kubernetes_api_and_dns() -> None:
    policies = [d for d in _documents() if d["kind"] == "NetworkPolicy"]
    (egress,) = [p for p in policies if "Egress" in p["spec"]["policyTypes"]]
    assert egress["spec"]["podSelector"] == {}
    reach = [
        (
            peer.get("ipBlock") or peer["podSelector"]["matchLabels"],
            sorted((p["protocol"], p["port"]) for p in rule["ports"]),
        )
        for rule in egress["spec"]["egress"]
        for peer in rule["to"]
    ]
    assert reach == [
        ({"cidr": "192.168.0.0/16"}, [("TCP", 6443)]),
        ({"cidr": "10.43.0.1/32"}, [("TCP", 443)]),
        ({"k8s-app": "kube-dns"}, [("TCP", 53), ("UDP", 53)]),
    ]
