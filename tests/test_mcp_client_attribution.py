"""Source-only security boundary checks for the canonical MCP tunnel path (#1010)."""

from __future__ import annotations

import copy

import pytest
from test_verdify_traefik_file import MODULE
from test_verdify_traefik_file import documents as documents


def resource(documents, kind, name):
    return next(d for d in documents if d["kind"] == kind and d["metadata"]["name"] == name)


def test_mcp_tunnel_is_limited_and_ordinary_path_is_preserved(documents):
    # The shared ingress's own routes name this Service and these two ports (#2237).
    service = resource(documents, "Service", "verdify-traefik")["spec"]
    assert service["type"] == "ClusterIP"
    assert service["ports"] == [
        {"name": "web", "port": 80, "targetPort": "verdify-web", "protocol": "TCP"},
        {"name": "mcp-tunnel", "port": 81, "targetPort": "mcp-tunnel", "protocol": "TCP"},
    ]
    generated = MODULE.compile_routes(documents)["http"]
    trusted = generated["routers"]["verdify-t2-mcp-tunnel-0"]
    assert trusted["entryPoints"] == ["verdify-tunnel"]
    assert trusted["middlewares"] == ["verdify-strip-identity-headers", "verdify-mcp-rate-limit-tunnel"]
    assert generated["middlewares"]["verdify-mcp-rate-limit-tunnel"]["rateLimit"] == {
        "average": 5,
        "burst": 10,
        "sourceCriterion": {"requestHeaderName": "Cf-Connecting-Ip"},
    }
    assert generated["routers"]["verdify-t2-mcp-0"]["entryPoints"] == ["verdify-web"]
    assert generated["routers"]["verdify-t2-mcp-0"]["middlewares"] == [
        "verdify-strip-identity-headers",
        "verdify-strip-client-headers",
    ]
    assert generated["middlewares"]["verdify-strip-client-headers"] == {
        "headers": {"customRequestHeaders": {"Cf-Connecting-Ip": "", "Cf-Ray": "", "X-Forwarded-For": ""}}
    }


def test_api_tunnel_twin_keys_limits_on_cloudflare_client_only_there(documents):
    """network-infra#1104: per-client budgets exist only on the isolated listener."""
    generated = MODULE.compile_routes(documents)["http"]
    ordinary = resource(documents, "IngressRoute", "verdify-t2-api")["spec"]["routes"]
    twin = resource(documents, "IngressRoute", "verdify-t2-api-tunnel")["spec"]["routes"]
    assert [r["match"] for r in twin] == [r["match"] for r in ordinary]
    assert [r["services"] for r in twin] == [r["services"] for r in ordinary]
    for index, limit in enumerate(["verdify-camera-rate-limit", "verdify-api-rate-limit"]):
        assert generated["routers"][f"verdify-t2-api-{index}"]["entryPoints"] == ["verdify-web"]
        assert generated["routers"][f"verdify-t2-api-{index}"]["middlewares"] == [
            "verdify-strip-identity-headers",
            "verdify-strip-client-headers",
            limit,
            "verdify-api-inflight",
        ]
        assert generated["routers"][f"verdify-t2-api-tunnel-{index}"]["entryPoints"] == ["verdify-tunnel"]
        assert generated["routers"][f"verdify-t2-api-tunnel-{index}"]["middlewares"] == [
            "verdify-strip-identity-headers",
            f"{limit}-tunnel",
            "verdify-api-inflight-tunnel",
            "verdify-api-inflight",
        ]
        peer, tunnel = (
            generated["middlewares"][limit]["rateLimit"],
            generated["middlewares"][f"{limit}-tunnel"]["rateLimit"],
        )
        assert peer["sourceCriterion"] == {"ipStrategy": {"depth": 0}}
        assert tunnel["sourceCriterion"] == {"requestHeaderName": "Cf-Connecting-Ip"}
        assert (tunnel["average"], tunnel["burst"]) == (peer["average"], peer["burst"])
    # One visitor cannot fill the origin's total, which stays as the last limit.
    visitor = generated["middlewares"]["verdify-api-inflight-tunnel"]["inFlightReq"]
    assert visitor["sourceCriterion"] == {"requestHeaderName": "Cf-Connecting-Ip"}
    assert 0 < visitor["amount"] < generated["middlewares"]["verdify-api-inflight"]["inFlightReq"]["amount"]
    # The header-keyed limits must never be reachable from the ordinary listener.
    for name, router in generated["routers"].items():
        if any(m.endswith(("-rate-limit-tunnel", "-inflight-tunnel")) for m in router.get("middlewares", [])):
            assert router["entryPoints"] == ["verdify-tunnel"], name


@pytest.mark.parametrize("mutation", ["middleware", "ordinary_listener", "extra_route", "host"])
def test_trusted_api_route_cannot_expand_silently(documents, mutation):
    candidate = copy.deepcopy(documents)
    spec = resource(candidate, "IngressRoute", "verdify-t2-api-tunnel")["spec"]
    route = spec["routes"][1]
    if mutation == "middleware":
        route["middlewares"] = [{"name": "verdify-strip-identity-headers"}]
    elif mutation == "ordinary_listener":
        spec["entryPoints"] = ["verdify-web"]
    elif mutation == "extra_route":
        spec["routes"].append({**copy.deepcopy(route), "match": "Host(`lab.verdify.ai`)"})
    else:
        route["match"] = "Host(`lab.verdify.ai`)"
    with pytest.raises(ValueError, match="trusted API route contract changed"):
        MODULE.compile_routes(candidate)


@pytest.mark.parametrize("mutation", ["host", "path", "backend", "middleware", "ordinary_listener", "extra_route"])
def test_trusted_route_cannot_expand_silently(documents, mutation):
    candidate = copy.deepcopy(documents)
    spec = resource(candidate, "IngressRoute", "verdify-t2-mcp-tunnel")["spec"]
    route = spec["routes"][0]
    if mutation == "host":
        route["match"] = "Host(`api.verdify.ai`) && PathPrefix(`/mcp`)"
    elif mutation == "path":
        route["match"] = "Host(`mcp.verdify.ai`)"
    elif mutation == "backend":
        route["services"] = [{"name": "verdify-api", "port": 8080}]
    elif mutation == "middleware":
        route["middlewares"] = []
    elif mutation == "ordinary_listener":
        spec["entryPoints"] = ["verdify-web"]
    else:
        spec["routes"].append(copy.deepcopy(route))
    with pytest.raises(ValueError, match="trusted MCP route contract changed"):
        MODULE.compile_routes(candidate)


@pytest.mark.parametrize("limit", ["verdify-graphs-rate-limit-tunnel", "verdify-graphs-inflight-tunnel"])
def test_ordinary_listener_rejects_header_keyed_limits(documents, limit):
    candidate = copy.deepcopy(documents)
    spec = resource(candidate, "IngressRoute", "verdify-t2-graphs")["spec"]
    spec["routes"][0]["middlewares"].append({"name": limit})
    with pytest.raises(ValueError, match="header-based limits"):
        MODULE.compile_routes(candidate)


def test_graphs_tunnel_rejects_a_missing_guard(documents):
    candidate = copy.deepcopy(documents)
    spec = resource(candidate, "IngressRoute", "verdify-t2-graphs-tunnel")["spec"]
    spec["routes"][1]["middlewares"].pop()
    with pytest.raises(ValueError, match="trusted GRAPHS route contract changed"):
        MODULE.compile_routes(candidate)


@pytest.mark.parametrize("name", ["verdify-t2-api", "verdify-t2-lab", "verdify-t2-mcp", "verdify-t2-graphs"])
def test_other_routes_cannot_attach_to_trusted_listener(documents, name):
    candidate = copy.deepcopy(documents)
    resource(candidate, "IngressRoute", name)["spec"]["entryPoints"] = ["verdify-tunnel"]
    with pytest.raises(ValueError, match="outside the Verdify HTTP boundary"):
        MODULE.compile_routes(candidate)


def tunnel_admissions(documents):
    # NetworkPolicies are additive: inspect every rendered policy selecting the
    # proxy, including a possible broad namespace default, not only the new one.
    proxy = resource(documents, "Deployment", "verdify-traefik")["spec"]["template"]["metadata"]["labels"]
    admissions = []
    for policy in [d for d in documents if d["kind"] == "NetworkPolicy"]:
        selector = policy["spec"]["podSelector"]
        if any(proxy.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
            continue
        if any(
            (e["operator"] == "In" and proxy.get(e["key"]) not in e["values"])
            or (e["operator"] == "NotIn" and proxy.get(e["key"]) in e["values"])
            or (e["operator"] == "Exists" and e["key"] not in proxy)
            or (e["operator"] == "DoesNotExist" and e["key"] in proxy)
            for e in selector.get("matchExpressions", [])
        ):
            continue
        for rule in policy["spec"].get("ingress", []):
            if not rule.get("ports") or any(
                p.get("protocol", "TCP") == "TCP"
                and (
                    "port" not in p
                    or p["port"] == "mcp-tunnel"
                    or isinstance(p["port"], int)
                    and p["port"] <= 8001 <= p.get("endPort", p["port"])
                )
                for p in rule["ports"]
            ):
                admissions.append((policy["metadata"]["name"], rule))
    return admissions


def test_new_port_has_only_one_namespace_and_workload_scoped_ingress_grant(documents):
    admissions = tunnel_admissions(documents)
    assert admissions == [
        (
            "allow-verdify-mcp-tunnel-from-apps-ingress",
            {
                "from": [
                    {
                        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "traefik-apps"}},
                        "podSelector": {
                            "matchLabels": {
                                "app.kubernetes.io/name": "traefik",
                                "app.kubernetes.io/instance": "traefik-apps-traefik-apps",
                            }
                        },
                    }
                ],
                "ports": [{"port": 8001, "protocol": "TCP"}],
            },
        )
    ]


@pytest.mark.parametrize("mutation", ["namespace_only", "pod_only", "or_peers", "ip_block", "all_ports", "port_range"])
def test_broad_policy_regressions_are_detected(documents, mutation):
    candidate = copy.deepcopy(documents)
    rule = resource(candidate, "NetworkPolicy", "allow-verdify-mcp-tunnel-from-apps-ingress")["spec"]["ingress"][0]
    peer = rule["from"][0]
    if mutation == "namespace_only":
        del peer["podSelector"]
    elif mutation == "pod_only":
        del peer["namespaceSelector"]
    elif mutation == "or_peers":
        rule["from"] = [{"namespaceSelector": peer["namespaceSelector"]}, {"podSelector": peer["podSelector"]}]
    elif mutation == "ip_block":
        rule["from"] = [{"ipBlock": {"cidr": "10.42.0.0/16"}}]
    elif mutation == "all_ports":
        del rule["ports"]
    else:
        rule["ports"] = [{"port": 8000, "endPort": 9000, "protocol": "TCP"}]
    assert tunnel_admissions(candidate) != tunnel_admissions(documents)
    assert len(tunnel_admissions(candidate)) == 1


def test_logs_keep_only_routing_peer_status_and_bounded_provenance_headers(documents):
    args = resource(documents, "Deployment", "verdify-traefik")["spec"]["template"]["spec"]["containers"][0]["args"]
    settings = dict(arg[2:].split("=", 1) for arg in args)
    assert settings["accesslog.format"] == "json"
    assert settings["accesslog.fields.defaultmode"] == "drop"
    assert settings["accesslog.fields.headers.defaultmode"] == "drop"
    assert {
        k.removeprefix("accesslog.fields.names."): v
        for k, v in settings.items()
        if k.startswith("accesslog.fields.names.")
    } == {
        "StartUTC": "keep",
        "Duration": "keep",
        "ClientHost": "keep",
        "RequestHost": "keep",
        "RequestMethod": "keep",
        "RouterName": "keep",
        "entryPointName": "keep",
        "DownstreamStatus": "keep",
    }
    assert {
        k.removeprefix("accesslog.fields.headers.names."): v
        for k, v in settings.items()
        if k.startswith("accesslog.fields.headers.names.")
    } == {"Cf-Connecting-Ip": "keep", "Cf-Ray": "keep"}
    assert not any("forwardedheaders" in arg.lower() or "proxyprotocol" in arg.lower() for arg in args)
    assert settings["entryPoints.verdify-tunnel.address"] == ":8001/tcp"
    assert settings["entryPoints.verdify-tunnel.asDefault"] == "false"
    assert settings["entryPoints.verdify-web.asDefault"] == "true"
