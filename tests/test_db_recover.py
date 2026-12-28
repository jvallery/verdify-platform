"""scripts/db-recover.py (#2390): a recovered copy goes into service on a new claim, and nothing is ever deleted.

The script runs against a stand-in that keeps the objects in memory and moves them on as the controllers would.
"""

import copy
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import rendered_objects

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("db_recover", ROOT / "scripts/db-recover.py")
tool = importlib.util.module_from_spec(SPEC)
sys.modules["db_recover"] = tool
SPEC.loader.exec_module(tool)

IMAGE = "registry.example/db@sha256:" + "a" * 64
OLD_CLAIM = "db-data-verdify-db-0"
OLD_VOLUME = "pvc-of-number-0"
KINDS = {"applications.argoproj.io": "Application", "jobs": "Job", "pods": "Pod", "pv": "PersistentVolume"}
KINDS |= {
    "pvc": "PersistentVolumeClaim",
    "statefulset": "StatefulSet",
    "deployment": "Deployment",
    "cronjob": "CronJob",
}
KINDS |= {"storageclass": "StorageClass"}
KINDS |= {"job": "Job", "pod": "Pod", "volumes.longhorn.io": "Volume"}


def before_any_recovery(root):
    """This repository's manifests with the database at number 0, on the claim and the archive name of the beginning.

    The pull request of a recovery (step 6 of the runbook) changes all of these, and it has to pass these tests.
    """
    shutil.copytree(ROOT / "deploy", root / "deploy")
    k8s = root / "deploy/k8s"
    archive = (r"(- name: ARCHIVE_SERVER_NAME\n\s+value: )verdify-db(?:-\d+)?$", r"\g<1>verdify-db")
    changes = {
        "base/db-statefulset.yaml": [
            (r"^  ordinals:\n    start: \d+\n", ""),
            (r"(archive_command=.* )verdify-db(?:-\d+)?( %p)$", r"\g<1>verdify-db\g<2>"),
        ],
        "components/db-backup/base-backup-cronjob.yaml": [(r"db-data-verdify-db-\d+$", OLD_CLAIM), archive],
        "components/db-pitr-drill/pitr-drill-cronjob.yaml": [archive],
        "components/db-backup/artifact-observer.yaml": [archive],
        "overlays/prod/kustomization.yaml": [
            (r"^(?:  - db-data(?:-\d+)?-protected-pvc\.yaml\n)+", "  - db-data-protected-pvc.yaml\n")
        ],
    }
    for name, pairs in changes.items():
        text = (k8s / name).read_text()
        for pattern, new in pairs:
            text = re.sub(pattern, new, text, flags=re.M)
        (k8s / name).write_text(text)
    claims = sorted((k8s / "overlays/prod").glob("db-data*-protected-pvc.yaml"))
    body = yaml.safe_load(claims[0].read_text())
    for file in claims:
        file.unlink()
    body["metadata"]["name"], body["spec"]["volumeName"] = OLD_CLAIM, OLD_VOLUME
    (k8s / "overlays/prod/db-data-protected-pvc.yaml").write_text(yaml.safe_dump(body, sort_keys=False))
    return root


@pytest.fixture(scope="module")
def beginning(tmp_path_factory):
    return before_any_recovery(tmp_path_factory.mktemp("beginning"))


@pytest.fixture(scope="module")
def production(beginning):
    wanted = {"StatefulSet", "Deployment", "CronJob"}
    return {(o["kind"], o["metadata"]["name"]): o for o in objects(beginning) if o["kind"] in wanted}


class Fake(tool.Cluster):
    def __init__(self, production):
        super().__init__(["kubectl"], poll=0)
        self.o = copy.deepcopy(production)
        self.sent, self.silent, self.receipt, self.names = [], (), {}, ["verdify-db"]
        self.answers, self.logins, self.server_ends = {}, "t", False
        for name, policy in (("longhorn-v1-workspace-rwo", "Retain"), (tool.REHEARSAL_CLASS, "Delete")):
            self.o["StorageClass", name] = {"metadata": {"name": name}, "reclaimPolicy": policy}
        for (kind, name), body in self.o.items():
            body["metadata"]["uid"] = f"uid-{kind}-{name}"
            if kind == "Deployment":
                self.settle(body)
        database = self.o["StatefulSet", "verdify-db"]
        database["spec"]["persistentVolumeClaimRetentionPolicy"] = dict(tool.KEEP)
        self.server(database)["image"] = IMAGE
        self.volume(OLD_CLAIM, "longhorn-v1-workspace-rwo", "standard-d")
        self.settle(database)
        self.o["Application", "verdify-prod-dark"] = {
            "metadata": {"name": "verdify-prod-dark"},
            "spec": {"syncPolicy": {"syncOptions": []}},
            "status": {"operationState": {"phase": "Succeeded"}},
        }

    server = staticmethod(tool.Recovery.server)

    def volume(self, claim, storage_class, group):
        self.o.setdefault(
            ("PersistentVolumeClaim", claim),
            {"kind": "PersistentVolumeClaim", "metadata": {"name": claim, "uid": f"uid-{claim}"}, "spec": {
                "accessModes": ["ReadWriteOnce"], "volumeMode": "Filesystem", "storageClassName": storage_class,
                "resources": {"requests": {"storage": "50Gi"}}}},
        )  # fmt: skip
        body, name = self.o["PersistentVolumeClaim", claim], OLD_VOLUME if claim == OLD_CLAIM else f"pvc-of-{claim}"
        body["spec"]["volumeName"], body["status"] = name, {"phase": "Bound"}
        holder = {"uid": body["metadata"]["uid"], "name": claim, "namespace": tool.NAMESPACE}
        keeps = self.o["StorageClass", body["spec"]["storageClassName"]]["reclaimPolicy"]
        spec = {"persistentVolumeReclaimPolicy": keeps, "claimRef": holder, "csi": {"volumeHandle": name}}
        self.o["PersistentVolume", name] = {"metadata": {"name": name, "uid": f"uid-{name}"}, "spec": spec}
        labels = {f"recurring-job-group.longhorn.io/{group}": "enabled"}
        self.o["Volume", name] = {"metadata": {"name": name, "labels": labels}}

    def settle(self, body):
        """What the controllers do after a change."""
        name, count = body["metadata"]["name"], body["spec"].get("replicas", 1)
        if body["kind"] == "Deployment":
            body["status"] = {"replicas": count, "readyReplicas": count}
        if body["kind"] == "StatefulSet":
            for key in [
                k for k, p in self.o.items() if k[0] == "Pod" and p["metadata"]["ownerReferences"][0]["name"] == name
            ]:
                del self.o[key]
            if count:
                pod = f"{name}-{tool.Recovery.first(body)}"
                spec = copy.deepcopy(body["spec"]["template"]["spec"])
                spec["volumes"] = [*spec.get("volumes", []), {"persistentVolumeClaim": {"claimName": f"db-data-{pod}"}}]
                status = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
                if self.server_ends and name in self.server_ends:
                    states = [{"restartCount": 1, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]
                    status = {"phase": "Running", "conditions": [], "containerStatuses": states}
                owner = [{"kind": "StatefulSet", "name": name}]
                self.o["Pod", pod] = {
                    "metadata": {"name": pod, "ownerReferences": owner},
                    "spec": spec,
                    "status": status,
                }

    def _run(self, args, stdin=None, timeout=45):
        line = " ".join(args)
        if any(word in line for word in self.silent):
            raise tool.Stop("no answer")
        verb, rest = args[2], args[3:]
        if verb == "get":
            kind = KINDS[rest[0]]
            if rest[1] != "-o":
                found = self.o.get((kind, rest[1]))
                return json.dumps(found) if found else ""
            return json.dumps({"items": [body for (k, _), body in self.o.items() if k == kind]})
        if verb == "logs" and rest[0].startswith("verdify-db"):
            return "the server's last words"
        if verb == "logs":
            return self.log(rest[0].removeprefix("job/"))
        if verb == "exec":
            return self.sql(rest[0], rest)
        if verb == "create":
            body = json.loads(stdin)
            if "--dry-run=server" not in rest:
                self.sent.append(("create", body["kind"], body["metadata"]["name"]))
                self.created(body)
            return ""
        assert verb == "patch", line  # nothing else may ever be sent
        kind, name = KINDS[rest[0]], rest[1]
        self.sent.append(("patch", kind, name))
        self.patched(self.o[kind, name], json.loads(rest[rest.index("-p") + 1]))
        return ""

    def created(self, body):
        key = body["kind"], body["metadata"]["name"]
        assert key not in self.o
        body["metadata"]["uid"] = "uid-" + key[1]
        self.o[key] = body
        if body["kind"] == "PersistentVolumeClaim":
            body["status"] = {"phase": "Pending"}
        if body["kind"] == "Job":
            for volume in body["spec"]["template"]["spec"]["volumes"]:
                claim = (volume.get("persistentVolumeClaim") or {}).get("claimName")
                body_of = self.o.get(("PersistentVolumeClaim", claim))
                if body_of and not body_of["spec"].get("volumeName"):
                    self.volume(claim, "", "standard")
            good = self.receipt.get("result", "pass") == "pass"
            kind = "Complete" if good else "Failed"
            body["status"] = {"succeeded": int(good), "conditions": [{"type": kind, "status": "True"}]}

    def log(self, job):
        if job.endswith("-names"):
            return json.dumps({"event": "verdify_archive_names", "names": self.names})
        receipt = {
            "event": "verdify_pitr_drill_receipt",
            "result": "pass",
            "logins": "api ingestor mcp",
            "target_epoch": 1766188800 + 365 * 86400,
            **self.receipt,
        }
        counts = {"event": "verdify_pitr_drill_counts", "timescaledb_version": "2.29.2"}
        return f"[pitr-drill] pass\n{json.dumps(counts)}\n{json.dumps(receipt)}"

    def sql(self, pod, rest):
        if ("Pod", pod) not in self.o:
            raise tool.Stop(f"no pod {pod}")
        if "attest" in rest[-1]:
            return self.logins
        if "json_build_object" not in rest[-1]:
            return ""
        args = self.server({"spec": {"template": {"spec": self.o["Pod", pod]["spec"]}}})["args"]
        setting = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in args if "=" in a}
        says = {"in_recovery": False, "newest_climate_row": "2026-12-26", "archive_mode": setting["archive_mode"]}
        # The real server answers "(disabled)" while archive_mode is off.
        command = "(disabled)" if setting["archive_mode"] == "off" else setting["archive_command"]
        return json.dumps({**says, "archive_command": command, "timeline": "00000002", **self.answers})

    def patched(self, body, operations):
        for op in operations:
            *way, last = op["path"].strip("/").split("/")
            at = body
            for part in way:
                at = at[int(part)] if isinstance(at, list) else at[part]
            last = int(last) if isinstance(at, list) else last
            if op["op"] == "test":
                if (at[last] if isinstance(at, list) else at.get(last)) != op["value"]:
                    raise tool.Stop("the server refused: test failed")
            else:
                at[last] = op["value"]
        if body.get("kind") in ("StatefulSet", "Deployment"):
            self.settle(body)


@pytest.fixture
def cluster(production, beginning, monkeypatch):
    monkeypatch.setattr(tool, "ROOT", beginning)
    monkeypatch.setattr(tool.longhorn_room, "require_room", lambda *args: "room")
    monkeypatch.setattr(tool.time, "sleep", lambda _: None)
    return Fake(production)


def step(cluster, name, *args, rehearsal=False, ordinal=None, lost=None):
    recovery = tool.Recovery(cluster, rehearsal, ordinal, lost)
    recovery.target = TARGET
    return getattr(recovery, name)(*args)


TARGET = "2026-12-20T00:00:00+00:00"


def old_is_untouched(cluster, before):
    keys = [
        ("PersistentVolumeClaim", OLD_CLAIM),
        ("PersistentVolume", OLD_VOLUME),
        ("Volume", OLD_VOLUME),
    ]
    assert [cluster.o[key] for key in keys] == [before[key] for key in keys]
    assert {verb for verb, *_ in cluster.sent} <= {"create", "patch"}
    assert not [s for s in cluster.sent if s[0] == "patch" and s[1].startswith("PersistentVolume")]


def recovered(cluster):
    for name, args in (("check", ()), ("copy", (TARGET, None, None)), ("stop", ()), ("start", (IMAGE, False, None))):
        step(cluster, name, *args)


def test_the_whole_way_keeps_the_old_claim_and_ends_on_the_new_one(cluster):
    before = copy.deepcopy(cluster.o)
    recovered(cluster)
    database = cluster.o["StatefulSet", "verdify-db"]
    assert database["spec"]["ordinals"] == {"start": 1} and database["spec"]["replicas"] == 1
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-1"]
    # The new server writes its log under a name that nobody has used.
    (command,) = [a for a in cluster.server(database)["args"] if a.startswith("archive_command=")]
    assert command.endswith(" s3://verdify-db-archive/barman verdify-db-2 %p")
    claim = cluster.o["PersistentVolumeClaim", "db-data-verdify-db-1"]
    assert claim["metadata"]["annotations"] == tool.PROTECTED and "ownerReferences" not in claim["metadata"]
    assert claim["spec"]["storageClassName"] == "longhorn-v1-workspace-rwo"
    step(cluster, "writers")
    counts = {name: cluster.o["Deployment", name]["spec"]["replicas"] for name in tool.WRITERS}
    assert counts == tool.WRITERS
    active = {n for n in tool.CRONJOBS if not cluster.o["CronJob", n]["spec"]["suspend"]}
    assert active == set(tool.CRONJOBS) - {tool.BASE_BACKUP}
    old_is_untouched(cluster, before)
    # Until Git names the new claim, the base backup would copy the old files.
    with pytest.raises(tool.Stop, match="nothing was changed: verdify-db-base-backup would copy db-data-verdify-db-0"):
        step(cluster, "after")
    assert cluster.o["CronJob", tool.BASE_BACKUP]["spec"]["suspend"] is True


def test_the_writers_counts_are_those_in_git(production):
    assert {n: production["Deployment", n]["spec"]["replicas"] for n in tool.WRITERS} == tool.WRITERS


def test_the_copy_is_made_beside_the_running_database_and_only_then_it_stops(cluster):
    with pytest.raises(tool.Stop, match="nothing was changed: db-data-verdify-db-1 is not there"):
        step(cluster, "stop")
    assert cluster.sent == []
    step(cluster, "copy", TARGET, None, None)
    assert ("Pod", "verdify-db-0") in cluster.o and all(kind != "patch" for kind, *_ in cluster.sent)
    step(cluster, "stop")
    assert not [name for kind, name in cluster.o if kind == "Pod"]


NEW_CLAIM = ("PersistentVolumeClaim", "db-data-verdify-db-1")
NEW_VOLUME = ("PersistentVolume", "pvc-of-db-data-verdify-db-1")
UNFIT = {
    "pending": lambda o: o[NEW_CLAIM].update(status={"phase": "Pending"}),
    "its volume goes with it": lambda o: o[NEW_VOLUME]["spec"].update(persistentVolumeReclaimPolicy="Delete"),
    "another holds its volume": lambda o: o[NEW_VOLUME]["spec"].update(claimRef={"uid": "other"}),
    "owned": lambda o: o[NEW_CLAIM]["metadata"].update(ownerReferences=[{"kind": "Job"}]),
    "going": lambda o: o[NEW_CLAIM]["metadata"].update(deletionTimestamp="now"),
    "no copy on it": lambda o: o["Job", "verdify-db-recovery-1"].update(status={}),
}


@pytest.mark.parametrize("reason", UNFIT)
def test_production_goes_on_when_the_new_claim_is_not_fit(cluster, reason):
    step(cluster, "copy", TARGET, None, None)
    cluster.sent.clear()
    UNFIT[reason](cluster.o)
    with pytest.raises(tool.Stop, match="nothing was changed|has not made a copy"):
        step(cluster, "stop")
    assert cluster.sent == [] and ("Pod", "verdify-db-0") in cluster.o


LATE = {
    "a backup between two tries": lambda o: o.update({("Job", "backup-1"): {
        "metadata": {"name": "backup-1", "ownerReferences": [{"name": "verdify-db-backup"}]}, "status": {"failed": 1}}}),
    "the new volume is not kept": lambda o: o[NEW_VOLUME]["spec"].update(persistentVolumeReclaimPolicy="Delete"),
    "the old volume is not kept": lambda o: o["PersistentVolume", OLD_VOLUME]["spec"].update(
        persistentVolumeReclaimPolicy="Delete"),
    "the new volume is gone": lambda o: o.pop(NEW_VOLUME),
    "the new claim is another": lambda o: o[NEW_CLAIM]["metadata"].update(uid="another"),
    "a sync began": lambda o: o["Application", "verdify-prod-dark"].update(operation={}, status={
        "operationState": {"phase": "Running"}}),
}  # fmt: skip


@pytest.mark.parametrize("change", LATE)
def test_a_change_during_the_wait_leaves_the_database_running(cluster, change):
    step(cluster, "copy", TARGET, None, None)
    recovery, wait = tool.Recovery(cluster, False), cluster.wait
    recovery.target = TARGET

    def meddle(what, seconds, missing):
        wait(what, seconds, missing)
        if "the writers" in what:
            LATE[change](cluster.o)

    cluster.wait = meddle
    with pytest.raises(tool.Stop, match="the database was not: .*`writers` starts them again"):
        recovery.stop()
    assert ("Pod", "verdify-db-0") in cluster.o and ("patch", "StatefulSet", "verdify-db") not in cluster.sent
    # The services come back at once, whatever is wrong with a volume. Only a sync has to end first.
    if change == "a sync began":
        with pytest.raises(tool.Stop, match="a sync of verdify-prod-dark runs"):
            step(cluster, "writers")
        cluster.o["Application", "verdify-prod-dark"].pop("operation")
        cluster.o["Application", "verdify-prod-dark"]["status"]["operationState"]["phase"] = "Succeeded"
    step(cluster, "writers")
    assert {n: cluster.o["Deployment", n]["spec"]["replicas"] for n in tool.WRITERS} == tool.WRITERS


def its_volume(claim, fault):
    volume = OLD_VOLUME if claim == OLD_CLAIM else f"pvc-of-{claim}"

    def change(cluster):
        if fault == "is gone":
            del cluster.o["PersistentVolume", volume]
        elif fault == "cannot be read":
            cluster.silent = (f"get pv {volume}",)
        else:
            cluster.o["PersistentVolume", volume]["spec"]["persistentVolumeReclaimPolicy"] = "Delete"

    return change


FAULTS = ["is gone", "cannot be read", "is not kept"]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", ["copy", "stop", "start"])
def test_forward_every_claim_counts(cluster, name, fault):
    step(cluster, "copy", TARGET, None, None)
    if name == "start":
        step(cluster, "stop")
    cluster.sent.clear()
    its_volume("db-data-verdify-db-1", fault)(cluster)
    args = {"copy": (TARGET, None, None), "start": (IMAGE, False, None)}.get(name, ())
    with pytest.raises(tool.Stop, match="nothing was changed: db-data-verdify-db-1"):
        step(cluster, name, *args, ordinal=2 if name == "copy" else 1)
    assert cluster.sent == []


def test_the_way_back_works_when_the_new_claim_is_gone(cluster):
    recovered(cluster)
    del cluster.o[NEW_CLAIM], cluster.o[NEW_VOLUME]
    step(cluster, "stop", True, ordinal=0)
    step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-0"]


@pytest.mark.parametrize("fault", FAULTS)
def test_a_fault_of_the_new_volume_is_no_reason_to_stay_on_it(cluster, fault, capsys):
    recovered(cluster)
    its_volume("db-data-verdify-db-1", fault)(cluster)
    step(cluster, "stop", True, ordinal=0)
    step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
    step(cluster, "writers")
    assert "REPAIR THIS AFTERWARDS: db-data-verdify-db-1" in capsys.readouterr().out
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-0"]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("old_is_wrong", [False, True])
def test_a_fault_of_the_unused_copy_does_not_hold_up_the_way_back(cluster, old_is_wrong, fault, capsys):
    """After a `start` that ended early the database is at 0 on the old claim, and only that claim matters."""
    step(cluster, "copy", TARGET, None, None)
    step(cluster, "stop")
    its_volume(OLD_CLAIM if old_is_wrong else "db-data-verdify-db-1", fault)(cluster)
    if old_is_wrong:  # a fault of the claim that is needed still counts
        with pytest.raises(tool.Stop, match=f"nothing was changed: {OLD_CLAIM}"):
            step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
        return
    step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
    step(cluster, "writers")
    assert "REPAIR THIS AFTERWARDS: db-data-verdify-db-1" in capsys.readouterr().out
    assert {n: cluster.o["Deployment", n]["spec"]["replicas"] for n in tool.WRITERS} == tool.WRITERS


def lose(cluster, how):
    """The claim in use without its volume: the claim is gone as well, or it stays and says Lost."""
    del cluster.o["PersistentVolume", OLD_VOLUME], cluster.o["Volume", OLD_VOLUME]
    if how == "gone":
        del cluster.o["PersistentVolumeClaim", OLD_CLAIM]
    else:
        cluster.o["PersistentVolumeClaim", OLD_CLAIM]["status"] = {"phase": "Lost"}


@pytest.mark.parametrize("how", ["gone", "Lost"])
def test_the_whole_way_without_the_lost_claim(cluster, how, capsys, checkout):
    image = cluster.server(rendered_database(checkout))["image"]
    database = cluster.o["StatefulSet", "verdify-db"]
    cluster.server(database)["image"] = image
    lose(cluster, how)
    # Without the option the first step stops and names the page that has the next one.
    with pytest.raises(tool.Stop, match=r"nothing was changed: .*step 1 of docs/runbooks/db-backup-pair-restore\.md"):
        step(cluster, "check")
    assert cluster.sent == []
    # Step 1 of the runbook: at 0, so that the StatefulSet does not make the claim anew.
    database["spec"]["replicas"] = 0
    cluster.settle(database)
    ways = {"check": (), "copy": (TARGET, None, None), "stop": (), "start": (image, False, None), "writers": ()}
    for name, args in ways.items():
        after_the_switch = {"ordinal": 1} if name == "writers" else {}
        step(cluster, name, *args, lost=OLD_CLAIM, **after_the_switch)
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-1"]
    spec = cluster.o[NEW_CLAIM]["spec"]
    assert spec["storageClassName"] == "longhorn-v1-workspace-rwo"
    assert spec["resources"]["requests"]["storage"] == "50Gi"
    assert f"going on without {OLD_CLAIM}" in capsys.readouterr().out
    # Git: with the lost claim in it, the sync would wait for a claim that no volume can ever bind.
    with pytest.raises(tool.Stop, match=f"the lost claim {OLD_CLAIM} is still in Git"):
        step(cluster, "render", checkout, lost=OLD_CLAIM)
    for _ in range(2):  # a second time changes nothing more
        step(cluster, "git", checkout, lost=OLD_CLAIM)
        step(cluster, "render", checkout, lost=OLD_CLAIM)
    names = {o["metadata"]["name"] for o in objects(checkout) if o["kind"] == "PersistentVolumeClaim"}
    assert "db-data-verdify-db-1" in names and OLD_CLAIM not in names
    # The operator removes what is left of the claim, and the sync brings the base backup that reads the new one.
    cluster.o.pop(("PersistentVolumeClaim", OLD_CLAIM), None)
    for body in objects(checkout):
        if (body["kind"], body["metadata"]["name"]) == ("CronJob", tool.BASE_BACKUP):
            cluster.o["CronJob", tool.BASE_BACKUP] = body
        if (body["kind"], body["metadata"]["name"]) == ("CronJob", "verdify-backup-observe-base"):
            container = body["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
            values = {env["name"]: env.get("value") for env in container["env"]}
            assert values["ARCHIVE_SERVER_NAME"] == "verdify-db-2"
    step(cluster, "after")
    assert cluster.o["CronJob", tool.BASE_BACKUP]["spec"]["suspend"] is False


def test_git_keeps_a_claim_that_is_not_lost_or_that_the_database_runs_on(cluster, checkout):
    before = {path: path.read_bytes() for path in checkout.rglob("*.yaml")}
    with pytest.raises(tool.Stop, match="the database runs on"):
        step(cluster, "git", checkout, lost=OLD_CLAIM)
    recovered(cluster)
    with pytest.raises(tool.Stop, match="is not lost"):
        step(cluster, "git", checkout, lost=OLD_CLAIM)
    assert {path: path.read_bytes() for path in checkout.rglob("*.yaml")} == before


def made_anew(cluster):
    """The StatefulSet made the claim again, on a new and empty volume."""
    lose(cluster, "gone")
    cluster.volume(OLD_CLAIM, "longhorn-v1-workspace-rwo", "standard-d")
    body = cluster.o["PersistentVolumeClaim", OLD_CLAIM]
    for kind in ("PersistentVolume", "Volume"):
        cluster.o[kind, "pvc-new"] = moved = cluster.o.pop((kind, OLD_VOLUME))
        moved["metadata"]["name"] = "pvc-new"
    cluster.o["PersistentVolume", "pvc-new"]["spec"]["csi"]["volumeHandle"] = body["spec"]["volumeName"] = "pvc-new"


def test_a_claim_made_anew_is_kept_and_git_gets_its_new_volume(cluster, checkout):
    image = cluster.server(rendered_database(checkout))["image"]
    cluster.server(cluster.o["StatefulSet", "verdify-db"])["image"] = image
    made_anew(cluster)
    with pytest.raises(tool.Stop, match="on the new volume pvc-new, .* Go on without the option"):
        step(cluster, "copy", TARGET, None, None, lost=OLD_CLAIM)
    assert cluster.sent == []
    for name, args in (("copy", (TARGET, None, None)), ("stop", ()), ("start", (image, False, None))):
        step(cluster, name, *args)
    step(cluster, "git", checkout)
    step(cluster, "render", checkout)
    assert tool.Recovery.in_git(checkout)[OLD_CLAIM][1] == "pvc-new"


@pytest.mark.parametrize("kinds", [("Volume",), ("Volume", "PersistentVolume")])
def test_a_claim_made_anew_does_not_hide_the_volume_that_is_still_there(cluster, checkout, kinds):
    kept = {kind: copy.deepcopy(cluster.o[kind, OLD_VOLUME]) for kind in kinds}
    made_anew(cluster)
    cluster.o |= {(kind, OLD_VOLUME): body for kind, body in kept.items()}
    before = {path: path.read_bytes() for path in checkout.rglob("*.yaml")}
    for name, args in (("check", ()), ("git", (checkout,))):
        with pytest.raises(tool.Stop, match=f"its volume in Git, {OLD_VOLUME}, is still there"):
            step(cluster, name, *args)
    assert cluster.sent == [] and {path: path.read_bytes() for path in checkout.rglob("*.yaml")} == before


def another_claims(cluster):
    cluster.o["PersistentVolume", OLD_VOLUME]["spec"]["claimRef"] = {"name": "x", "namespace": "y"}


def only_the_object_is_gone(cluster):
    held = cluster.o["Volume", OLD_VOLUME]
    lose(cluster, "gone")
    cluster.o["Volume", OLD_VOLUME] = held


def longhorn_is_silent(cluster):
    lose(cluster, "gone")
    cluster.silent = ("volumes.longhorn.io",)


NOT_LOST = {
    "Longhorn still has the volume": only_the_object_is_gone,
    "Longhorn does not answer": longhorn_is_silent,
    "all is well": lambda cluster: None,
    "only the claim is gone": lambda cluster: cluster.o.pop(("PersistentVolumeClaim", OLD_CLAIM)),
    "the volume is another's": another_claims,
    "the volumes are not known": lambda cluster: setattr(cluster, "silent", ("get pv",)),
}


@pytest.mark.parametrize("state", NOT_LOST)
def test_a_claim_whose_volume_is_there_is_not_lost(cluster, state):
    NOT_LOST[state](cluster)
    with pytest.raises(tool.Stop):
        step(cluster, "copy", TARGET, None, None, lost=OLD_CLAIM)
    assert cluster.sent == []


@pytest.mark.parametrize("name", ["verdify-grafana-data", "db-data-verdify-db-rehearsal-1"])
def test_only_a_claim_of_the_database_can_be_named_lost(cluster, name):
    with pytest.raises(tool.Stop, match="is not a claim of the database"):
        step(cluster, "copy", TARGET, None, None, lost=name)
    assert cluster.sent == []


def test_a_new_claim_that_no_volume_has_yet_is_not_lost(cluster):
    lose(cluster, "Lost")
    cluster.o["PersistentVolumeClaim", OLD_CLAIM].update(status={"phase": "Pending"})
    with pytest.raises(tool.Stop, match="is not lost, it is Pending"):
        step(cluster, "copy", TARGET, None, None, lost=OLD_CLAIM)


def test_the_runbook_names_the_step_for_a_lost_claim_and_its_files():
    text = (ROOT / "docs/runbooks/db-backup-pair-restore.md").read_text()
    step_1 = text.split("**1. Choose the moment**", 1)[1].split("**2. Make the copy", 1)[0]
    assert "--lost-claim" in step_1 and "missing or `Lost`" in step_1
    for path in re.findall(r"deploy/k8s/[\w./-]+\.yaml", step_1):
        if "db-data" not in path:  # a recovery without the lost claim takes its file away
            assert (ROOT / path).is_file(), path


def test_a_job_has_ended_only_with_its_condition():
    done = [{"type": "Complete", "status": "True"}]
    assert tool.Recovery.over({"status": {"conditions": done}})
    assert not tool.Recovery.over({"status": {"active": 0, "failed": 1}}) and not tool.Recovery.over({})


JOB = ("Job", "verdify-db-recovery-1")
WRONG_COPY = {
    "the claim was made again": lambda o: o[NEW_CLAIM]["metadata"].update(uid="newer") or o[NEW_VOLUME]["spec"].update(
        claimRef={"uid": "newer"}),
    "no mark of the claim": lambda o: o[JOB]["metadata"].pop("annotations"),
    "of another moment": lambda o: o[JOB]["metadata"]["annotations"].update({tool.COPY_TARGET: "2026-12-19T00:00:00+00:00"}),
    "not finished": lambda o: o[JOB].update(status={"succeeded": 1}),
    "on another claim": lambda o: o[JOB]["spec"]["template"]["spec"].update(volumes=[
        {"name": "restore-data", "persistentVolumeClaim": {"claimName": "db-data-verdify-db-2"}},
        {"name": "other", "persistentVolumeClaim": {"claimName": "db-data-verdify-db-1"}}]),
}  # fmt: skip


@pytest.mark.parametrize("wrong", [*WRONG_COPY, "the log names another moment"])
@pytest.mark.parametrize("name", ["stop", "start"])
def test_only_the_copy_of_this_number_claim_and_moment_counts(cluster, name, wrong):
    step(cluster, "copy", TARGET, None, None)
    if name == "start":
        step(cluster, "stop")
    cluster.sent.clear()
    if wrong in WRONG_COPY:
        WRONG_COPY[wrong](cluster.o)
    else:
        cluster.receipt = {"target_epoch": 1}
    with pytest.raises(tool.Stop):
        step(cluster, name, *((IMAGE, False, None) if name == "start" else ()))
    assert cluster.sent == []


@pytest.mark.parametrize("job", ["verdify-db-recovery-1", "verdify-backup-pair-restore-recovery-1"])
def test_the_job_of_another_number_is_refused(cluster, job):
    step(cluster, "copy", TARGET, None, None)
    step(cluster, "copy", TARGET, None, None, ordinal=2)
    cluster.sent.clear()
    recovery = tool.Recovery(cluster, False, 2)
    recovery.target, recovery.job = TARGET, job
    with pytest.raises(tool.Stop, match="is not a Job for the number 2"):
        recovery.stop()
    assert cluster.sent == []


def test_a_start_that_ended_before_its_first_change_goes_back_to_where_it_was(cluster):
    before = copy.deepcopy(cluster.o)
    step(cluster, "copy", TARGET, None, None)
    with pytest.raises(tool.Stop, match="is the claim in use"):
        step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)  # the database runs
    step(cluster, "stop")
    with pytest.raises(tool.Stop, match="has the image"):
        step(cluster, "start", IMAGE[:-1] + "b", False, None)
    with pytest.raises(tool.Stop, match="go on with start --return"):
        step(cluster, "stop", True, ordinal=0)
    step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-0"]
    old_is_untouched(cluster, before)


@pytest.mark.parametrize("args", [["stop"], ["start", "--image", IMAGE]])
def test_the_command_line_wants_the_moment_again(args):
    with pytest.raises(SystemExit):
        tool.main([*args, "--kubectl", "false"])


def test_current_archive_is_taken_even_before_its_first_upload(cluster, capsys):
    server = cluster.server(cluster.o["StatefulSet", "verdify-db"])
    server["args"] = [arg.replace(" verdify-db %p", " verdify-db-2 %p") for arg in server["args"]]
    cluster.names = ["verdify-db", "verdify-db-3"]
    step(cluster, "copy", TARGET, None, None)
    step(cluster, "stop")
    assert "under the name verdify-db-4" in capsys.readouterr().out
    step(cluster, "start", IMAGE, False, None)
    assert tool.Recovery(cluster, False).running() == (1, "verdify-db-4")


def test_production_goes_on_when_the_names_in_the_archive_are_not_known(cluster):
    step(cluster, "copy", TARGET, None, None)
    cluster.sent.clear()
    cluster.names = []
    with pytest.raises(tool.Stop, match="names is not known"):
        step(cluster, "stop")
    assert cluster.sent == []


def test_a_class_that_does_not_keep_volumes_is_refused(cluster):
    cluster.o["StorageClass", "longhorn-v1-workspace-rwo"]["reclaimPolicy"] = "Delete"
    with pytest.raises(tool.Stop, match="does not keep its volumes"):
        step(cluster, "copy", TARGET, None, None)
    assert cluster.sent == []


def test_the_way_back_to_the_old_volume(cluster):
    before = copy.deepcopy(cluster.o)
    recovered(cluster)
    with pytest.raises(tool.Stop, match="is the claim in use"):
        step(cluster, "stop", True, ordinal=1)
    step(cluster, "stop", True, ordinal=0)
    with pytest.raises(tool.Stop, match="--return needs"):
        step(cluster, "start", IMAGE, True, None, ordinal=0)
    step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-0"]
    (command,) = [a for a in cluster.server(cluster.o["StatefulSet", "verdify-db"])["args"] if "archive_command=" in a]
    assert command.endswith(" verdify-db %p")
    old_is_untouched(cluster, before)


def test_a_server_that_ends_twice_ends_the_wait_and_the_old_volume_is_still_there(cluster):
    before = copy.deepcopy(cluster.o)
    cluster.server_ends = ("verdify-db",)
    with pytest.raises(tool.Stop, match="ended twice. Its last lines:\nthe server's last words"):
        recovered(cluster)
    cluster.server_ends = False
    step(cluster, "stop", True, ordinal=0)
    step(cluster, "start", IMAGE, True, "verdify-db", ordinal=0)
    assert ("Pod", "verdify-db-0") in cluster.o
    old_is_untouched(cluster, before)


def test_a_wait_says_what_is_missing(cluster, capsys):
    answers = iter(["the Job x runs", "the Job x runs", ""])
    cluster.wait("quiet", 100, lambda: next(answers))
    assert capsys.readouterr().out.count("the Job x runs") == 1
    with pytest.raises(tool.Stop, match="quiet: not within -1 s: y is not ready"):
        cluster.wait("quiet", -1, lambda: "y is not ready")


def test_a_second_try_takes_the_next_number(cluster):
    cluster.receipt = {"result": "fail"}
    with pytest.raises(tool.Stop, match="HAS FAILED"):
        step(cluster, "copy", TARGET, None, None)
    with pytest.raises(tool.Stop, match="has not made a copy"):
        step(cluster, "stop")
    cluster.receipt = {}
    with pytest.raises(tool.Stop, match="there already. Take the next number"):
        step(cluster, "copy", TARGET, None, None)
    cluster.names = ["verdify-db", "verdify-db-2"]
    step(cluster, "copy", TARGET, None, None, ordinal=2)
    step(cluster, "stop", ordinal=2)
    step(cluster, "start", IMAGE, False, None, ordinal=2)
    assert [name for kind, name in cluster.o if kind == "Pod"] == ["verdify-db-2"]
    assert any(a.endswith(" verdify-db-3 %p") for a in cluster.server(cluster.o["StatefulSet", "verdify-db"])["args"])


def test_a_nightly_set_goes_onto_the_new_claim(cluster, tmp_path):
    render = [
        sys.executable,
        str(ROOT / "scripts/render-backup-pair-restore-job.py"),
        "--backup-stem",
        "verdify-20261226T091700Z",
    ]
    done = subprocess.run(
        [*render, "--run-id", "recovery-1", "--timescale-version", "2.29.2"], capture_output=True, text=True, check=True
    )
    file = tmp_path / "set.yaml"
    before = copy.deepcopy(cluster.o)
    file.write_text(done.stdout.replace("activeDeadlineSeconds", "missingDeadline"))
    with pytest.raises(tool.Stop, match="activeDeadlineSeconds"):
        step(cluster, "copy", None, None, None, file)
    assert cluster.o == before
    file.write_text(done.stdout)
    passed = "[restore-pair] PASS: paired logical restore and bounded audit complete"
    cluster.logs = lambda job: cluster.log(job) if job.endswith("-names") else passed
    waits, wait = {}, cluster.wait

    def record_wait(what, seconds, probe):
        waits[what] = seconds
        wait(what, seconds, probe)

    cluster.wait = record_wait
    step(cluster, "copy", None, None, None, file)
    name = "verdify-backup-pair-restore-recovery-1"
    spec = cluster.o["Job", name]["spec"]
    assert waits[f"{name} ends"] == spec["activeDeadlineSeconds"] == 10800
    assert spec["ttlSecondsAfterFinished"] == 604800
    job = spec["template"]["spec"]
    used = [v["persistentVolumeClaim"]["claimName"] for v in job["volumes"] if "persistentVolumeClaim" in v]
    assert sorted(used) == ["db-data-verdify-db-1", "verdify-db-dumps"]
    recovery = tool.Recovery(cluster, False)
    recovery.target = TARGET
    recovery.job = "verdify-backup-pair-restore-recovery-1"
    recovery.stop()
    recovery = tool.Recovery(cluster, False)
    recovery.target = TARGET
    recovery.job = "verdify-backup-pair-restore-recovery-1"
    recovery.start(IMAGE, False, None)
    with pytest.raises(tool.Stop, match="a nightly set is not rehearsed here"):
        step(cluster, "copy", None, None, None, file, rehearsal=True)
    old_is_untouched(cluster, before)


def edit(path, value):
    def change(cluster):
        kind, name, *way, last = path
        at = cluster.o[kind, name]
        for part in way:
            at = at.setdefault(part, {})
        at[last] = value

    return change


STATEFULSET, CLAIM = ("StatefulSet", "verdify-db"), ("PersistentVolumeClaim", OLD_CLAIM)
VOLUME, APP = ("PersistentVolume", OLD_VOLUME), ("Application", "verdify-prod-dark")
UNSAFE = {
    "scaled claims go": edit((*STATEFULSET, "spec", "persistentVolumeClaimRetentionPolicy", "whenScaled"), "Delete"),
    "claims go with it": edit((*STATEFULSET, "spec", "persistentVolumeClaimRetentionPolicy", "whenDeleted"), "Delete"),
    "the claim is owned": edit((*CLAIM, "metadata", "ownerReferences"), [{"kind": "StatefulSet"}]),
    "the claim is going": edit((*CLAIM, "metadata", "deletionTimestamp"), "now"),
    "the volume goes": edit((*VOLUME, "spec", "persistentVolumeReclaimPolicy"), "Delete"),
    "another holds the volume": edit((*VOLUME, "spec", "claimRef", "uid"), "other"),
    "a sync runs": edit((*APP, "status", "operationState", "phase"), "Running"),
    "a sync waits": edit((*APP, "operation"), {"sync": {}}),
    "syncs by itself": edit((*APP, "spec", "syncPolicy", "automated"), {}),
    "the volume is not known": lambda cluster: setattr(cluster, "silent", ("get pv ",)),
    "Argo CD is silent": lambda cluster: setattr(cluster, "silent", ("argocd",)),
    "the claims are not known": lambda cluster: setattr(cluster, "silent", ("get pvc",)),
}


OF_A_VOLUME = [*list(UNSAFE)[:6], "the volume is not known", "the claims are not known"]


@pytest.mark.parametrize("reason", UNSAFE)
@pytest.mark.parametrize("name", ["stop", "copy", "start", "writers", "after", "rehearsed copy"])
def test_nothing_is_changed_when_the_old_volume_is_not_safe(cluster, reason, name, capsys):
    if name in ("start", "stop"):
        step(cluster, "copy", TARGET, None, None)
    if name == "start":
        step(cluster, "stop")
    cluster.sent.clear()
    UNSAFE[reason](cluster)
    args = {"copy": (TARGET, None, None), "rehearsed copy": (TARGET, None, None), "start": (IMAGE, False, None)}
    if name == "writers" and reason in OF_A_VOLUME:
        # The database runs, and its services must not stay away for this. They come back and the fault is named.
        step(cluster, name)
        assert {(verb, kind) for verb, kind, _ in cluster.sent} == {("patch", "Deployment"), ("patch", "CronJob")}
        assert "REPAIR THIS AFTERWARDS" in capsys.readouterr().out
        return
    with pytest.raises(tool.Stop):
        step(cluster, name.split()[-1], *args.get(name, ()), rehearsal="rehearsed" in name)
    assert cluster.sent == []


@pytest.mark.parametrize("missing", ["the pod runs", "base backup is active", "another image", "no copy"])
def test_start_refuses_what_does_not_fit(cluster, missing):
    if missing != "no copy":
        step(cluster, "copy", TARGET, None, None)
    if missing not in ("no copy", "the pod runs"):
        step(cluster, "stop")
    if missing == "base backup is active":
        cluster.o["CronJob", tool.BASE_BACKUP]["spec"]["suspend"] = False
    cluster.sent.clear()
    with pytest.raises(tool.Stop):
        step(cluster, "start", IMAGE.replace("a", "b") if missing == "another image" else IMAGE, False, None)
    assert cluster.sent == []


@pytest.mark.parametrize(
    "answers", [{"in_recovery": True}, {"newest_climate_row": None}, {"archive_command": "x verdify-db %p"}]
)
def test_a_wrong_answer_of_the_new_database_stops_the_way(cluster, answers):
    step(cluster, "copy", TARGET, None, None)
    step(cluster, "stop")
    cluster.answers = answers
    with pytest.raises(tool.Stop):
        step(cluster, "start", IMAGE, False, None)


SENDS = [
    ("delete", "job", "verdify-db-recovery-1"),
    ("delete", "pvc", "db-data-verdify-db-1"),
    ("patch", "pvc", OLD_CLAIM),
    ("patch", "pv", "x"),
    ("create", "PersistentVolume", "x"),
    ("create", "PersistentVolumeClaim", OLD_CLAIM),
    ("create", "Secret", "x"),
    ("patch", "statefulset", "another"),
    ("patch", "deployment", "verdify-grafana"),
]
PRODUCTIONS = [
    ("create", "PersistentVolumeClaim", "db-data-verdify-db-1"),
    ("create", "Job", "verdify-db-recovery-1"),
    ("create", "ConfigMap", "verdify-backup-pair-restore-recovery-1"),
    ("create", "NetworkPolicy", "verdify-backup-pair-restore-recovery-1"),
    ("create", "StatefulSet", "verdify-db"),
    ("patch", "statefulset", "verdify-db"),
    *(("patch", "deployment", name) for name in tool.WRITERS),
    *(("patch", "cronjob", name) for name in tool.CRONJOBS),
]


@pytest.mark.parametrize("rehearsal", [False, True])
def test_nothing_else_can_be_sent(cluster, rehearsal):
    tool.Recovery(cluster, rehearsal)
    for verb, kind, name in SENDS + (PRODUCTIONS if rehearsal else []):
        with pytest.raises(tool.Stop, match="not something this step may do"):
            cluster.send(verb, kind, name, {})
    mounts = {
        "volumes": [{"persistentVolumeClaim": {"claimName": OLD_CLAIM if rehearsal else "verdify-ingestor-state"}}]
    }
    with pytest.raises(tool.Stop, match="may mount"):
        cluster.send("create", "Job", f"verdify-db{'-rehearsal' if rehearsal else ''}-recovery-1", mounts)
    assert cluster.sent == []


def test_a_cluster_without_a_mode_sends_nothing():
    with pytest.raises(tool.Stop, match="not something this step may do"):
        tool.Cluster(["false"]).send("patch", "statefulset", "verdify-db", [])


def test_there_is_one_place_that_sends(cluster):
    code = (ROOT / "scripts/db-recover.py").read_text().split('"""', 2)[2]
    assert not re.search(r"""["' ]delete["' ,]""", code)
    assert code.count("subprocess.run") == 2  # _run, and kustomize
    verbs = {key[0] for mode in (tool.LIVE, tool.REHEARSED) for key in mode if key != "mounts"}
    assert verbs == {"create", "patch"}


REHEARSED_CLAIM = "db-data-verdify-db-rehearsal-1"
REHEARSED_FAULTS = {
    "the claim is owned": lambda o: o["PersistentVolumeClaim", REHEARSED_CLAIM]["metadata"].update(
        ownerReferences=[{}]
    ),
    "the claim is going": lambda o: o["PersistentVolumeClaim", REHEARSED_CLAIM]["metadata"].update(
        deletionTimestamp="x"
    ),
    "the claim is pending": lambda o: o["PersistentVolumeClaim", REHEARSED_CLAIM].update(status={"phase": "Pending"}),
    "another holds the volume": lambda o: o["PersistentVolume", f"pvc-of-{REHEARSED_CLAIM}"]["spec"].update(
        claimRef={"uid": "x"}
    ),
}


@pytest.mark.parametrize("fault", REHEARSED_FAULTS)
def test_the_rehearsals_claim_is_checked_like_productions(cluster, fault):
    step(cluster, "copy", TARGET, None, None, rehearsal=True)
    cluster.sent.clear()
    REHEARSED_FAULTS[fault](cluster.o)
    with pytest.raises(tool.Stop, match="nothing was changed"):
        step(cluster, "start", IMAGE, False, None, rehearsal=True)
    assert cluster.sent == []


@pytest.mark.parametrize("step_name", ["start", "end"])
def test_a_change_of_the_rehearsals_claim_during_a_step_is_seen(cluster, step_name):
    step(cluster, "copy", TARGET, None, None, rehearsal=True)
    if step_name == "end":
        step(cluster, "start", IMAGE, False, None, rehearsal=True)
    recovery = tool.Recovery(cluster, True)
    recovery.target = TARGET
    settle = cluster.settle

    def meddle(body):
        settle(body)
        cluster.o["PersistentVolumeClaim", REHEARSED_CLAIM]["metadata"]["uid"] = "another"

    cluster.settle = meddle
    with pytest.raises(tool.Stop, match="LOOK AT ONCE"):
        getattr(recovery, step_name)(*((IMAGE, False, None) if step_name == "start" else ()))


STRANGE = {
    "component": lambda t: t["metadata"]["labels"].update({"app.kubernetes.io/component": "db"}),
    "one label more": lambda t: t["metadata"]["labels"].update({"more": "x"}),
    "an archive": lambda t: t["spec"]["containers"][0]["args"].__setitem__(-3, "archive_mode=on"),
    "a secret": lambda t: t["spec"]["containers"][0]["env"].append({"name": "K", "valueFrom": {"secretKeyRef": {}}}),
    "a second container": lambda t: t["spec"]["containers"].append({"name": "x"}),
    "an init container": lambda t: t["spec"].update(initContainers=[{"name": "x"}]),
    "another volume": lambda t: t["spec"]["volumes"].append({"name": "x"}),
}


@pytest.mark.parametrize("what", STRANGE)
def test_a_statefulset_that_is_there_must_be_the_isolated_one(cluster, what):
    step(cluster, "copy", TARGET, None, None, rehearsal=True)
    body = tool.Recovery(cluster, True).rehearsal_body(IMAGE)
    body["spec"]["template"] = copy.deepcopy(body["spec"]["template"])
    body["spec"]["podManagementPolicy"] = "OrderedReady"  # a default of the server is no difference
    cluster.o["StatefulSet", "verdify-db-rehearsal"] = body
    STRANGE[what](body["spec"]["template"])
    cluster.sent.clear()
    with pytest.raises(tool.Stop, match="is not the isolated one"):
        step(cluster, "start", IMAGE, False, None, rehearsal=True)
    assert cluster.sent == []


def test_the_rehearsal_touches_nothing_of_production(cluster):
    before = copy.deepcopy(cluster.o)
    for name, args in (("check", ()), ("copy", (TARGET, None, None)), ("start", (IMAGE, False, None)), ("end", ())):
        step(cluster, name, *args, rehearsal=True)
    for key, body in before.items():
        assert cluster.o[key] == body, key
    assert {name for _, _, name in cluster.sent} == {
        "verdify-db-rehearsal", "db-data-verdify-db-rehearsal-1", "verdify-db-rehearsal-recovery-1", "verdify-db-rehearsal-recovery-1-names",
    }  # fmt: skip
    # It took the same way: made at 0 without a number, then begun at 1.
    server = cluster.o["StatefulSet", "verdify-db-rehearsal"]
    assert server["spec"]["ordinals"] == {"start": 1} and server["spec"]["replicas"] == 0
    assert ("PersistentVolumeClaim", "db-data-verdify-db-rehearsal-1") in cluster.o


def test_nothing_of_production_selects_the_rehearsals_server(cluster):
    server = tool.Recovery(cluster, True).rehearsal_body(IMAGE)
    labels = server["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/component"] == "db-restore-drill"

    def matches(selector):
        wanted = selector.get("matchLabels") or {}
        rules = selector.get("matchExpressions") or []
        inside = {
            "In": lambda e: labels.get(e["key"]) in e["values"],
            "NotIn": lambda e: labels.get(e["key"]) not in e["values"],
        }
        inside |= {"Exists": lambda e: e["key"] in labels, "DoesNotExist": lambda e: e["key"] not in labels}
        return all(labels.get(k) == v for k, v in wanted.items()) and all(inside[e["operator"]](e) for e in rules)

    policies, seen = [], 0
    for body in rendered_objects():
        kind, name, spec = body["kind"], body["metadata"]["name"], body.get("spec") or {}
        if kind == "Service" and spec.get("selector"):
            seen += 1
            assert not matches({"matchLabels": spec["selector"]}), name
        if kind == "PodDisruptionBudget" or (kind in ("Deployment", "StatefulSet")):
            seen += 1
            assert not matches(spec["selector"]), name
        if kind == "NetworkPolicy" and matches(spec["podSelector"]):
            policies.append(name)
            assert not spec.get("ingress") and not spec.get("egress"), name
    assert seen > 20 and "verdify-db-restore-drill-deny-all" in policies
    pod = server["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert "secret" not in json.dumps(pod).lower().replace("imagepullsecrets", "")
    assert container["args"][-4:] == ["-c", "archive_mode=off", "-c", "archive_command=/bin/false"]
    assert not [a for a in container["args"] if "barman" in a] and "-c -c" not in " ".join(container["args"])
    assert container["args"].count("-c") == len([a for a in container["args"] if "=" in a])
    assert "annotations" not in server["metadata"]  # Argo CD's tracking mark must not come along
    assert pod["automountServiceAccountToken"] is False


def test_the_copy_gets_the_archives_read_only_key_and_the_new_claim_only(cluster):
    body = tool.Recovery(cluster, False).copy_body(TARGET, "verdify-db-2", IMAGE)
    pod = body["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert [v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"] if "persistentVolumeClaim" in v] == [
        "db-data-verdify-db-1"
    ]
    values = {e["name"]: e.get("value") for e in container["env"]}
    assert values["PITR_TARGET_TIME"] == TARGET and values["ARCHIVE_SERVER_NAME"] == "verdify-db-2"
    assert "s3-writer" not in json.dumps(body)


@pytest.fixture
def checkout(tmp_path, beginning):
    shutil.copytree(beginning / "deploy", tmp_path / "deploy")
    return tmp_path


def test_git_gets_the_number_the_claim_and_the_archive_name_and_the_render_is_compared(cluster, checkout):
    # The live objects are those of this render, so the image is the render's here.
    image = cluster.server(rendered_database(checkout))["image"]
    cluster.server(cluster.o["StatefulSet", "verdify-db"])["image"] = image
    # The first copy failed and its claim stays. The second went into service.
    cluster.receipt = {"result": "fail"}
    with pytest.raises(tool.Stop, match="verdify-db-recovery-1 HAS FAILED"):
        step(cluster, "copy", TARGET, None, None)
    cluster.receipt = {}
    for name, args in (("copy", (TARGET, None, None)), ("stop", ()), ("start", (image, False, None))):
        step(cluster, name, *args, ordinal=2)
    with pytest.raises(
        tool.Stop, match="DO NOT SYNC: the StatefulSet does not begin at 2.*would copy db-data-verdify-db-0"
    ):
        step(cluster, "render", checkout)
    step(cluster, "git", checkout)
    step(cluster, "render", checkout)
    names = [o["metadata"]["name"] for o in objects(checkout) if o["kind"] == "PersistentVolumeClaim"]
    assert {OLD_CLAIM, "db-data-verdify-db-1", "db-data-verdify-db-2"} <= set(names)
    step(cluster, "git", checkout)  # a second time changes nothing more
    step(cluster, "render", checkout)
    # What the sync brings: now the base backup reads the new volume and may run.
    for body in objects(checkout):
        if (body["kind"], body["metadata"]["name"]) == ("CronJob", tool.BASE_BACKUP):
            cluster.o["CronJob", tool.BASE_BACKUP] = body
    step(cluster, "after")
    assert cluster.o["CronJob", tool.BASE_BACKUP]["spec"]["suspend"] is False


def objects(checkout):
    done = subprocess.run(
        ["kustomize", "build", str(checkout / "deploy/k8s/overlays/prod")], capture_output=True, text=True, check=True
    )
    return [body for body in yaml.safe_load_all(done.stdout) if body]


def rendered_database(checkout):
    (body,) = [o for o in objects(checkout) if (o["kind"], o["metadata"]["name"]) == ("StatefulSet", "verdify-db")]
    return body
