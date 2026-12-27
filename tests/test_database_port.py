"""Only the programs that use the database may open its port (#2389).

Read from the production render. A rule that admits the port names programs by their label: an address range, a
namespace or a label that every pod carries would let others in. Each program that names the database stands in such
a rule, because the cluster refuses every other pod, and it bears the refusal of its first seconds.
"""

from __future__ import annotations

import os
import re
import subprocess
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
# No render holds the archive Job before a drop: this script prints it.
ARCHIVE_JOB = ["bash", "scripts/archive-drop-group.sh", "render", "--label", "vp2389", "--tables", "public.example"]
# Their archive prefix has the database's name, not a database connection.
# The drill starts an isolated server; the observer reads object metadata only.
NOT_A_CLIENT = {"verdify-db-pitr-drill", "verdify-backup-observe-base"}
# For a restore by hand (#993). No manifest carries the label.
BY_HAND = {"db-restore"}
# A client waits for its first connection in the init container wait-for-db, or in a loop of its own script:
OWN_LOOP = {
    "verdify-band-curve-refresh",
    "verdify-db-backup",
    "verdify-db-base-backup",
    "verdify-drop-archive-vp2389",
}
# These bear a refusal without such a script. The exporter and Grafana are not ours, so no test here covers them.
NO_SCRIPT = {
    "verdify-greenhouse-brief": "repeats the connection in Python: tests/test_greenhouse_brief.py",
    "verdify-operator-api": "opens no connection at its start: tests/test_operator_api_auth.py",
    "verdify-db-exporter": "runs on and connects at every scrape",
    "verdify-grafana": "runs on and connects for every query",
}


@pytest.fixture(scope="module")
def rendered():
    archive_job = subprocess.run(ARCHIVE_JOB, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True).stdout
    return [*rendered_objects(), yaml.safe_load(archive_job)]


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


def config_maps(objects):
    return {item["metadata"]["name"]: item.get("data") or {} for item in objects if item["kind"] == "ConfigMap"}


def environment(container, settings):
    """What the manifests set for a container. The value from a Secret stays empty."""
    values = {}
    for source in container.get("envFrom", []):
        values |= settings.get(source.get("configMapRef", {}).get("name"), {})
    for entry in container.get("env", []):
        values[entry["name"]] = str(entry.get("value", ""))
        if key := entry.get("valueFrom", {}).get("configMapKeyRef"):
            values[entry["name"]] = settings.get(key["name"], {}).get(key["key"], "")
    return values


def is_a_login(secret, key=None):
    """deploy/k8s/SECRETS.md: one Secret for each login, and the older logins as keys of verdify-app-secrets."""
    if secret == "verdify-app-secrets":
        return key is None or bool(re.search(r"^POSTGRES_PASSWORD$|_DB_(USER|PASSWORD)$", key))
    return secret.endswith("-runtime-db")


def names_the_database(pod, settings):
    """The pod has the database's host or one of its logins: in its own text, in a ConfigMap or in a Secret."""
    texts, logins = [], []
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        texts += [*container.get("command", []), *container.get("args", []), *environment(container, settings).values()]
        for entry in container.get("env", []):
            if key := entry.get("valueFrom", {}).get("secretKeyRef"):
                logins.append(is_a_login(key["name"], key["key"]))
        for source in container.get("envFrom", []):
            logins.append(is_a_login(source.get("secretRef", {}).get("name", "")))
    for volume in pod.get("volumes", []):
        for source in [volume, *volume.get("projected", {}).get("sources", [])]:
            texts += settings.get(source.get("configMap", {}).get("name"), {}).values()
            secret = source.get("secret", {})
            logins.append(is_a_login(secret.get("secretName") or secret.get("name", "")))
    return any(logins) or any(HOST.search(text) for text in texts)


def clients(objects):
    """The labels of every program that names the database, without the database itself."""
    settings = config_maps(objects)
    return {
        name: template["metadata"]["labels"]
        for name, template in programs(objects)
        if name not in {"verdify-db", *NOT_A_CLIENT} and names_the_database(template["spec"], settings)
    }


def refused(objects):
    """The programs that name the database and that no rule names."""
    admitting = [peer["podSelector"] for _, peer in peers(objects) if labels_named(peer)]
    return [name for name, labels in clients(objects).items() if not any(selected(x, labels) for x in admitting)]


# ── The first seconds ───────────────────────────────────────────────────────

NEVER = 10**6
# What a script finds in a new pod: the port opens after $OPENS_AFTER seconds, by a clock that only `sleep` moves. The
# first query that gets through ends the script with 42. A loop without a limit ends with 3.
NEW_POD = """
waited=0
sleep() { waited=$((waited + $1)); [ "$waited" -lt 1000 ] || exit 3; }
answers() {
  host=${PGHOST:-} port=${PGPORT:-5432}
  while [ $# -gt 0 ]; do case "$1" in -h) host=$2 ;; -p) port=$2 ;; esac; shift; done
  [ "$host:$port" = verdify-db:5432 ] && [ "$waited" -ge "$OPENS_AFTER" ] && return
  echo "connection to server failed: Connection refused" >&2
  return 2
}
# Without -U it looks for the name of its account. An image without that name makes it end with 3 and ask nobody.
pg_isready() { case " $* " in *" -U "*) answers "$@" ;; *) return 3 ;; esac; }
psql() { answers "$@" && exit 42; }
pg_dump() { psql "$@"; }
"""


def goes_on(container, settings, opens_after, folder):
    """Whether the container's script gets past its first connection. With 0 an init container lets the pod go on."""
    shell, flags, script, *arguments = [*container["command"], *container.get("args", [])]
    command = [shell, flags, NEW_POD + script.replace("/tmp/", f"{folder}/"), *arguments]  # noqa: S108 - the pod's own
    given = {**environment(container, settings), "BACKUP_DIR": str(folder), "OPENS_AFTER": str(opens_after)}
    given["PATH"] = os.environ["PATH"]
    return subprocess.run(command, cwd=folder, env=given, capture_output=True, timeout=60).returncode in (0, 42)


def first_connections(objects):
    """The container that waits for the first connection, of every program that does it in a script."""
    for name, template in programs(objects):
        if name in OWN_LOOP:
            yield name, template["spec"]["containers"][0]
        for container in template["spec"].get("initContainers", []):
            if container["name"] == "wait-for-db":
                yield name, container


# ── What holds in production ────────────────────────────────────────────────


def test_a_rule_that_admits_the_port_names_programs_only(rendered):
    assert dict(programs(rendered))["verdify-db"]["metadata"]["labels"] == SERVER
    assert "allow-db-from-app" in dict(peers(rendered))
    assert open_doors(rendered) == []


def test_every_program_that_names_the_database_is_admitted(rendered):
    assert {"verdify-api", "verdify-greenhouse-brief", "verdify-migrate", "verdify-vision"} <= set(clients(rendered))
    assert refused(rendered) == [], "add the label to allow-db-from-app and let the first connection wait"


def test_artifact_observers_are_not_admitted_to_the_database(rendered):
    admitting = [peer["podSelector"] for _, peer in peers(rendered) if labels_named(peer)]
    for name, template in programs(rendered):
        if name in {"verdify-backup-observe-base", "verdify-backup-observe-dump"}:
            assert not any(selected(selector, template["metadata"]["labels"]) for selector in admitting)


def test_every_label_in_the_rules_belongs_to_a_program(rendered):
    """A label that no program carries is a door for whoever takes it."""
    carried = {labels.get(key) for labels in clients(rendered).values() for key in IDENTITY}
    admitted = set().union(*(labels_named(peer) for _, peer in peers(rendered)))
    assert admitted - carried == BY_HAND


def test_every_program_bears_the_refusal_of_its_first_seconds(rendered, tmp_path):
    """The cluster refuses a new pod until its rules know the address: a few seconds, seldom up to a minute."""
    scripts, settings = dict(first_connections(rendered)), config_maps(rendered)
    assert set(clients(rendered)) == set(scripts) | set(NO_SCRIPT)
    assert set(scripts).isdisjoint(NO_SCRIPT) and OWN_LOOP <= set(scripts)
    for name, container in scripts.items():
        last_try = 58 if name in OWN_LOOP else 88  # of 30 tries and of 45, one every 2 seconds
        assert goes_on(container, settings, last_try, tmp_path), f"{name} does not wait for {last_try} s"
        assert not goes_on(container, settings, NEVER, tmp_path), f"{name} goes on without the database"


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


WAIT = 'n=0; until pg_isready -h verdify-db -U me; do n=$((n + 1)); [ "$n" -lt 45 ] || exit 1; sleep 2; done'


@pytest.mark.parametrize(
    ("script", "after_88_s", "without_an_answer"),
    [
        (WAIT, True, False),
        ("pg_isready -h verdify-db -U me", False, False),
        (WAIT.replace("verdify-db", "localhost"), False, False),
        (WAIT.replace("verdify-db", "verdify-db -p 5433"), False, False),
        (WAIT.replace("-h verdify-db", ""), False, False),
        (WAIT.replace("-U me", ""), False, False),
        (WAIT.replace("45", "30"), False, False),
        (WAIT.replace("exit 1", "exit 0"), True, True),
    ],
    ids=["good", "no loop", "another host", "another port", "no host", "no user", "too short", "gives up with success"],
)
def test_a_wait_that_does_not_help_is_found(script, after_88_s, without_an_answer, tmp_path):
    container = {"command": ["sh", "-ec", script]}
    assert goes_on(container, {}, 88, tmp_path) is after_88_s
    assert goes_on(container, {}, NEVER, tmp_path) is without_an_answer
