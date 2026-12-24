"""Every pod is bounded by an egress policy, and no policy here names a host on the site's network.

A device client gets its devices from policies kept outside this repository (deploy/k8s/SECRETS.md,
"Device endpoints"), so the policies in this repository must hold without them."""

import ipaddress

import pytest
from conftest import rendered_objects

SITE = ipaddress.ip_network("192.168.0.0/16")
# Some host on the site's own network. Its real hosts are not in this repository, so a check that a
# pod cannot reach "the controller" or "the NAS" is a check that it cannot reach any host there.
SITE_HOST = str(SITE[-2])
# The one service that runs on hosts is the Kubernetes API. The migrate hook asks it while it is armed
# (tests/test_migrate_hook_arming.py), so this one policy may admit the range, with the API's port and no other.
KUBE_API = ("allow-migrate-apiserver-egress", [{"protocol": "TCP", "port": 6443}])


def selected(selector, labels):
    for expression in selector.get("matchExpressions", []):
        key, operator, values = expression["key"], expression["operator"], expression.get("values", [])
        matched = {
            "In": lambda: labels.get(key) in values,
            "NotIn": lambda: labels.get(key) not in values,
            "Exists": lambda: key in labels,
            "DoesNotExist": lambda: key not in labels,
        }[operator]()
        if not matched:
            return False
    return all(labels.get(key) == value for key, value in selector.get("matchLabels", {}).items())


def allowed(policy, address, port):
    address = ipaddress.ip_address(address)
    for rule in policy["spec"]["egress"]:
        if not any(p["port"] == port and p.get("protocol", "TCP") == "TCP" for p in rule["ports"]):
            continue
        for target in rule["to"]:
            block = target.get("ipBlock")
            if (
                block
                and address in ipaddress.ip_network(block["cidr"])
                and not any(address in ipaddress.ip_network(x) for x in block.get("except", []))
            ):
                return True
    return False


@pytest.fixture(scope="module")
def rendered():
    return rendered_objects()


def policies(rendered):
    return {x["metadata"]["name"]: x for x in rendered if x["kind"] == "NetworkPolicy"}


def pod_labels(rendered):
    for x in rendered:
        if x["kind"] in {"Deployment", "StatefulSet", "Job", "DaemonSet"}:
            yield x["metadata"]["name"], x["spec"]["template"]["metadata"].get("labels", {})
        elif x["kind"] == "CronJob":
            yield x["metadata"]["name"], x["spec"]["jobTemplate"]["spec"]["template"]["metadata"].get("labels", {})


def test_every_pod_has_an_egress_policy(rendered):
    """A pod that no Egress policy selects has unrestricted egress."""
    own = [p for p in policies(rendered).values() if "Egress" in p["spec"].get("policyTypes", [])]
    assert own, "expected the existing egress allowlists in the render"
    for workload, labels in pod_labels(rendered):
        assert any(selected(p["spec"]["podSelector"], labels) for p in own), workload


def test_no_policy_admits_a_host_on_the_sites_network(rendered):
    for name, policy in policies(rendered).items():
        for direction, peers in (("ingress", "from"), ("egress", "to")):
            for rule in policy["spec"].get(direction) or []:
                if (name, rule.get("ports")) == KUBE_API:
                    continue
                for peer in rule.get(peers, []):
                    block = peer.get("ipBlock")
                    if block is None:
                        continue
                    admitted = ipaddress.ip_network(block["cidr"])
                    refused = [ipaddress.ip_network(x) for x in block.get("except", [])]
                    assert not admitted.overlaps(SITE) or any(SITE.subnet_of(x) for x in refused), (name, block)


def test_device_clients_take_their_endpoints_from_outside(rendered):
    """The ConfigMap is required: without it the pod does not start, instead of running without its devices."""
    by_name = {x["metadata"]["name"]: x for x in rendered if x["kind"] == "Deployment"}
    device_keys = {
        "ESP32_HOST",
        "HA_URL",
        "MQTT_HOST",
        "VERDIFY_HYDRO_PROBE_HOST",
        "VERDIFY_SHELLY_MODBUS_HOST",
    }
    for name in ("verdify-ingestor", "verdify-setpoint-server"):
        (container,) = by_name[name]["spec"]["template"]["spec"]["containers"]
        assert [x["configMapRef"] for x in container["envFrom"]] == [
            {"name": "verdify-config"},
            {"name": "verdify-device-endpoints"},
        ], name
        assert not device_keys & {e["name"] for e in container["env"]}, name
    config = next(x for x in rendered if x["kind"] == "ConfigMap" and x["metadata"]["name"] == "verdify-config")
    assert not device_keys & set(config["data"])
    # Delivered from outside: rendering it here too would give one object two owners.
    assert not any(
        x["metadata"]["name"] in {"verdify-device-endpoints", "verdify-controller-network"} for x in rendered
    )
