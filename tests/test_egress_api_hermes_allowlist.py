"""#1496: api and hermes-iris egress is an explicit allowlist (in-cluster and public
tcp/443), never a host on the site's network or another public port. The api alone may also
submit mail (public tcp/587, egress-api-mail)."""

import ipaddress

import pytest
from test_egress_boundary import SITE_HOST, pod_labels, policies, rendered, selected  # noqa: F401

ALLOW = "egress-api-hermes-allowlist"
MAIL = "egress-api-mail"


@pytest.fixture(scope="module")
def allow(rendered):  # noqa: F811
    return policies(rendered)[ALLOW]


def test_api_and_hermes_have_the_allowlist_and_only_the_api_has_mail(rendered):  # noqa: F811
    egress = {name: p for name, p in policies(rendered).items() if "Egress" in p["spec"].get("policyTypes", [])}
    by_workload = {
        workload: sorted(name for name, p in egress.items() if selected(p["spec"]["podSelector"], labels))
        for workload, labels in pod_labels(rendered)
    }
    assert by_workload["verdify-api"] == [ALLOW, MAIL]
    assert by_workload["verdify-hermes-iris"] == [ALLOW]
    assert {w for w, names in by_workload.items() if ALLOW in names} == {"verdify-api", "verdify-hermes-iris"}
    assert {w for w, names in by_workload.items() if MAIL in names} == {"verdify-api"}


def reaches(policy, address, port):
    address = ipaddress.ip_address(address)
    for rule in policy["spec"]["egress"]:
        ports = rule.get("ports")
        if ports is not None and not any(p["port"] == port and p.get("protocol", "TCP") == "TCP" for p in ports):
            continue
        for peer in rule["to"]:
            block = peer["ipBlock"]
            if address in ipaddress.ip_network(block["cidr"]) and not any(
                address in ipaddress.ip_network(x) for x in block.get("except", [])
            ):
                return True
    return False


@pytest.mark.parametrize(
    "address,port",
    [
        ("10.43.0.10", 53),  # CoreDNS service
        ("10.42.6.239", 5432),  # verdify-db pod
        ("10.43.212.2", 8000),  # verdify-mcp
        ("104.18.94.41", 443),  # public HTTPS (Cloudflare, OpenAI)
    ],
)
def test_declared_dependencies_are_allowed(allow, address, port):
    assert reaches(allow, address, port), (address, port)


@pytest.mark.parametrize(
    "address,port",
    [
        *((SITE_HOST, port) for port in (22, 53, 80, 443, 502, 6053, 6443, 8123, 8973)),
        ("1.1.1.1", 53),  # public DNS
        ("104.18.94.41", 80),  # public, non-443
        ("104.18.94.41", 587),  # mail has its own policy, for the api alone
        ("100.64.0.1", 443),  # CGNAT
        ("169.254.169.254", 443),  # link-local metadata
    ],
)
def test_site_hosts_and_other_ports_are_refused(allow, address, port):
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
