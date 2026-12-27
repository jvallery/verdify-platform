"""Rendered MCP identity and security-negative destination matrix (#1011)."""

import ipaddress

import pytest
from conftest import rendered_objects
from test_egress_boundary import SITE_HOST


@pytest.fixture(scope="module")
def rendered():
    return rendered_objects()


def selected(selector, labels):
    # An unhandled selector must not silently disappear from the additive-policy check:
    # every operator is evaluated, and an unknown one fails the test.
    for expression in selector.get("matchExpressions", []):
        key, operator, values = expression["key"], expression["operator"], expression.get("values", [])
        if operator == "In":
            matched = labels.get(key) in values
        elif operator == "NotIn":
            matched = labels.get(key) not in values
        elif operator == "Exists":
            matched = key in labels
        elif operator == "DoesNotExist":
            matched = key not in labels
        else:
            raise AssertionError(f"review selector operator {operator}")
        if not matched:
            return False
    return all(labels.get(key) == value for key, value in selector.get("matchLabels", {}).items())


def test_no_additive_escape_or_mounted_identity_token(rendered):
    labels = {"app.kubernetes.io/component": "mcp", "app.kubernetes.io/part-of": "verdify"}
    policies = [
        x
        for x in rendered
        if x
        and x["kind"] == "NetworkPolicy"
        and "Egress" in x["spec"].get("policyTypes", [])
        and selected(x["spec"]["podSelector"], labels)
    ]
    assert [x["metadata"]["name"] for x in policies] == ["verdify-mcp-egress"]
    deploy = next(x for x in rendered if x and x["kind"] == "Deployment" and x["metadata"]["name"] == "verdify-mcp")
    spec = deploy["spec"]["template"]["spec"]
    assert spec["serviceAccountName"] == "verdify-mcp" and spec["automountServiceAccountToken"] is False
    account = next(
        x for x in rendered if x and x["kind"] == "ServiceAccount" and x["metadata"]["name"] == "verdify-mcp"
    )
    assert account["automountServiceAccountToken"] is False and not account.get("secrets")
    assert not any(x and x["kind"] == "Secret" for x in rendered)
    assert not any(
        x
        and x["kind"] in {"RoleBinding", "ClusterRoleBinding"}
        and any(s.get("kind") == "ServiceAccount" and s.get("name") == "verdify-mcp" for s in x.get("subjects", []))
        for x in rendered
    )


def test_only_declared_cluster_clients_get_a_kubernetes_token(rendered):
    accounts = {
        x["metadata"]["name"]: x.get("automountServiceAccountToken", True)
        for x in rendered
        if x and x["kind"] == "ServiceAccount"
    }
    with_token = set()
    for x in rendered:
        spec = (x or {}).get("spec") or {}
        spec = spec.get("jobTemplate", {}).get("spec", spec)
        pod = spec.get("template", {}).get("spec") if isinstance(spec.get("template"), dict) else None
        if pod and pod.get("automountServiceAccountToken", accounts[pod.get("serviceAccountName", "default")]):
            with_token.add(x["metadata"]["name"])
    # The armed migrate hook asks the cluster whether the three clients are at 0. Disarmed, it has no token.
    armed = any(
        env["name"] == "VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE"
        for x in rendered
        if x and x["kind"] == "Job" and x["metadata"]["name"] == "verdify-migrate"
        for container in x["spec"]["template"]["spec"]["containers"]
        for env in container.get("env", [])
    )
    # Backup observers patch only their two receipt ConfigMaps (tested separately).
    assert with_token == {"verdify-ingestor", "verdify-backup-observe-base", "verdify-backup-observe-dump"} | (
        {"verdify-migrate"} if armed else set()
    )


def allowed(policy, address, port, protocol="TCP", pod_labels=None, namespace="verdify-prod"):
    address = ipaddress.ip_address(address)
    for rule in policy["spec"]["egress"]:
        if not any(p["port"] == port and p.get("protocol", "TCP") == protocol for p in rule["ports"]):
            continue
        for target in rule["to"]:
            if "ipBlock" in target:
                block = target["ipBlock"]
                if address in ipaddress.ip_network(block["cidr"]) and not any(
                    address in ipaddress.ip_network(x) for x in block.get("except", [])
                ):
                    return True
            elif pod_labels is not None:
                ns = (
                    target.get("namespaceSelector", {})
                    .get("matchLabels", {})
                    .get("kubernetes.io/metadata.name", "verdify-prod")
                )
                if namespace == ns and selected(target["podSelector"], pod_labels):
                    return True
    return False


@pytest.mark.parametrize(
    "address,port",
    [
        *((SITE_HOST, port) for port in (443, 2049, 6053, 6443)),
        ("10.43.0.1", 443),
        ("10.42.1.2", 443),
        (str(ipaddress.ip_network("172.16.0.0/12")[-2]), 443),
        ("169.254.169.254", 443),
        ("100.64.1.2", 443),
        ("1.1.1.1", 80),
        ("1.1.1.1", 53),
        ("2606:4700:4700::1111", 443),
    ],
)
def test_lan_metadata_cluster_and_other_ports_denied(rendered, address, port):
    policy = next(
        x for x in rendered if x and x["kind"] == "NetworkPolicy" and x["metadata"]["name"] == "verdify-mcp-egress"
    )
    assert not allowed(policy, address, port)


def test_only_declared_dns_and_database_paths(rendered):
    p = next(
        x for x in rendered if x and x["kind"] == "NetworkPolicy" and x["metadata"]["name"] == "verdify-mcp-egress"
    )
    assert not allowed(p, "1.1.1.1", 443)
    # MCP calls no model and no relay (#1352, #2199): no verdify-outbound port and no ingress pod.
    for port in (8081, 8082, 8083):
        assert not allowed(p, "10.42.1.4", port, pod_labels={"app.kubernetes.io/component": "outbound"})
    traefik = {"app.kubernetes.io/name": "traefik"}
    for port in (8080, 8000, 8443, 9443, 9444):
        assert not allowed(p, "10.42.5.6", port, pod_labels=traefik, namespace="traefik-apps")
    assert allowed(p, "10.42.1.2", 5432, pod_labels={"app.kubernetes.io/component": "db"})
    assert not allowed(p, "10.42.1.2", 5432, pod_labels={"app.kubernetes.io/component": "api"})
    assert not allowed(p, "10.42.1.2", 5432, pod_labels={"app.kubernetes.io/component": "db"}, namespace="other")
    for protocol in ["TCP", "UDP"]:
        assert allowed(p, "10.42.1.3", 53, protocol, {"k8s-app": "kube-dns"}, "kube-system")
        assert not allowed(p, "10.42.1.3", 53, protocol, {"k8s-app": "kube-dns"}, "other")
