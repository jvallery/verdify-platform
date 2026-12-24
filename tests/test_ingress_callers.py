"""Who may open a port in verdify-prod: each server answers its callers and nobody else. tests/test_database_port.py has the
database, tests/test_mcp_named_agents.py the named agents."""

import pytest
from conftest import rendered_objects
from test_egress_boundary import pod_labels, policies, selected

METRICS = {"kubernetes.io/metadata.name": "observability"}


@pytest.fixture(scope="module")
def rendered():
    return rendered_objects()


def callers(rendered, workload, port):
    """The workloads of the namespace that may open this port of a workload."""
    pods = dict(pod_labels(rendered))
    found = set()
    for policy in policies(rendered).values():
        if not selected(policy["spec"]["podSelector"], pods[workload]):
            continue
        for rule in policy["spec"].get("ingress") or []:
            if any(p["port"] == port for p in rule["ports"]):
                for peer in rule["from"]:
                    if "namespaceSelector" not in peer:
                        found |= {name for name, labels in pods.items() if selected(peer["podSelector"], labels)}
    return found


@pytest.mark.parametrize(
    ("workload", "port", "expected"),
    [
        ("verdify-api", 8080, {"verdify-traefik", "verdify-grafana-render-cache"}),
        ("verdify-mcp", 8000, {"verdify-traefik", "verdify-hermes-iris", "verdify-ingestor"}),
        ("verdify-grafana", 3000, {"verdify-traefik", "verdify-api"}),
        ("verdify-grafana", 8081, {"verdify-api"}),
        ("verdify-mqtt", 1883, {"verdify-ingestor"}),
        ("verdify-hermes-iris", 8642, {"verdify-ingestor"}),
    ],
)
def test_only_the_callers_of_a_server_reach_it(rendered, workload, port, expected):
    assert callers(rendered, workload, port) == expected


def test_another_namespace_comes_in_only_through_traefik_for_metrics_or_as_a_named_client(rendered):
    outside = {
        name
        for name, policy in policies(rendered).items()
        for rule in policy["spec"].get("ingress") or []
        for peer in rule["from"]
        if "namespaceSelector" in peer and peer["namespaceSelector"] != {"matchLabels": METRICS}
    }
    assert outside == {
        "allow-mcp-from-named-agents",
        "allow-operator-api-from-dashboard-web",
        "allow-verdify-mcp-tunnel-from-apps-ingress",
        "allow-verdify-traefik-from-apps-ingress",
    }
