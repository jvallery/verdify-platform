"""Only the programs that use the database may open its port (#2389).

Read from the production render. A rule that admits the port names programs by their label: an address range, a
namespace or a label that every pod carries would let others in. Each program that names the database stands in such
a rule, because the cluster refuses every other pod, and it bears the refusal of its first seconds.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from conftest import rendered_objects
from test_egress_boundary import selected

ROOT = Path(__file__).resolve().parents[1]
PORT = 5432
COMPONENT = "app.kubernetes.io/component"
SERVER = {COMPONENT: "db", "app.kubernetes.io/part-of": "verdify"}
# The labels that tell one program from another. `part-of` is on every pod of the namespace.
IDENTITY = (COMPONENT, "app.kubernetes.io/name")
# The database's Service, also inside a longer address, but no other object whose name begins with it.
HOST = re.compile(r"(?<![\w-])verdify-db(?![\w-])")
# No render holds this Job: scripts/archive-drop-group.sh fills the template.
ARCHIVE_JOB = "deploy/k8s/components/db-backup/drop-archive-job.yaml"
# Its archive has the database's name. It starts a server of its own and may open the object store only.
NOT_A_CLIENT = {"verdify-db-pitr-drill"}
# For a restore by hand (#993). No manifest carries the label.
BY_HAND = {"db-restore"}
# Every other client has the init container wait-for-db.
NEEDS_NO_WAIT = {
    "verdify-band-curve-refresh": "its script asks pg_isready first, for five minutes",
    "verdify-db-backup": "its script repeats a refused pg_dump",
    "verdify-db-base-backup": "its script repeats a first query",
    "verdify-drop-archive-__LABEL__": "its script repeats a first query",
    "verdify-greenhouse-brief": "greenhouse_brief_job.retry_connect repeats the connection",
    "verdify-db-exporter": "connects at every scrape",
    "verdify-grafana": "connects for every query",
    "verdify-operator-api": "starts without a connection and is not ready until it has one",
}


@pytest.fixture(scope="module")
def rendered():
    return [*rendered_objects(), yaml.safe_load((ROOT / ARCHIVE_JOB).read_text())]


# ── The rules ───────────────────────────────────────────────────────────────


def opens_the_port(rule):
    """A rule without ports opens all of them, and so does a port without a number."""

    def covers(port):
        first = port.get("port", PORT)
        # The database's container calls its port `postgres`.
        named = first == "postgres" if isinstance(first, str) else first <= PORT <= port.get("endPort", first)
        return port.get("protocol", "TCP") == "TCP" and named

    return not rule.get("ports") or any(covers(port) for port in rule["ports"])


def peers(objects):
    """Everybody whom a rule lets in on the port, with the rule's name. A rule without peers admits all: None."""
    for policy in objects:
        if policy["kind"] == "NetworkPolicy" and selected(policy["spec"]["podSelector"], SERVER):
            for rule in policy["spec"].get("ingress") or []:
                if opens_the_port(rule):
                    for peer in rule.get("from") or [None]:
                        yield policy["metadata"]["name"], peer


def labels_named(peer):
    """The label values by which a peer names programs of this namespace; nothing if it is any wider than that."""
    if peer is None or set(peer) != {"podSelector"}:
        return set()
    selector = peer["podSelector"]
    named = {selector.get("matchLabels", {}).get(key) for key in IDENTITY}
    for expression in selector.get("matchExpressions", []):
        if expression["operator"] == "In" and expression["key"] in IDENTITY:
            named |= set(expression["values"])
    return named - {None}


def open_doors(objects):
    return [(policy, peer) for policy, peer in peers(objects) if not labels_named(peer)]


# ── The programs ────────────────────────────────────────────────────────────


def programs(objects):
    for item in objects:
        if item["kind"] in {"Deployment", "StatefulSet", "DaemonSet", "Job"}:
            yield item["metadata"]["name"], item["spec"]["template"]
        elif item["kind"] == "CronJob":
            yield item["metadata"]["name"], item["spec"]["jobTemplate"]["spec"]["template"]


def is_a_login(secret, key=None):
    """deploy/k8s/SECRETS.md: one Secret for each login, and the older logins as keys of verdify-app-secrets."""
    if secret == "verdify-app-secrets":
        return key is None or bool(re.search(r"^POSTGRES_PASSWORD$|_DB_(USER|PASSWORD)$", key))
    return secret.endswith("-runtime-db")


def names_the_database(pod, settings):
    """The pod has the database's host or one of its logins: in its own text, in a ConfigMap or in a Secret."""
    texts, logins = [], []
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        texts += [*container.get("command", []), *container.get("args", [])]
        for entry in container.get("env", []):
            texts.append(str(entry.get("value", "")))
            source = entry.get("valueFrom", {})
            if "configMapKeyRef" in source:
                key = source["configMapKeyRef"]
                texts.append(settings.get(key["name"], {}).get(key["key"], ""))
            if "secretKeyRef" in source:
                logins.append(is_a_login(source["secretKeyRef"]["name"], source["secretKeyRef"]["key"]))
        for source in container.get("envFrom", []):
            texts += settings.get(source.get("configMapRef", {}).get("name"), {}).values()
            logins.append(is_a_login(source.get("secretRef", {}).get("name", "")))
    for volume in pod.get("volumes", []):
        for source in [volume, *volume.get("projected", {}).get("sources", [])]:
            texts += settings.get(source.get("configMap", {}).get("name"), {}).values()
            secret = source.get("secret", {})
            logins.append(is_a_login(secret.get("secretName") or secret.get("name", "")))
    return any(logins) or any(HOST.search(text) for text in texts)


def clients(objects):
    """The labels of every program that names the database, without the database itself."""
    settings = {x["metadata"]["name"]: x.get("data") or {} for x in objects if x["kind"] == "ConfigMap"}
    return {
        name: template["metadata"]["labels"]
        for name, template in programs(objects)
        if name not in {"verdify-db", *NOT_A_CLIENT} and names_the_database(template["spec"], settings)
    }


def refused(objects):
    """The programs that name the database and that no rule names."""
    admitting = [peer["podSelector"] for _, peer in peers(objects) if labels_named(peer)]
    return [name for name, labels in clients(objects).items() if not any(selected(x, labels) for x in admitting)]


# ── What holds in production ────────────────────────────────────────────────


def test_a_rule_that_admits_the_port_names_programs_only(rendered):
    assert dict(programs(rendered))["verdify-db"]["metadata"]["labels"] == SERVER
    assert "allow-db-from-app" in dict(peers(rendered))
    assert open_doors(rendered) == []


def test_every_program_that_names_the_database_is_admitted(rendered):
    assert {"verdify-api", "verdify-greenhouse-brief", "verdify-migrate", "verdify-vision"} <= set(clients(rendered))
    assert refused(rendered) == [], "add the label to allow-db-from-app and let the first connection wait"


def test_every_label_in_the_rules_belongs_to_a_program(rendered):
    """A label that no program carries is a door for whoever takes it."""
    carried = {labels.get(key) for labels in clients(rendered).values() for key in IDENTITY}
    admitted = set().union(*(labels_named(peer) for _, peer in peers(rendered)))
    assert admitted - carried == BY_HAND


def test_every_program_bears_the_refusal_of_its_first_seconds(rendered):
    """A new pod is refused until the cluster's rules know its address: a few seconds, seldom up to a minute."""
    waiting = set()
    for name, template in programs(rendered):
        for container in template["spec"].get("initContainers", []):
            if container["name"] == "wait-for-db":
                waiting.add(name)
                script = " ".join([*container.get("command", []), *container.get("args", [])])
                assert re.search(r"until pg_isready .*-U ", script), name
                # Without a limit the loop goes on until the database answers.
                limit, pause = re.search(r"-lt (\d+) ]", script), re.search(r"sleep (\d+)", script)
                assert limit is None or int(limit[1]) * int(pause[1]) >= 90, name
    assert waiting.isdisjoint(NEEDS_NO_WAIT)
    assert waiting | set(NEEDS_NO_WAIT) == set(clients(rendered))


# ── What the checks find, on a small namespace ──────────────────────────────

TO_THE_PORT = [{"protocol": "TCP", "port": PORT}]
VISION = {"podSelector": {"matchLabels": {COMPONENT: "vision"}}}


def namespace(rule, *jobs):
    spec = {"podSelector": {"matchLabels": {COMPONENT: "db"}}, "policyTypes": ["Ingress"], "ingress": [rule]}
    policy = {"kind": "NetworkPolicy", "metadata": {"name": "allow-db"}, "spec": spec}
    settings = {"kind": "ConfigMap", "metadata": {"name": "verdify-config"}, "data": {"DB_HOST": "verdify-db"}}
    return [policy, settings, *jobs]


@pytest.mark.parametrize(
    "peer",
    [
        {"ipBlock": {"cidr": "10.42.0.0/16"}},
        {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "verdify-prod"}}},
        {"namespaceSelector": {}, **VISION},
        {"podSelector": {}},
        {"podSelector": {"matchLabels": {"app.kubernetes.io/part-of": "verdify"}}},
        {"podSelector": {"matchExpressions": [{"key": COMPONENT, "operator": "Exists"}]}},
    ],
    ids=["address range", "namespace", "label in any namespace", "every pod", "shared label", "any component"],
)
def test_a_peer_wider_than_a_program_is_found(peer):
    assert open_doors(namespace({"from": [VISION, peer], "ports": TO_THE_PORT})) == [("allow-db", peer)]


@pytest.mark.parametrize(
    "ports",
    [None, TO_THE_PORT, [{"protocol": "TCP"}], [{"port": "postgres"}], [{"port": 5000, "endPort": 6000}]],
    ids=["all ports", "the port", "no number", "its name", "a range"],
)
def test_a_rule_without_peers_is_found(ports):
    assert open_doors(namespace({"ports": ports} if ports else {})) == [("allow-db", None)]


def test_a_rule_for_another_port_does_not_count():
    assert open_doors(namespace({"ports": [{"protocol": "TCP", "port": 9187}, {"protocol": "UDP"}]})) == []


def new_job(container, component="new-job"):
    labels = {"app.kubernetes.io/part-of": "verdify", COMPONENT: component}
    pod = {"metadata": {"labels": labels}, "spec": {"containers": [{"name": "job", **container}]}}
    return {
        "kind": "CronJob",
        "metadata": {"name": "verdify-new-job"},
        "spec": {"jobTemplate": {"spec": {"template": pod}}},
    }


def setting(source, name, key):
    return {"env": [{"name": "X", "valueFrom": {source: {"name": name, "key": key}}}]}


@pytest.mark.parametrize(
    "container",
    [
        {"env": [{"name": "DB_HOST", "value": "verdify-db"}]},
        {"env": [{"name": "DB_HOST", "value": "verdify-db.verdify-prod.svc.cluster.local"}]},
        {"env": [{"name": "DSN", "value": "postgresql://somebody:$(PASSWORD)@verdify-db:5432/verdify"}]},
        {"command": ["sh", "-c", "psql -h verdify-db -c 'select 1'"]},
        {"envFrom": [{"configMapRef": {"name": "verdify-config"}}]},
        setting("configMapKeyRef", "verdify-config", "DB_HOST"),
        setting("secretKeyRef", "verdify-mcp-runtime-db", "password"),
        setting("secretKeyRef", "verdify-app-secrets", "POSTGRES_PASSWORD"),
    ],
    ids=["host", "cluster address", "DSN", "command", "all settings", "one setting", "login", "older login"],
)
def test_a_new_job_without_a_rule_is_found(container):
    rule = {"from": [VISION], "ports": TO_THE_PORT}
    assert refused(namespace(rule, new_job(container))) == ["verdify-new-job"]
    assert refused(namespace(rule, new_job(container, component="vision"))) == []


def test_a_job_that_only_reads_the_archive_is_no_client():
    job = new_job({"command": ["aws", "s3", "ls", "s3://verdify-db-archive/barman"]})
    assert clients(namespace({"from": [VISION], "ports": TO_THE_PORT}, job)) == {}
