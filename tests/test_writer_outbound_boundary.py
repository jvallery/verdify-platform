"""The complete rendered additive policy set must preserve the sole writer boundary."""

# Imported pytest fixture is intentionally reused by the tests below.
# ruff: noqa: F811

import pytest
from test_egress_boundary import SITE_HOST
from test_mcp_egress_boundary import allowed, rendered, selected  # noqa: F401


def policy(rendered, name):
    return next(x for x in rendered if x and x["kind"] == "NetworkPolicy" and x["metadata"]["name"] == name)


def test_writer_has_one_policy_and_exact_in_cluster_peers(rendered):
    labels = {"app.kubernetes.io/component": "ingestor", "app.kubernetes.io/part-of": "verdify"}
    policies = [
        x
        for x in rendered
        if x
        and x["kind"] == "NetworkPolicy"
        and "Egress" in x["spec"].get("policyTypes", [])
        and selected(x["spec"]["podSelector"], labels)
    ]
    assert len(policies) == 1
    p = policies[0]
    assert p["metadata"]["name"] == "allow-ingestor-device-egress"
    # Its devices and the API server endpoints are admitted by a policy kept outside this repository.
    blocks = [t["ipBlock"] for rule in p["spec"]["egress"] for t in rule["to"] if "ipBlock" in t]
    assert blocks == [{"cidr": "10.43.0.1/32"}]
    assert allowed(p, "10.43.0.1", 443)
    assert allowed(p, "10.42.1.2", 1883, pod_labels={"app.kubernetes.io/component": "mqtt-broker"})


def test_hydro_reader_secret_is_optional(rendered):
    writer = next(
        x for x in rendered if x and x["kind"] == "Deployment" and x["metadata"]["name"] == "verdify-ingestor"
    )
    pod = writer["spec"]["template"]["spec"]
    container = next(c for c in pod["containers"] if c["name"] == "ingestor")
    assert {e["name"]: e.get("value") for e in container["env"]}["VERDIFY_HYDRO_PROBE_TUYA_VERSION"] == "3.3"
    # A missing Secret must leave the reader idle, never block the sole writer's start.
    volume = next(v for v in pod["volumes"] if v["name"] == "hydro-probe")
    assert volume["secret"]["secretName"] == "verdify-hydro-probe" and volume["secret"]["optional"] is True
    mount = next(m for m in container["volumeMounts"] if m["name"] == "hydro-probe")
    assert mount == {"name": "hydro-probe", "mountPath": "/etc/verdify/hydro-probe", "readOnly": True}


@pytest.mark.parametrize(
    "address,port",
    [
        *((SITE_HOST, port) for port in (22, 443, 502, 1883, 2049, 3232, 6053, 6443, 6668, 8123, 8883)),
        ("1.1.1.1", 443),
        ("10.43.0.1", 6443),
    ],
)
def test_writer_site_hosts_and_direct_internet_denied(rendered, address, port):
    assert not allowed(policy(rendered, "allow-ingestor-device-egress"), address, port)


def test_relay_has_fixed_tls_destinations_and_never_logs_credentials(rendered):
    cm = next(
        x for x in rendered if x and x["kind"] == "ConfigMap" and x["metadata"]["name"] == "verdify-outbound-config"
    )
    conf = cm["data"]["default.conf"]
    assert "proxy_ssl_verify on;" in conf and "proxy_ssl_server_name on;" in conf
    # The cross-signed Open-Meteo chain requires two intermediates.
    assert "proxy_ssl_verify_depth 3;" in conf
    assert "access_log off;" in conf and "error_log /dev/stderr crit;" in conf
    for host, path in [
        ("api.open-meteo.com", "/v1/forecast"),
    ]:
        assert f"proxy_ssl_name {host};" in conf
        assert f"set $fixed_host {host};" in conf
        assert f"location = {path}" in conf
    assert "$http_host" not in conf and "$arg_" not in conf
    assert conf.count("location / { return 404; }") == 2
    assert "slack.com" not in conf and "listen 8082" not in conf  # #1352: no Slack destination
    # #1351: no OpenAI route (embeddings are Cortex embed.main since migration 296); Open-Meteo is the only one.
    assert "openai" not in conf and "listen 8081" not in conf
    relay = policy(rendered, "verdify-outbound-boundary")
    assert not allowed(relay, SITE_HOST, 443)
    assert not allowed(relay, "169.254.169.254", 443)
    assert allowed(relay, "1.1.1.1", 443)


def test_delivery_orders_ready_relay_then_clients_then_restrictions(rendered):
    by_name = {x["metadata"]["name"]: x for x in rendered if x and x["kind"] == "Deployment"}
    for name, wave in [("verdify-outbound", "0"), ("verdify-mcp", "10"), ("verdify-ingestor", "30")]:
        assert by_name[name]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == wave
    assert (
        policy(rendered, "allow-ingestor-device-egress")["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]
        == "40"
    )
    assert policy(rendered, "verdify-mcp-egress")["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "40"
    writer = by_name["verdify-ingestor"]
    assert writer["spec"]["replicas"] == 1 and writer["spec"]["strategy"]["type"] == "Recreate"
