"""#1351/#1363 (Jason 2026-11-05: Verdify runs local-only): egress-local-only bounds every
verdify-prod component without its own allowlist to its namespace, four of them also to the shared Traefik, and only the declared exceptions
keep public egress."""

import ipaddress

import pytest
from conftest import rendered_objects
from test_egress_api_hermes_allowlist import DNS
from test_egress_boundary import pod_labels, policies, selected

LOCAL = "egress-local-only"
SHARED = "egress-shared-traefik"
# Workloads whose own policy may reach the public internet, with the decision that allows it.
PUBLIC_BY_DECISION = {
    "verdify-outbound",  # Open-Meteo (accepted, #1351 row 6)
    "verdify-firmware-builder",  # GitHub/PlatformIO/PyPI at build time (accepted, #1351 D3)
    # #1496: both on egress-api-hermes-allowlist, public tcp/443 only. The api also sends mail (egress-api-mail, tcp/587).
    "verdify-api",  # Cloudflare Turnstile siteverify (accepted for now, #1351 row 7)
    "verdify-hermes-iris",  # api.openai.com (the Hermes arm of #1360)
}


@pytest.fixture(scope="module")
def rendered():
    return rendered_objects()


def reaches_public(policy):
    for rule in policy["spec"].get("egress", []):
        for peer in rule.get("to", [{}]):
            block = peer.get("ipBlock")
            if block is None:
                continue  # pod/namespace selectors stay in-cluster
            if not ipaddress.ip_network(block["cidr"]).is_private:
                return True
    return False


def test_local_only_allows_name_lookups_and_the_pods_of_the_namespace(rendered):
    local = policies(rendered)[LOCAL]
    assert local["spec"]["policyTypes"] == ["Egress"]
    pods, lookups = local["spec"]["egress"]
    assert pods == {"to": [{"podSelector": {}}]}
    assert lookups["to"] == [DNS]
    assert sorted((p["protocol"], p["port"]) for p in lookups["ports"]) == [("TCP", 53), ("UDP", 53)]


def test_only_the_callers_of_the_shared_traefik_reach_it(rendered):
    shared = policies(rendered)[SHARED]
    [rule] = shared["spec"]["egress"]
    [peer] = rule["to"]
    assert peer["namespaceSelector"] == {"matchLabels": {"kubernetes.io/metadata.name": "traefik-apps"}}
    assert peer["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "traefik"
    assert rule["ports"] == [{"protocol": "TCP", "port": 8443}]
    local = policies(rendered)[LOCAL]["spec"]["podSelector"]
    callers = {w: labels for w, labels in pod_labels(rendered) if selected(shared["spec"]["podSelector"], labels)}
    assert set(callers) == {"verdify-grafana", "verdify-greenhouse-brief", "verdify-lab-publisher", "verdify-vision"}
    assert all(selected(local, labels) for labels in callers.values())


def test_every_pod_is_bounded_and_only_declared_exceptions_reach_the_internet(rendered):
    egress = [p for p in policies(rendered).values() if "Egress" in p["spec"].get("policyTypes", [])]
    public = set()
    for workload, labels in pod_labels(rendered):
        mine = [p for p in egress if selected(p["spec"]["podSelector"], labels)]
        # A pod no Egress policy selects has unrestricted egress.
        assert mine, workload
        if any(reaches_public(p) for p in mine):
            public.add(workload)
    assert public <= PUBLIC_BY_DECISION, public - PUBLIC_BY_DECISION
    assert {"verdify-grafana", "verdify-mqtt", "verdify-traefik", "verdify-db"}.isdisjoint(public)


def test_an_unlabeled_pod_is_local_only(rendered):
    assert selected(policies(rendered)[LOCAL]["spec"]["podSelector"], {})
