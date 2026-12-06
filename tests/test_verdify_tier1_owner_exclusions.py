"""The Verdify tier-1 forwarder claims only explicit hosts (#2019)."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "deploy/k8s/overlays/prod/traefik/verdify-tier1-apps-forward.yaml"
# Every name the forwarder claims; each must be admitted for verdify-prod by the shared ingress.
CLAIMED = {name + ".verdify.ai" for name in ("ingress", "gateway", "api", "lab", "labs", "mcp", "graphs")}
HOST_GROUP = re.compile(r"^\s*Host\(`[^`]+`\)(\s*\|\|\s*Host\(`[^`]+`\))*\s*$")


def _routes():
    return yaml.safe_load(SOURCE.read_text())["spec"]["routes"]


def test_every_route_claims_only_explicit_hosts():
    claimed = set()
    for route in _routes():
        match = " ".join(route["match"].split())
        assert "HostRegexp" not in match
        assert "!Host" not in match
        assert HOST_GROUP.match(match), match
        claimed |= set(re.findall(r"Host\(`([^`]+)`\)", match))
    assert claimed == CLAIMED


def test_hosts_served_outside_verdify_prod_are_not_claimed():
    claimed = {h for r in _routes() for h in re.findall(r"Host\(`([^`]+)`\)", r["match"])}
    for name in ("www", "www-dev", "proposals-hello", "auth", "crm", "mqtt", "dashboard", "mta-sts", "unclaimed"):
        assert name + ".verdify.ai" not in claimed
    assert "verdify.ai" not in claimed


def test_fallback_origin_and_anchor_names_forward_with_hsts_only():
    route = yaml.safe_load(SOURCE.read_text())
    spec = route["spec"]
    fallback = spec["routes"][0]
    assert fallback["match"] == "Host(`ingress.verdify.ai`) || Host(`gateway.verdify.ai`)"
    assert spec["entryPoints"] == ["websecure", "web"]
    assert fallback["priority"] == 50
    assert fallback["services"] == [{"name": "verdify-traefik", "port": 80}]
    assert fallback["middlewares"] == [{"name": "hsts-only", "namespace": "network-infra"}]
    assert spec["tls"] == {}


def test_public_product_hosts_carry_shared_hsts_baseline():
    """network-infra#1104: HSTS baseline on api/lab/labs/mcp, not on graphs."""
    routes = _routes()
    hardened = routes[1]
    assert set(re.findall(r"Host\(`([^`]+)`\)", hardened["match"])) == {
        name + ".verdify.ai" for name in ("api", "lab", "labs", "mcp")
    }
    assert hardened["priority"] > routes[0]["priority"]
    assert hardened["middlewares"][0] == {"name": "baseline-headers-app-csp", "namespace": "network-infra"}
    assert hardened["services"] == routes[0]["services"]
    # graphs panels are iframed cross-origin by lab; SAMEORIGIN would break them.
    assert "graphs.verdify.ai" not in hardened["match"]


def test_graphs_host_carries_hsts_only():
    """network-infra#1104: graphs gets HSTS without the frame/CSP baseline."""
    routes = _routes()
    graphs = routes[2]
    assert graphs["match"] == "Host(`graphs.verdify.ai`)"
    assert graphs["priority"] > routes[0]["priority"]
    assert graphs["middlewares"] == [{"name": "hsts-only", "namespace": "network-infra"}]
    assert graphs["services"] == routes[0]["services"]
