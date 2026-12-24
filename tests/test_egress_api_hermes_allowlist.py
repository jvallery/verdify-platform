"""#1496: api and hermes-iris egress is an explicit allowlist (public tcp/443, name lookups and the pods that each one
calls), never another pod or Service of the cluster, a host on the site's network or another public port. The api alone
may also submit mail (public tcp/587, egress-api-mail)."""

import ipaddress
import re
from pathlib import Path

import pytest
from test_egress_boundary import SITE_HOST, pod_labels, policies, rendered, selected  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
ALLOW = "egress-api-hermes-allowlist"
MAIL = "egress-api-mail"
API_PODS = "egress-api-cluster"
HERMES_PODS = "egress-hermes-cluster"
COMPONENT = "app.kubernetes.io/component"
DNS = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
}


@pytest.fixture(scope="module")
def allow(rendered):  # noqa: F811
    return policies(rendered)[ALLOW]


def test_api_and_hermes_have_the_allowlist_and_only_the_api_has_mail(rendered):  # noqa: F811
    egress = {name: p for name, p in policies(rendered).items() if "Egress" in p["spec"].get("policyTypes", [])}
    by_workload = {
        workload: sorted(name for name, p in egress.items() if selected(p["spec"]["podSelector"], labels))
        for workload, labels in pod_labels(rendered)
    }
    assert by_workload["verdify-api"] == [API_PODS, ALLOW, MAIL]
    assert by_workload["verdify-hermes-iris"] == [ALLOW, HERMES_PODS]
    assert {w for w, names in by_workload.items() if ALLOW in names} == {"verdify-api", "verdify-hermes-iris"}
    assert {w for w, names in by_workload.items() if MAIL in names} == {"verdify-api"}


def reaches(policy, address, port):
    address = ipaddress.ip_address(address)
    for rule in policy["spec"]["egress"]:
        ports = rule.get("ports")
        if ports is not None and not any(p["port"] == port and p.get("protocol", "TCP") == "TCP" for p in ports):
            continue
        for peer in rule["to"]:
            block = peer.get("ipBlock")
            if block is None:
                continue
            if address in ipaddress.ip_network(block["cidr"]) and not any(
                address in ipaddress.ip_network(x) for x in block.get("except", [])
            ):
                return True
    return False


def test_public_https_is_allowed(allow):
    assert reaches(allow, "104.18.94.41", 443)  # Cloudflare, OpenAI


def pod_ports(rendered, name):  # noqa: F811
    """The pods that a policy of this file opens, by component, with their ports."""
    opened = {}
    for rule in policies(rendered)[name]["spec"]["egress"]:
        [peer] = rule["to"]
        assert set(peer) == {"podSelector"}, name
        assert set(peer["podSelector"]["matchLabels"]) == {COMPONENT}, name
        assert {p["protocol"] for p in rule["ports"]} == {"TCP"}, name
        opened[peer["podSelector"]["matchLabels"][COMPONENT]] = {p["port"] for p in rule["ports"]}
    return opened


def test_in_the_cluster_each_reaches_only_name_lookups_and_the_pods_it_calls(rendered, allow):  # noqa: F811
    lookups, https = allow["spec"]["egress"]
    assert lookups["to"] == [DNS]
    assert sorted((p["protocol"], p["port"]) for p in lookups["ports"]) == [("TCP", 53), ("UDP", 53)]
    assert "podSelector" not in str(https)
    assert pod_ports(rendered, API_PODS) == {"db": {5432}, "grafana": {3000, 8081}}
    assert pod_ports(rendered, HERMES_PODS) == {"mcp": {8000}}


def test_the_opened_ports_are_those_of_the_services_that_the_programs_call(rendered):  # noqa: F811
    """A Service whose pods or ports move takes its caller's rule with it, or this fails."""
    services = {x["metadata"]["name"]: x["spec"] for x in rendered if x["kind"] == "Service"}
    pods = {
        x["metadata"]["name"]: x["spec"]["template"] for x in rendered if x["kind"] in {"Deployment", "StatefulSet"}
    }
    public = (ROOT / "verdify_public/grafana_public.py").read_text()
    called = {(host, int(port)) for host, port in re.findall(r'"http://([\w-]+):(\d+)', public)}
    assert called == {("verdify-grafana", 3000), ("verdify-grafana", 8081)}
    hermes = (ROOT / "deploy/k8s/components/hermes-iris/hermes-config.yaml").read_text()
    inside = set(re.findall(r"http://([\w-]+)\.verdify-prod\.svc:(\d+)", hermes))
    assert inside == {("verdify-mcp", "8000")}
    calls = [(API_PODS, "verdify-db", 5432), (HERMES_PODS, "verdify-mcp", 8000)]
    for policy, name, port in calls + [(API_PODS, host, number) for host, number in called]:
        [target] = [p.get("targetPort", port) for p in services[name]["ports"] if p["port"] == port]
        component = services[name]["selector"][COMPONENT]
        ports = [
            p
            for pod in pods.values()
            if pod["metadata"]["labels"].get(COMPONENT) == component
            for c in pod["spec"]["containers"]
            for p in c.get("ports", [])
        ]
        if isinstance(target, str):
            [target] = {p["containerPort"] for p in ports if p.get("name") == target}
        assert target in pod_ports(rendered, policy)[component], (name, port)


@pytest.mark.parametrize(
    "address,port",
    [
        *((SITE_HOST, port) for port in (22, 53, 80, 443, 502, 6053, 6443, 8123, 8973)),
        *((address, port) for address in ("10.42.6.239", "10.43.0.1") for port in (22, 443, 5432, 8000, 8080)),
        ("1.1.1.1", 53),  # public DNS
        ("104.18.94.41", 80),  # public, non-443
        ("104.18.94.41", 587),  # mail has its own policy, for the api alone
        ("100.64.0.1", 443),  # CGNAT
        ("169.254.169.254", 443),  # link-local metadata
    ],
)
def test_site_hosts_the_cluster_and_other_ports_are_refused(allow, address, port):
    assert not reaches(allow, address, port), (address, port)


def test_the_mail_policy_opens_public_587_and_nothing_else(rendered):  # noqa: F811
    mail = policies(rendered)[MAIL]
    assert reaches(mail, "104.18.94.41", 587)
    other_private = str(ipaddress.ip_network("172.16.0.0/12")[1])
    for address, port in (
        *(("104.18.94.41", port) for port in (25, 80, 443, 465)),
        *((address, 587) for address in (SITE_HOST, "10.43.0.10", "100.64.0.1", "169.254.169.254", other_private)),
    ):
        assert not reaches(mail, address, port), (address, port)
