#!/usr/bin/env python3
"""Put a copy of verdify-db from the backup archive into service, on a new claim, and delete nothing (#2390).

docs/runbooks/db-backup-pair-restore.md, "Put a recovered copy into service", says when to use this and what comes
between the steps. The StatefulSet begins at another number: with ``spec.ordinals.start: 1`` its pod is ``verdify-db-1``
on the claim ``db-data-verdify-db-1``. The Service and the network policies select the same labels as before. The old
claim and its volume stay as they are, and no pod mounts them.

    db-recover.py check                                       reads only: is everything as the way needs it?
    db-recover.py copy --target 2026-12-26T21:14:00+00:00     the archive's copy, straight onto the new claim. The old
                                                              database may still run, or be lost
    db-recover.py copy --nightly FILE                         or a nightly set, as render-backup-pair-restore-job.py wrote it
    db-recover.py stop --target THE-SAME                      only when the copy is good and both volumes are kept:
                                                              the writers and the CronJobs, then the database
    db-recover.py start --target THE-SAME --image NAME@sha256:DIGEST
                                                              the database on that claim, with its checks
    db-recover.py writers                                     the services and the CronJobs, but not the base backup
    db-recover.py git --checkout DIR                          writes the new number, claim and archive name into Git's files
    db-recover.py render --checkout DIR                       does the render say what runs? Before the first sync
    db-recover.py after                                       after that sync: the base backup, on the new claim

``--ordinal N`` takes another number, for a second try: a claim that was used once is never used for another copy.
``--lost-claim NAME`` goes on without a claim that is gone or Lost, in every step up to ``render``. It is refused as long
as a volume of that claim is there, in Kubernetes or in Longhorn: that volume is bound again instead, as step 1 of the
runbook says. With it, ``git`` takes the claim out of Git.
``stop --return --ordinal 0`` and ``start --return --ordinal 0 --archive verdify-db`` go back to the old volume.

``--rehearsal`` does ``check``, ``copy`` and ``start`` with the same code on a StatefulSet, a claim and a volume of its
own. That server has no archive and no Secret, no Service selects it, and the restore drill's NetworkPolicy refuses it
all traffic. ``end`` then sets it to 0. Production is only read: in a rehearsal nothing can be sent for another name than
those of the rehearsal's own objects.

What holds for every step:
- ``Cluster.send`` sends every change, and only what ``LIVE`` or ``REHEARSED`` lists by kind and name. Nothing there
  deletes anything or changes a claim or a volume.
- It stops before its first change unless the StatefulSet keeps its claims, the claims have no owner that could take
  them along, their volumes are kept, no sync runs, and Argo CD does not sync by itself.
- At its end it reads all claims of the database and their volumes again and compares them with the beginning.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import functools
import importlib.util
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("longhorn_room", ROOT / "scripts/longhorn_room.py")
longhorn_room = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(longhorn_room)

NAMESPACE = "verdify-prod"
APPLICATION = "verdify-prod-dark"
PRODUCTION = "verdify-db"
REHEARSAL = "verdify-db-rehearsal"
DRILL = "verdify-db-pitr-drill"
BASE_BACKUP = "verdify-db-base-backup"
REHEARSAL_CLASS = "longhorn-v1-rebuildable-rwo"
REHEARSAL_LABELS = {
    # The restore drill's component: verdify-db-restore-drill-deny-all refuses all traffic, and no Service selects it.
    "app.kubernetes.io/component": "db-restore-drill",
    "app.kubernetes.io/name": REHEARSAL,
    "app.kubernetes.io/part-of": "verdify",
}
# The counts in Git.
WRITERS = {"verdify-ingestor": 1, "verdify-setpoint-server": 1, "verdify-api": 2, "verdify-mcp": 2}
WRITERS |= {"verdify-operator-api": 1}
CRONJOBS = ("verdify-band-curve-refresh", "verdify-db-backup", BASE_BACKUP, "verdify-greenhouse-brief")
CRONJOBS += ("verdify-lab-publisher", "verdify-vision")
KEEP = {"whenDeleted": "Retain", "whenScaled": "Retain"}
LOST_HELP = "If it is gone or Lost, step 1 of docs/runbooks/db-backup-pair-restore.md says what to do"
PROD_OVERLAY = "deploy/k8s/overlays/prod"
PROTECTED = {"argocd.argoproj.io/sync-options": "Prune=false,Delete=false"}
IMAGE = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}")
ARCHIVE_ARG = re.compile(r"^(archive_command=barman-cloud-wal-archive .* )(verdify-db(?:-\d+)?)( %p)$")
ATTEST = {
    "api": "fn_runtime_attest_ordinary_login",
    "ingestor": "fn_runtime_attest_ordinary_login",
    "mcp": "fn_mcp_runtime_attest_ordinary_login",
}
NAMES_SCRIPT = """
import json, os, boto3
bucket, prefix = os.environ["ARCHIVE_DESTINATION"].removeprefix("s3://").split("/", 1)
pages = boto3.client("s3", endpoint_url=os.environ["ARCHIVE_ENDPOINT"]).get_paginator("list_objects_v2")
found = [p["Prefix"].rstrip("/").rsplit("/", 1)[-1] for page in pages.paginate(Bucket=bucket, Prefix=prefix + "/", Delimiter="/")
         for p in page.get("CommonPrefixes", [])]
print(json.dumps({"event": "verdify_archive_names", "names": sorted(found)}))
"""


class Stop(RuntimeError):
    """The step ends here. The message says whether something was changed."""


def say(text: str) -> None:
    print(f"{dt.datetime.now(dt.UTC):%H:%M:%SZ} {text}", flush=True)


def claims_in(body) -> set[str]:
    """Every claim that a body mounts."""
    if isinstance(body, dict):
        own = {body["persistentVolumeClaim"]["claimName"]} if "persistentVolumeClaim" in body else set()
        return own.union(*(claims_in(value) for value in body.values()))
    return set().union(*(claims_in(value) for value in body)) if isinstance(body, list) else set()


RESTORE = r"verdify-backup-pair-restore-[a-z0-9-]+"
# What each mode may send: kind and whole name. "mounts" is what a created Job may mount.
COPY_CLAIM, COPY_TARGET = "verdify.ai/copy-for-claim-uid", "verdify.ai/copy-of"
NIGHTLY_JOB = "verdify-backup-pair-restore-recovery-"
LIVE = {
    ("create", "PersistentVolumeClaim"): rf"db-data-{PRODUCTION}-[1-9]\d*",
    ("create", "Job"): rf"{PRODUCTION}-recovery-\d+(-names)?|{BASE_BACKUP}-recovery-\d+-\d+|{RESTORE}",
    ("create", "ConfigMap"): RESTORE,
    ("create", "NetworkPolicy"): RESTORE,
    ("patch", "statefulset"): PRODUCTION,
    ("patch", "deployment"): "|".join(WRITERS),
    ("patch", "cronjob"): "|".join(CRONJOBS),
    "mounts": rf"db-data-{PRODUCTION}-\d+|verdify-db-dumps",
}
REHEARSED = {
    ("create", "PersistentVolumeClaim"): rf"db-data-{REHEARSAL}-[1-9]\d*",
    ("create", "Job"): rf"{REHEARSAL}-recovery-\d+(-names)?",
    ("create", "StatefulSet"): REHEARSAL,
    ("patch", "statefulset"): REHEARSAL,
    "mounts": rf"db-data-{REHEARSAL}-[1-9]\d*",
}


class Cluster:
    def __init__(self, kubectl: list[str], poll: float = 3.0, may: dict | None = None):
        self.kubectl, self.poll, self.may = kubectl, poll, may or {}

    def _run(self, args: list[str], stdin: str | None = None, timeout: float = 45) -> str:
        try:
            done = subprocess.run(
                [*self.kubectl, f"--request-timeout={timeout - 5:.0f}s", *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise Stop(f"no answer: kubectl {' '.join(args[:4])}") from None
        if done.returncode != 0:
            raise Stop(f"kubectl {' '.join(args[:6])}: {done.stderr.strip()[-400:]}")
        return done.stdout

    def get(self, kind: str, name: str | None = None, namespace: str = NAMESPACE, selector: str = "") -> dict | None:
        """The object, or None when the server says that it is not there. No answer is an error."""
        args = ["-n", namespace, "get", kind, *([name, "--ignore-not-found"] if name else []), "-o", "json"]
        text = self._run([*args, *(["-l", selector] if selector else [])])
        return json.loads(text) if text.strip() else None

    def need(self, kind: str, name: str, namespace: str = NAMESPACE) -> dict:
        found = self.get(kind, name, namespace)
        if found is None:
            raise Stop(f"{kind} {name} is not there")
        return found

    def logs(self, job: str) -> str:
        return self._run(["-n", NAMESPACE, "logs", f"job/{job}", "--tail=-1"])

    def psql(self, pod: str, sql: str, user: str = "verdify") -> str:
        command = ["env", "PGCONNECT_TIMEOUT=5", "psql", "-X", "-U", user, "-d", "verdify", "-v", "ON_ERROR_STOP=1"]
        return self._run(
            ["-n", NAMESPACE, "exec", pod, "-c", "postgres", "--", *command, "-Atqc", sql], timeout=120
        ).strip()

    def create(self, body: dict, dry: bool = False) -> None:
        self.send("create", body["kind"], body["metadata"]["name"], body, dry)

    def patch(self, kind: str, name: str, operations: list[dict]) -> None:
        self.send("patch", kind, name, operations)

    def send(self, verb: str, kind: str, name: str, body, dry: bool = False) -> None:
        """The only place that changes the cluster."""
        if not re.fullmatch(self.may.get((verb, kind), "(?!)"), name):
            raise Stop(f"not something this step may do: {verb} {kind} {name}")
        if strange := [c for c in claims_in(body) if not re.fullmatch(self.may["mounts"], c)]:
            raise Stop(f"not something this step may mount: {', '.join(strange)}")
        if verb == "create":
            args = ["create", "-f", "-", *(["--dry-run=server"] if dry else [])]
            self._run(["-n", NAMESPACE, *args], stdin=json.dumps(body))
        else:
            self._run(["-n", NAMESPACE, "patch", kind, name, "--type=json", "-p", json.dumps(body)])

    def wait(self, what: str, seconds: float, probe) -> None:
        """Until probe() gives an empty text. Until then the text says what is missing: it is printed when it changes and
        every minute. One answer that does not come is no reason to end."""
        begin = time.monotonic()
        said, when = "", begin
        while True:
            try:
                missing = probe()
            except Stop as exc:
                if getattr(exc, "final", False):
                    raise
                missing = str(exc)
            if not missing:
                return
            spent = time.monotonic() - begin
            if spent > seconds:
                raise Stop(f"{what}: not within {seconds:.0f} s: {missing}")
            if missing != said or time.monotonic() - when >= 60:
                say(f"waiting, {spent:.0f} s: {missing}")
                said, when = missing, time.monotonic()
            time.sleep(self.poll)


def failed(text: str) -> Stop:
    """A Stop that ends a wait at once."""
    stop = Stop(text)
    stop.final = True
    return stop


def holds(found, wanted) -> bool:
    """Does an object of the server say all that was wanted? The server adds defaults, and only those may be more."""
    if isinstance(wanted, dict):
        return isinstance(found, dict) and all(key in found and holds(found[key], wanted[key]) for key in wanted)
    if isinstance(wanted, list):
        same = isinstance(found, list) and len(found) == len(wanted)
        return same and all(holds(one, other) for one, other in zip(found, wanted, strict=True))
    return found == wanted


class Recovery:
    def __init__(self, cluster: Cluster, rehearsal: bool, ordinal: int | None = None, lost: str | None = None):
        self.c, self.rehearsal, self.lost = cluster, rehearsal, lost
        cluster.may = REHEARSED if rehearsal else LIVE
        self.name = REHEARSAL if rehearsal else PRODUCTION
        self.asked = ordinal
        self.unread: dict[str, str] = {}
        self.target: str | None = None  # of the copy: `stop` and `start` go on only with the copy of this moment
        self.production = cluster.need("statefulset", PRODUCTION)
        self.job = f"{self.name}-recovery-{self.ordinal}"
        self.names_job = f"{self.job}-names"

    # ---- what is there -------------------------------------------------------------------------------------------
    @functools.cached_property
    def before(self) -> dict[str, tuple]:
        """The claims as this step found them. Every step but `writers` reads them in `safe`, before its first change."""
        return self.claims()

    @staticmethod
    def first(statefulset: dict) -> int:
        return (statefulset["spec"].get("ordinals") or {}).get("start", 0)

    @staticmethod
    def server(statefulset: dict) -> dict:
        (container,) = [c for c in statefulset["spec"]["template"]["spec"]["containers"] if c["name"] == "postgres"]
        return container

    @property
    def ordinal(self) -> int:
        if self.asked is not None:
            return self.asked
        return 1 if self.rehearsal else self.first(self.production) + 1

    def claim(self, ordinal: int | None = None) -> str:
        return f"db-data-{self.name}-{self.ordinal if ordinal is None else ordinal}"

    def claims(self) -> dict[str, tuple]:
        """Every claim of the database and of its rehearsal, with its volume. All that must not change."""
        found = {}
        for claim in self.c.get("pvc")["items"]:
            name = claim["metadata"]["name"]
            if not re.fullmatch(rf"db-data-({PRODUCTION}|{REHEARSAL})-\d+", name):
                continue
            volume = claim["spec"].get("volumeName")
            held = None
            if volume:
                # A volume that is gone or cannot be read is a fault of this claim. `fit` decides whether it matters.
                self.unread.pop(name, None)
                try:
                    if (held := self.c.get("pv", volume)) is None:
                        self.unread[name] = f"its volume {volume} is not there"
                except Stop as exc:
                    self.unread[name] = f"its volume {volume} cannot be read: {exc}"
            found[name] = (
                claim["metadata"]["uid"],
                volume,
                claim["status"].get("phase"),
                held and held["metadata"]["uid"],
                held and held["spec"]["persistentVolumeReclaimPolicy"],
                held and (held["spec"].get("claimRef") or {}).get("uid"),
                bool(claim["metadata"].get("ownerReferences") or claim["metadata"].get("deletionTimestamp")),
            )
        return found

    def safe(self, needed: set[str] | None = None) -> None:
        """What must hold before anything is changed. ``needed``: the claims that matter, if not all of them."""
        found = self.before
        if self.lost:
            self.is_lost()
        for name in {PRODUCTION, self.name}:
            statefulset = self.c.get("statefulset", name)
            if statefulset and (fault := self.loses(statefulset)):
                raise Stop(f"nothing was changed: {fault}")
        if needed is None and self.in_use() not in found and self.in_use() != self.lost:
            raise Stop(f"nothing was changed: the claim {self.in_use()} is not there. {LOST_HELP}")
        self.fit(set(found) if needed is None else needed)
        self.no_sync()

    @staticmethod
    def in_git(checkout: Path) -> dict[str, tuple[Path, str]]:
        """The database's claims that a checkout names: the file of each, and its volume."""
        found = {}
        for file in sorted((checkout / PROD_OVERLAY).glob("db-data*-protected-pvc.yaml")):
            body = yaml.safe_load(file.read_text())
            found[body["metadata"]["name"]] = (file, body["spec"]["volumeName"])
        return found

    def there(self, volume: str) -> str:
        """Where a volume still is: as an object of Kubernetes, or only in Longhorn, which holds the data."""
        if self.c.get("pv", volume):
            return "pv"
        return "volumes.longhorn.io" if self.c.get("volumes.longhorn.io", volume, "longhorn-system") else ""

    def not_replaced(self, checkout: Path) -> None:
        """A claim that was made anew, on an empty volume, while the volume that Git names for it is still there."""
        for claim, (_, volume) in self.in_git(checkout).items():
            now = (self.before.get(claim) or (None, None))[1]
            if now not in (None, volume) and (where := self.there(volume)):
                raise Stop(
                    f"nothing was changed: {claim} is on {now}, but its volume in Git, {volume}, is still there"
                    f" ({where}). Bind that one again (step 1 of the runbook)"
                )

    def is_lost(self, checkout: Path | None = None) -> None:
        """--lost-claim is true only when the claim has no volume any more. A volume that is there is bound again.

        A claim that is gone names no volume, and one that the StatefulSet made anew names an empty one. Git still
        names the volume with the readings, and Longhorn can hold it when Kubernetes has lost its object.
        """
        if self.rehearsal or not re.fullmatch(rf"db-data-{PRODUCTION}-\d+", self.lost):
            raise Stop(f"nothing was changed: {self.lost} is not a claim of the database")
        _, now, phase = (self.before.get(self.lost) or (None,) * 3)[:3]
        _, volume = self.in_git(checkout or ROOT).get(self.lost, (None, None))
        if volume is None:
            raise Stop(
                f"nothing was changed: no file in {PROD_OVERLAY} names the volume of {self.lost}. After step"
                " 6 of the runbook, go on without the option"
            )
        if where := self.there(volume):
            raise Stop(
                f"nothing was changed: {self.lost} is not lost, its volume {volume} is there ({where})."
                " Bind it again (step 1 of the runbook)"
            )
        if now not in (None, volume) and self.there(now):
            raise Stop(
                f"nothing was changed: {self.lost} is on the new volume {now}, and {volume} is lost."
                " Go on without the option (step 1 of the runbook)"
            )
        for body in self.c.get("pv")["items"]:
            holder = body["spec"].get("claimRef") or {}
            if (holder.get("namespace"), holder.get("name")) == (NAMESPACE, self.lost):
                raise Stop(
                    f"nothing was changed: the volume {body['metadata']['name']} says that it belongs to {self.lost}."
                    " See what it holds (step 1 of the runbook)"
                )
        if phase not in (None, "Lost"):
            raise Stop(
                f"nothing was changed: {self.lost} is not lost, it is {phase}. The StatefulSet made it anew: set that to"
                " 0 and remove the claim (step 1 of the runbook)"
            )
        say(f"going on without {self.lost}, which has no volume any more")

    @staticmethod
    def loses(statefulset: dict) -> str:
        keeps = statefulset["spec"].get("persistentVolumeClaimRetentionPolicy") == KEEP
        return "" if keeps else f"the StatefulSet {statefulset['metadata']['name']} does not keep its claims"

    def in_use(self) -> str:
        return f"db-data-{PRODUCTION}-{self.first(self.production)}"

    def fit(self, needed: set[str]) -> None:
        """Every claim bound to its own kept volume, without an owner. A fault stops only if the claim is needed."""
        for name, (uid, volume, phase, _, policy, holder, owned) in self.before.items():
            fault = ""
            if name == self.lost:
                continue
            if owned:
                fault = f"{name} has an owner, or it is being deleted"
            elif volume is None and name != self.in_use():
                continue  # a claim that no copy has used yet
            elif name in self.unread:
                fault = f"{name}: {self.unread[name]}"
            elif REHEARSAL in name and phase == "Bound" and holder == uid:
                continue  # its class does not keep volumes, and nothing here ends the claim
            elif phase != "Bound" or policy != "Retain" or holder != uid:
                fault = f"{name} is {phase}, its volume says {policy}, and it must be Bound and Retain"
            if fault and name in needed:
                more = f". {LOST_HELP}" if phase == "Lost" else ""
                raise Stop(f"nothing was changed: {fault}{more}")
            if fault:
                say(f"REPAIR THIS AFTERWARDS: {fault}. This step does not need it")

    def kept(self, back: bool, stopped: bool = False) -> None:
        """The claim to go to: there, bound, its volume its own and kept, and a good copy on it. Before anything stops.

        ``stopped``: the database may be at 0 on this very claim. So it is after a `start` that ended before its first
        change, and then `start --return` begins it again where it was."""
        name = self.claim()
        if self.ordinal == self.first(self.production) and not self.rehearsal:
            if not (stopped and self.production["spec"]["replicas"] == 0):
                raise Stop(
                    f"nothing was changed: {name} is the claim in use. If the database is at 0 there, go on with"
                    " start --return; if only the services are stopped, with writers"
                )
        uid, _, phase, _, policy, holder, owned = self.before.get(name) or (None,) * 7
        good = uid and phase == "Bound" and holder == uid and not owned and (policy == "Retain" or self.rehearsal)
        if not good:
            raise Stop(f"nothing was changed: {name} is {phase or 'not there'}, its volume says {policy}")
        if not back:
            say(f"the copy on {name} is good: {json.dumps(self.passed(), sort_keys=True)}")

    def no_sync(self) -> None:
        app = self.c.need("applications.argoproj.io", APPLICATION, "argocd")
        if ((app["spec"].get("syncPolicy") or {}).get("automated")) is not None:
            raise Stop(f"nothing was changed: {APPLICATION} syncs by itself")
        phase = ((app.get("status") or {}).get("operationState") or {}).get("phase")
        if app.get("operation") or phase in ("Running", "Terminating"):
            raise Stop(f"nothing was changed: a sync of {APPLICATION} runs")

    def unchanged(self) -> None:
        after = self.claims()
        for name, was in self.before.items():
            now = after.get(name)
            if was[1] is not None and now is not None and was[3] is None:
                was, now = (*was[:2], was[6]), (*now[:2], now[6])  # its volume was a fault already, and named
            if now != was and was[1] is not None:
                raise Stop(f"LOOK AT ONCE: {name} was {was} and is {now}")
        say("the claims are as before: " + ", ".join(f"{n} on {w[1]}" for n, w in sorted(self.before.items()) if w[1]))

    def pods(self, statefulset: str) -> list[dict]:
        def owned(pod: dict) -> bool:
            owners = pod["metadata"].get("ownerReferences") or []
            return any(o["kind"] == "StatefulSet" and o["name"] == statefulset for o in owners)

        return [pod for pod in self.c.get("pods")["items"] if owned(pod)]

    @staticmethod
    def state(pod: dict) -> str:
        """A pod in a few words: what it waits for, or how often its container ended."""
        status = pod.get("status") or {}
        words = [status.get("phase") or "no phase"]
        for condition in status.get("conditions") or []:
            if condition["type"] == "PodScheduled" and condition["status"] != "True":
                words.append(f"no machine: {condition.get('message', '')[:200]}")
        for container in status.get("containerStatuses") or []:
            now = container.get("state") or {}
            words += [
                f"{key} {(value or {}).get('reason') or ''}".strip() for key, value in now.items() if key != "running"
            ]
            if container.get("restartCount"):
                words.append(f"restarts {container['restartCount']}")
        return f"{pod['metadata']['name']}: {', '.join(words)}"

    def states(self, statefulset: str) -> str:
        return "; ".join(self.state(pod) for pod in self.pods(statefulset))

    def at_zero(self) -> dict:
        statefulset = self.c.need("statefulset", self.name)
        pods = [pod["metadata"]["name"] for pod in self.pods(self.name)]
        if statefulset["spec"]["replicas"] != 0 or pods:
            raise Stop(f"nothing was changed: {self.name} is not at 0 ({', '.join(pods) or 'no pod'})")
        return statefulset

    # ---- the steps -----------------------------------------------------------------------------------------------
    def check(self) -> None:
        self.safe()
        if not self.rehearsal:
            self.not_replaced(ROOT)
        for name in WRITERS:
            self.c.need("deployment", name)
        for name in (*CRONJOBS, DRILL):
            self.c.need("cronjob", name)
        # A new CronJob that uses the database must come into the list here, or it runs during the switch.
        # Artifact observers read existing backups only: neither uses the database
        # or its data claim, so they need not be paused during a recovery.
        known = {*CRONJOBS, "verdify-db-restore-drill", "verdify-backup-observe-base", "verdify-backup-observe-dump"}
        others = {j["metadata"]["name"] for j in self.c.get("cronjob")["items"] if not j["spec"].get("suspend")} - known
        if others:
            raise Stop(f"CronJobs that this script does not know are active: {', '.join(sorted(others))}")
        if self.c.get("pvc", self.claim()):
            raise Stop(f"the claim {self.claim()} is there already: take the next number with --ordinal")
        source = self.source_claim()
        say(longhorn_room.require_room(self.c.kubectl, self.storage_class(source), self.size(source)))
        self.class_keeps(source)
        self.c.create(self.claim_body(source), dry=True)
        self.c.create(
            self.copy_body("2026-01-01T00:00:00+00:00", None, self.server(self.production)["image"]), dry=True
        )
        self.c.create(self.names_body(), dry=True)
        if self.rehearsal:
            self.c.create(self.rehearsal_body(self.server(self.production)["image"]), dry=True)
        self.unchanged()
        say(f"good: the next database is {self.name}-{self.ordinal} on {self.claim()}")

    def class_keeps(self, source: dict) -> None:
        name = self.storage_class(source)
        if not self.rehearsal and self.c.need("storageclass", name).get("reclaimPolicy") != "Retain":
            raise Stop(f"nothing was changed: the class {name} does not keep its volumes")

    def stop(self, back: bool = False) -> None:
        self.safe({self.claim()} if back else None)
        self.kept(back)
        statefulset = self.c.need("statefulset", PRODUCTION)
        if not back:
            _, command = self.archive_command(self.server(statefulset))
            say(f"the database will write its log under the name {self.next_archive(command[2])}")
        say("stopping the writers and the CronJobs")
        for name in WRITERS:
            self.scale("deployment", name, 0)
        for name in CRONJOBS:
            self.c.patch("cronjob", name, [{"op": "add", "path": "/spec/suspend", "value": True}])

        def quiet() -> str:
            jobs = [
                f"the Job {job['metadata']['name']} has not ended"
                for job in self.c.get("jobs")["items"]
                if not self.over(job)
                and any(o["name"] in CRONJOBS for o in job["metadata"].get("ownerReferences") or [])
            ]
            left = [
                f"{n} has pods" for n in WRITERS if (self.c.need("deployment", n).get("status") or {}).get("replicas")
            ]
            return ", ".join(jobs + left)

        try:
            self.c.wait("the writers and the running Jobs of the CronJobs end", 1800, quiet)
            first = self.first(statefulset)
            try:
                self.c.psql(f"{PRODUCTION}-{first}", "CHECKPOINT")
            except Stop as exc:
                say(f"no checkpoint, the database does not answer: {exc}")
            # The wait can take half an hour, so all of it is read again: both claims with their volumes, Jobs, syncs.
            self.no_sync()
            if left := quiet():
                raise Stop(left)
            self.unchanged()
        except Stop as exc:
            why = str(exc).removeprefix("nothing was changed: ")
            raise Stop(f"the writers are stopped, the database was not: {why}. `writers` starts them again") from exc
        self.scale("statefulset", PRODUCTION, 0)
        self.c.wait("the database's pod goes", 600, lambda: self.states(PRODUCTION))
        self.unchanged()
        say("the writers and the database are stopped. From now on nobody syncs until the pull request is merged")

    @staticmethod
    def over(job: dict) -> bool:
        """Between two tries a Job has no active pod, and still it has not ended."""
        conditions = (job.get("status") or {}).get("conditions") or []
        return any(c["type"] in ("Complete", "Failed") and c["status"] == "True" for c in conditions)

    def scale(self, kind: str, name: str, count: int) -> None:
        self.c.patch(kind, name, [{"op": "replace", "path": "/spec/replicas", "value": count}])

    def source_claim(self) -> dict:
        """The claim in use says how large the new one is and of which class. If it is gone, the StatefulSet says it."""
        if self.in_use() == self.lost and self.lost not in self.before:
            (template,) = self.production["spec"]["volumeClaimTemplates"]
            return template
        return self.c.need("pvc", self.in_use())

    def storage_class(self, source: dict) -> str:
        return REHEARSAL_CLASS if self.rehearsal else source["spec"]["storageClassName"]

    @staticmethod
    def size(source: dict) -> str:
        return source["spec"]["resources"]["requests"]["storage"]

    def claim_body(self, source: dict) -> dict:
        metadata: dict = {"name": self.claim(), "namespace": NAMESPACE}
        if self.rehearsal:
            metadata["labels"] = REHEARSAL_LABELS
        else:
            metadata["annotations"] = PROTECTED
        return {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": metadata,
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "storageClassName": self.storage_class(source),
                "volumeMode": "Filesystem",
                "resources": {"requests": {"storage": self.size(source)}},
            },
        }

    def drill_job(self, name: str) -> tuple[dict, dict, dict]:
        """A Job made from the archive drill, whose only Secret is the archive's read-only key."""
        spec = copy.deepcopy(self.c.need("cronjob", DRILL)["spec"]["jobTemplate"]["spec"])
        pod = spec["template"]["spec"]
        (container,) = pod["containers"]
        refs = [
            e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"] if "secretKeyRef" in e.get("valueFrom", {})
        ]
        if set(refs) != {"verdify-db-archive-s3-reader"}:
            raise Stop(f"{DRILL} holds another key than the archive's read-only one")
        body = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": spec["template"]["metadata"]["labels"]},
            "spec": spec,
        }
        return body, pod, container

    def names_body(self) -> dict:
        body, _, container = self.drill_job(self.names_job)
        container["command"] = ["python3", "-c", NAMES_SCRIPT]
        return body

    def copy_body(self, target: str, archive: str | None, image: str) -> dict:
        body, pod, container = self.drill_job(self.job)
        container["image"] = image
        values = {"PITR_TARGET_TIME": target, **({"ARCHIVE_SERVER_NAME": archive} if archive else {})}
        container["env"] = [e for e in container["env"] if e["name"] not in values]
        container["env"] += [{"name": name, "value": value} for name, value in values.items()]
        self.onto_the_claim(pod)
        return body

    def nightly(self, file: Path) -> list[dict]:
        """What render-backup-pair-restore-job.py wrote, with the new claim as the place of the copy. The Job comes last."""
        bodies = [body for body in yaml.safe_load_all(file.read_text()) if body]
        bodies = [one for body in bodies for one in (body["items"] if body["kind"] == "List" else [body])]
        kinds = sorted(body["kind"] for body in bodies)
        if kinds != ["ConfigMap", "Job", "NetworkPolicy"]:
            raise Stop(
                f"nothing was changed: {file} does not hold one restore of a nightly set, but {', '.join(kinds)}"
            )
        bodies.sort(key=lambda body: body["kind"] == "Job")
        self.onto_the_claim(bodies[-1]["spec"]["template"]["spec"])
        return bodies

    def onto_the_claim(self, pod: dict) -> None:
        (space,) = [volume for volume in pod["volumes"] if volume["name"] == "restore-data"]
        space.pop("emptyDir")
        space["persistentVolumeClaim"] = {"claimName": self.claim()}
        # A machine where the database can run: the volume is made there.
        pod.pop("affinity", None)
        pod["nodeSelector"] = self.production["spec"]["template"]["spec"].get("nodeSelector") or {}
        pod["priorityClassName"] = "estate-batch" if self.rehearsal else "estate-production"

    def copy(self, target: str | None, archive: str | None, image: str | None, nightly: Path | None = None) -> None:
        if not nightly:
            when = dt.datetime.fromisoformat(target)
            if when.tzinfo is None or when >= dt.datetime.now(dt.UTC):
                raise Stop(
                    "nothing was changed: --target is a past time with an offset, like 2026-12-26T21:14:00+00:00"
                )
        if nightly and self.rehearsal:
            raise Stop("nothing was changed: a nightly set is not rehearsed here, its objects have names of their own")
        self.safe()
        image = image or self.server(self.production)["image"]
        if not IMAGE.fullmatch(image):
            raise Stop("nothing was changed: the image is named by its digest")
        bodies = self.nightly(nightly) if nightly else [self.copy_body(target, archive, image)]
        deadline = bodies[-1]["spec"].get("activeDeadlineSeconds")
        if type(deadline) is not int or deadline <= 0:
            raise Stop("nothing was changed: restore Job needs a positive activeDeadlineSeconds")
        self.job = bodies[-1]["metadata"]["name"]
        self.job_of_this_number()
        if self.c.get("pvc", self.claim()) or self.c.get("job", self.job):
            raise Stop(
                f"nothing was changed: {self.claim()} or {self.job} is there already. Take the next number with --ordinal"
            )
        source = self.source_claim()
        say(longhorn_room.require_room(self.c.kubectl, self.storage_class(source), self.size(source)))
        self.class_keeps(source)
        self.c.create(self.claim_body(source))
        # The Job says for which claim it was made, by uid, and for which moment. `stop` and `start` compare.
        uid = self.c.need("pvc", self.claim())["metadata"]["uid"]
        marks = {COPY_CLAIM: uid, COPY_TARGET: "nightly" if nightly else target}
        bodies[-1]["metadata"].setdefault("annotations", {}).update(marks)
        self.target = None if nightly else target
        self.c.create(self.names_body())
        for body in bodies:
            self.c.create(body)
        say(f"{self.job} makes the copy on {self.claim()}")
        self.ended(self.job, deadline)
        receipt = self.passed()
        say(f"the copy is good: {json.dumps(receipt, sort_keys=True)}")
        self.ended(self.names_job, 600)
        say(f"names in the archive: {', '.join(self.archive_names())}")
        self.schedules()
        self.unchanged()

    def ended(self, job: str, seconds: float) -> None:
        def over() -> str:
            status = self.c.need("job", job).get("status") or {}
            types = {c["type"] for c in status.get("conditions") or [] if c["status"] == "True"}
            if "Failed" in types:
                raise failed(f"{job} HAS FAILED:\n" + "\n".join(self.c.logs(job).splitlines()[-25:]))
            if "Complete" in types:
                return ""
            pods = self.c.get("pods", selector=f"job-name={job}")["items"]
            return "; ".join(self.state(pod) for pod in pods) or f"{job} has no pod yet"

        self.c.wait(f"{job} ends", seconds, over)

    def events(self, job: str, event: str) -> list[dict]:
        found = []
        for line in self.c.logs(job).splitlines():
            if line.startswith("{"):
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("event") == event:
                    found.append(row)
        return found

    def job_of_this_number(self) -> None:
        if self.job not in (f"{self.name}-recovery-{self.ordinal}", f"{NIGHTLY_JOB}{self.ordinal}"):
            raise Stop(f"nothing was changed: {self.job} is not a Job for the number {self.ordinal}")

    def passed(self) -> dict:
        """The receipt of the copy: this number's Job, on this very claim, of this moment, passed with the three logins."""
        self.job_of_this_number()
        job = self.c.need("job", self.job)
        volumes = job["spec"]["template"]["spec"]["volumes"]
        places = [
            (v.get("persistentVolumeClaim") or {}).get("claimName") for v in volumes if v["name"] == "restore-data"
        ]
        if not (job.get("status") or {}).get("succeeded") or not self.over(job) or places != [self.claim()]:
            raise Stop(f"{self.job} has not made a copy on {self.claim()}")
        marks = job["metadata"].get("annotations") or {}
        if marks.get(COPY_CLAIM) != self.c.need("pvc", self.claim())["metadata"]["uid"]:
            raise Stop(f"{self.job} was made for another claim than the {self.claim()} that is there now")
        nightly = self.job.startswith(NIGHTLY_JOB)
        if marks.get(COPY_TARGET) != ("nightly" if nightly else self.target):
            raise Stop(
                f"{self.job} is the copy of {marks.get(COPY_TARGET)}, asked was {self.target}: give its --target"
            )
        if nightly:
            good = "[restore-pair] PASS: paired logical restore and bounded audit complete"
            if good not in self.c.logs(self.job).splitlines():
                raise Stop(f"the log of {self.job} does not show a good restore")
            return {"nightly set": "pass"}
        receipts, counts = (self.events(self.job, f"verdify_pitr_drill_{kind}") for kind in ("receipt", "counts"))
        if not receipts or not counts:
            raise Stop(f"the log of {self.job} does not show a copy")
        receipt = receipts[-1]
        if receipt.get("result") != "pass" or receipt.get("logins") != "api ingestor mcp":
            raise Stop(f"the copy is not good: {json.dumps(receipt)}")
        if receipt.get("target_epoch") != int(dt.datetime.fromisoformat(self.target).timestamp()):
            raise Stop(f"the log of {self.job} shows a copy of {receipt.get('target')}, not of {self.target}")
        keys = ("backup", "target", "last_replayed_xact", "rpo_seconds", "rto_seconds", "step_seconds")
        extra = {key: counts[-1].get(key) for key in ("timescaledb_version", "latest_migration")}
        return {**{key: receipt.get(key) for key in keys}, **extra}

    def archive_names(self) -> list[str]:
        found = self.events(self.names_job, "verdify_archive_names")
        if not found or PRODUCTION not in found[-1]["names"]:
            raise Stop("the archive's list of names is not known")
        return found[-1]["names"]

    @staticmethod
    def archive_command(server: dict) -> tuple[int, re.Match]:
        found = [(i, m) for i, arg in enumerate(server["args"]) if (m := ARCHIVE_ARG.match(arg))]
        if len(found) != 1:
            raise Stop("nothing was changed: the archive command of the database is not known")
        return found[0]

    def next_archive(self, current: str) -> str:
        """A name that nobody has written to. The restored server has a new timeline, and would mix with an old one's files."""
        # The names Job may predate the first WAL upload under the current name.
        taken = {current, *self.archive_names()}
        return next(name for name in (f"{PRODUCTION}-{n}" for n in range(2, 1000)) if name not in taken)

    def schedules(self) -> None:
        """The backup schedules of the new volume beside those of the old one."""

        def groups(claim: str) -> list[str]:
            volume = self.c.need("pv", self.c.need("pvc", claim)["spec"]["volumeName"])
            labels = self.c.need("volumes.longhorn.io", volume["spec"]["csi"]["volumeHandle"], "longhorn-system")
            return sorted(
                k
                for k, v in labels["metadata"].get("labels", {}).items()
                if k.startswith("recurring-job") and v == "enabled"
            )

        new = groups(self.claim())
        if self.in_use() == self.lost:
            say(f"backup schedules of the new volume: {new}. Compare them with the storage repository")
            return
        old = groups(self.in_use())
        word = "the same" if old == new else "NOT THE SAME, bring them into line in the storage repository"
        say(f"backup schedules of the volumes, {word}: old {old}, new {new}")

    def rehearsal_body(self, image: str) -> dict:
        """Production's StatefulSet with another name: no archive, no Secret, no traffic, no claim yet."""
        spec = copy.deepcopy(self.production["spec"])
        pod = spec["template"]["spec"]
        container = self.server({"spec": spec})
        container["image"] = image
        container["env"] = [e for e in container["env"] if "valueFrom" not in e and not e["name"].startswith("AWS_")]
        # The last word counts for PostgreSQL.
        container["args"] = [a for a in container["args"] if not a.startswith("archive_")]
        container["args"] = [
            a for i, a in enumerate(container["args"]) if a != "-c" or container["args"][i + 1 : i + 2] != ["-c"]
        ]
        if container["args"][-1] == "-c":
            container["args"].pop()
        container["args"] += ["-c", "archive_mode=off", "-c", "archive_command=/bin/false"]
        pod["priorityClassName"] = "estate-batch"
        pod["automountServiceAccountToken"] = False
        (template,) = spec["volumeClaimTemplates"]
        return {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {"name": REHEARSAL, "namespace": NAMESPACE, "labels": REHEARSAL_LABELS},
            "spec": {
                "serviceName": REHEARSAL,
                "replicas": 0,
                "persistentVolumeClaimRetentionPolicy": KEEP,
                "selector": {"matchLabels": REHEARSAL_LABELS},
                "template": {"metadata": {"labels": REHEARSAL_LABELS}, "spec": pod},
                "volumeClaimTemplates": [
                    {
                        "metadata": {"name": template["metadata"]["name"]},
                        "spec": {
                            "accessModes": ["ReadWriteOnce"],
                            "storageClassName": REHEARSAL_CLASS,
                            "resources": template["spec"]["resources"],
                        },
                    }
                ],
            },
        }

    def start(self, image: str, back: bool, archive: str | None) -> None:
        if not IMAGE.fullmatch(image):
            raise Stop("nothing was changed: the image is named by its digest")
        self.safe({self.claim()} if back else None)
        if back and (archive is None or self.asked is None or self.rehearsal):
            raise Stop("nothing was changed: --return needs --ordinal and --archive, and there is none in a rehearsal")
        self.kept(back, stopped=back)
        if self.rehearsal:
            archive = None
            wanted = self.rehearsal_body(image)
            if self.c.get("statefulset", REHEARSAL) is None:
                self.c.create(wanted)
            found = self.c.need("statefulset", REHEARSAL)
            pod, asked = found["spec"]["template"], wanted["spec"]["template"]
            extra = [k for k in ("initContainers", "serviceAccountName", "hostNetwork") if pod["spec"].get(k)]
            if (
                not holds(found["spec"], wanted["spec"])
                or pod["metadata"]["labels"] != asked["metadata"]["labels"]
                or extra
            ):
                raise Stop(
                    f"nothing was changed: {REHEARSAL} is there and is not the isolated one that this script makes"
                )
        statefulset = self.at_zero()
        server = self.server(statefulset)
        if server["image"] != image:
            raise Stop(f"nothing was changed: {self.name} has the image {server['image']}")
        same = [{"op": "test", "path": "/metadata/uid", "value": statefulset["metadata"]["uid"]}]
        same.append({"op": "test", "path": "/spec/replicas", "value": 0})
        if not self.rehearsal:
            if self.c.need("cronjob", BASE_BACKUP)["spec"].get("suspend") is not True:
                raise Stop(f"nothing was changed: {BASE_BACKUP} is not suspended, and it would copy the old volume")
            place = statefulset["spec"]["template"]["spec"]["containers"].index(server)
            index, match = self.archive_command(server)
            if not back:
                archive = self.next_archive(match[2])
            path = f"/spec/template/spec/containers/{place}/args/{index}"
            same.append({"op": "test", "path": path, "value": server["args"][index]})
            same.append({"op": "replace", "path": path, "value": f"{match[1]}{archive}{match[3]}"})
            say(f"the database will write its log under the name {archive}, until now {match[2]}")
        self.no_sync()
        self.c.patch(
            "statefulset", self.name, [*same, {"op": "add", "path": "/spec/ordinals", "value": {"start": self.ordinal}}]
        )
        now = self.at_zero()
        if self.first(now) != self.ordinal:
            raise Stop(f"{self.name} is at 0 and does not begin at {self.ordinal}")
        begin = time.monotonic()
        self.c.patch(
            "statefulset",
            self.name,
            [
                {"op": "test", "path": "/metadata/uid", "value": statefulset["metadata"]["uid"]},
                {"op": "test", "path": "/spec/ordinals/start", "value": self.ordinal},
                {"op": "test", "path": "/spec/replicas", "value": 0},
                {"op": "replace", "path": "/spec/replicas", "value": 1},
            ],
        )
        pod = f"{self.name}-{self.ordinal}"

        def ready() -> str:
            pods = self.pods(self.name)
            wrong = [p["metadata"]["name"] for p in pods if p["metadata"]["name"] != pod]
            if wrong:
                raise failed(f"a pod with another number is there: {', '.join(wrong)}")
            if not pods:
                return f"{pod} is not there yet"
            for container in (pods[0].get("status") or {}).get("containerStatuses") or []:
                now = container.get("state") or {}
                down = "terminated" in now or (now.get("waiting") or {}).get("reason") == "CrashLoopBackOff"
                if container.get("restartCount", 0) + down >= 2:
                    tail = self.c._run(["-n", NAMESPACE, "logs", pod, "-c", "postgres", "--tail=25"])
                    raise failed(f"the server has ended twice. Its last lines:\n{tail}")
            conditions = (pods[0].get("status") or {}).get("conditions") or []
            good = any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)
            return "" if good else self.state(pods[0]) + ", not ready"

        self.c.wait(f"{pod} is ready", 1800, ready)
        say(f"{pod} is ready after {time.monotonic() - begin:.0f} s")
        self.examine(pod, image, archive)
        self.unchanged()

    def examine(self, pod: str, image: str, archive: str | None) -> None:
        """What runs now: the pod, its claim, the server's own answers and the three logins."""
        body = self.c.need("pod", pod)
        names = [(v.get("persistentVolumeClaim") or {}).get("claimName") for v in body["spec"]["volumes"]]
        if self.claim() not in names or self.server({"spec": {"template": {"spec": body["spec"]}}})["image"] != image:
            raise Stop(f"{pod} has another claim or another image")
        for other in self.c.get("pods")["items"]:
            used = {(v.get("persistentVolumeClaim") or {}).get("claimName") for v in other["spec"].get("volumes") or []}
            alive = (other.get("status") or {}).get("phase") in ("Pending", "Running")
            if not self.rehearsal and alive and used & (set(self.before) - {self.claim()}):
                raise Stop(f"{other['metadata']['name']} still uses an old volume of the database")
        row = self.c.psql(
            pod,
            "SELECT json_build_object('server', current_setting('server_version'), 'timescaledb', (SELECT extversion FROM"
            " pg_extension WHERE extname = 'timescaledb'), 'newest_migration', (SELECT max(seq) FROM schema_migrations WHERE"
            " source = 'db/migrations'), 'newest_climate_row', (SELECT max(ts) FROM climate), 'in_recovery',"
            " pg_is_in_recovery(), 'archive_mode', current_setting('archive_mode'), 'archive_command',"
            " current_setting('archive_command'), 'timeline', substr(pg_walfile_name(pg_current_wal_lsn()), 1, 8),"
            " 'timeline_files', (SELECT json_agg(f ORDER BY f) FROM pg_ls_dir('pg_wal') f WHERE f LIKE '%.history'))",
        )
        says = json.loads(row)
        say(f"the database says: {json.dumps(says)}")
        command = says["archive_command"]
        if says["in_recovery"] or not says["newest_climate_row"]:
            raise Stop("the database is still a recovery, or it has no readings")
        # With archive_mode off the server reports its command as "(disabled)", whatever was set.
        if archive is None and (says["archive_mode"] != "off" or command not in ("(disabled)", "/bin/false")):
            raise Stop("the rehearsal's server could write to an archive")
        if archive and (says["archive_mode"] != "on" or f" {archive} %p" not in command):
            raise Stop(f"the database does not write its log under {archive}")
        for name, function in ATTEST.items():
            if self.c.psql(pod, f"SELECT public.{function}()", f"verdify_{name}_runtime_login") != "t":
                raise Stop(f"the login of {name} is refused")
        say("logged in as " + " ".join(ATTEST))

    def running(self) -> tuple[int, str]:
        """The number and the archive name of the database that runs."""
        statefulset = self.c.need("statefulset", PRODUCTION)
        first = self.first(statefulset)
        pods = [p["metadata"]["name"] for p in self.pods(PRODUCTION)]
        if statefulset["spec"]["replicas"] != 1 or pods != [f"{PRODUCTION}-{first}"]:
            raise Stop(f"nothing was changed: the database does not run ({', '.join(pods) or 'no pod'})")
        (archive,) = [m[2] for arg in self.server(statefulset)["args"] if (m := ARCHIVE_ARG.match(arg))]
        return first, archive

    def writers(self) -> None:
        """Also the way out of a `stop` that ended early. It needs a database that runs and no sync, and nothing else: the
        services must not stay away for a volume that is not in use. The claims are looked at afterwards."""
        self.no_sync()
        first, _ = self.running()
        self.c.psql(f"{PRODUCTION}-{first}", "SELECT 1")
        for name, count in WRITERS.items():
            self.scale("deployment", name, count)
        for name in CRONJOBS:
            if name != BASE_BACKUP:
                self.c.patch("cronjob", name, [{"op": "add", "path": "/spec/suspend", "value": False}])

        def ready() -> str:
            has = {n: (self.c.need("deployment", n).get("status") or {}).get("readyReplicas", 0) for n in WRITERS}
            return ", ".join(f"{n} {has[n]} of {count}" for n, count in WRITERS.items() if has[n] != count)

        self.c.wait("the services are ready", 600, ready)
        say(f"the services run. {BASE_BACKUP} stays suspended until Git and the cluster name the claim in use")
        if fault := self.loses(self.production):
            say(f"REPAIR THIS AFTERWARDS: {fault}")
        try:
            self.fit(set())
        except Stop as exc:
            say(f"REPAIR THIS AFTERWARDS: the claims cannot be read: {exc}")

    def git(self, checkout: Path) -> None:
        """Writes into the files of a checkout what runs now. It commits nothing."""
        first, archive = self.running()
        claim = f"db-data-{PRODUCTION}-{first}"
        k8s, held = checkout / "deploy/k8s", self.in_git(checkout)
        if self.lost == claim:
            raise Stop(f"nothing was changed: the database runs on {claim}")
        if self.lost in held:
            self.is_lost(checkout)
        self.not_replaced(checkout)

        def change(name: str, *pairs: tuple[str, str]) -> None:
            text = (k8s / name).read_text()
            for pattern, new in pairs:
                text, count = re.subn(pattern, new, text, flags=re.M)
                if count != 1:
                    raise Stop(
                        f"{name}: {pattern!r} is there {count} times. The files are changed in part: git restore"
                    )
            (k8s / name).write_text(text)

        backup, drill = (
            "components/db-backup/base-backup-cronjob.yaml",
            "components/db-pitr-drill/pitr-drill-cronjob.yaml",
        )
        server = (r"(- name: ARCHIVE_SERVER_NAME\n\s+value: )verdify-db(?:-\d+)?$", rf"\g<1>{archive}")
        change(
            "base/db-statefulset.yaml",
            (r"^(  replicas: 1\n)(?:  ordinals:\n    start: \d+\n)?", rf"\g<1>  ordinals:\n    start: {first}\n"),
            (r"^(\s+- archive_command=barman-cloud-wal-archive .* )verdify-db(?:-\d+)?( %p)$", rf"\g<1>{archive}\g<2>"),
        )
        change(backup, (rf"(claimName: )db-data-{PRODUCTION}-\d+$", rf"\g<1>{claim}"), server)
        change(drill, server)
        change("components/db-backup/artifact-observer.yaml", server)
        lines = r"^((?:  - db-data(?:-\d+)?-protected-pvc\.yaml\n)+)"
        # Every claim of the database that has a volume, so also that of a copy that was not used.
        for held_by, was in sorted(self.before.items()):
            if held_by == self.lost or REHEARSAL in held_by or was[1] is None:
                continue
            if held_by in held:
                file, volume = held[held_by]
                if volume != was[1]:  # the StatefulSet made this claim anew after its volume was lost
                    change(f"overlays/prod/{file.name}", (rf"^(  volumeName: ){re.escape(volume)}$", rf"\g<1>{was[1]}"))
                continue
            body = self.claim_body_for_git(held_by, was[1], self.c.need("pvc", held_by))
            name = f"db-data-{held_by.rsplit('-', 1)[1]}-protected-pvc.yaml"
            head = "# A claim of the database since a recovery (docs/runbooks/db-backup-pair-restore.md). Production data, never a\n"
            (checkout / PROD_OVERLAY / name).write_text(
                head
                + "# target of a prune or a rollback, like the claims before it.\n"
                + yaml.safe_dump(body, sort_keys=False)
            )
            change("overlays/prod/kustomization.yaml", (lines, rf"\g<1>  - {name}\n"))
        if self.lost in held:  # last: the new claim's line stands beside this one
            file = held[self.lost][0]
            change("overlays/prod/kustomization.yaml", (rf"^  - {re.escape(file.name)}\n", ""))
            file.unlink()
            say(f"{self.lost} is out of Git. If its object is still there, remove it before the sync")
        say(f"{checkout} says now: number {first}, {claim}, archive {archive}. Look at it with git diff")

    @staticmethod
    def claim_body_for_git(claim: str, volume: str, source: dict) -> dict:
        spec = {key: source["spec"][key] for key in ("accessModes", "resources", "storageClassName", "volumeMode")}
        metadata = {"name": claim, "namespace": NAMESPACE, "annotations": dict(PROTECTED)}
        return {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": metadata,
            "spec": {**spec, "volumeName": volume},
        }

    def render(self, checkout: Path) -> None:
        """The checkout's render against what runs, before a sync applies it."""
        first, archive = self.running()
        done = subprocess.run(
            ["kustomize", "build", str(checkout / "deploy/k8s/overlays/prod")],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            raise Stop("kustomize: " + done.stderr.strip()[-400:])
        objects = {(o["kind"], o["metadata"]["name"]): o for o in yaml.safe_load_all(done.stdout) if o}
        statefulset, live = objects["StatefulSet", PRODUCTION], self.c.need("statefulset", PRODUCTION)
        claim = f"db-data-{PRODUCTION}-{first}"
        wrong = []
        if self.first(statefulset) != first or statefulset["spec"].get("replicas") != 1:
            wrong.append(f"the StatefulSet does not begin at {first}")
        if statefulset["spec"].get("persistentVolumeClaimRetentionPolicy", KEEP) != KEEP:
            wrong.append("the StatefulSet would not keep its claims")
        if self.server(statefulset)["image"] != self.server(live)["image"]:
            wrong.append("the database would get another image")
        if self.server(statefulset)["args"] != self.server(live)["args"]:
            wrong.append("the database would get other arguments")
        for name, was in self.before.items():
            if REHEARSAL in name or name == self.lost or was[1] is None:
                continue
            held = objects.get(("PersistentVolumeClaim", name))
            options = ((held or {}).get("metadata") or {}).get("annotations") or {}
            if not held or held["spec"].get("volumeName") != was[1] or PROTECTED.items() - options.items():
                wrong.append(f"the claim {name} is not in Git with its volume and its protection")
        if ("PersistentVolumeClaim", self.lost) in objects:
            wrong.append(f"the lost claim {self.lost} is still in Git, and the sync would wait for it")
        wrong += self.backup_reads(objects["CronJob", BASE_BACKUP], claim, archive)
        wrong += self.archive_of(objects["CronJob", DRILL], archive)
        if wrong:
            raise Stop("DO NOT SYNC: " + "; ".join(wrong))
        say(f"the render says what runs: number {first}, {claim}, archive {archive}")

    @staticmethod
    def archive_of(cronjob: dict, archive: str) -> list[str]:
        (container,) = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
        value = {e["name"]: e.get("value") for e in container["env"]}.get("ARCHIVE_SERVER_NAME")
        return [] if value == archive else [f"{cronjob['metadata']['name']} has the archive name {value}"]

    def backup_reads(self, cronjob: dict, claim: str, archive: str) -> list[str]:
        volumes = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"]
        claims = [v["persistentVolumeClaim"]["claimName"] for v in volumes if "persistentVolumeClaim" in v]
        wrong = [] if claims == [claim] else [f"{BASE_BACKUP} would copy {', '.join(claims)}"]
        return wrong + self.archive_of(cronjob, archive)

    def after(self) -> None:
        self.safe()
        first, archive = self.running()
        wrong = self.backup_reads(self.c.need("cronjob", BASE_BACKUP), f"db-data-{PRODUCTION}-{first}", archive)
        if wrong:
            raise Stop("nothing was changed: " + "; ".join(wrong))
        self.c.patch("cronjob", BASE_BACKUP, [{"op": "add", "path": "/spec/suspend", "value": False}])
        spec = copy.deepcopy(self.c.need("cronjob", BASE_BACKUP)["spec"]["jobTemplate"]["spec"])
        name = f"{BASE_BACKUP}-recovery-{first}-{int(time.time()) % 100000}"
        labels = spec["template"]["metadata"]["labels"]
        metadata = {"name": name, "namespace": NAMESPACE, "labels": labels}
        self.c.create({"apiVersion": "batch/v1", "kind": "Job", "metadata": metadata, "spec": spec})
        say(
            f"{name} makes the first base backup under {archive}. No recovery reaches a time after the switch before it ends"
        )
        self.ended(name, 7200)
        self.unchanged()
        say("the base backup is there")

    def end(self) -> None:
        """The rehearsal's server to 0. Its StatefulSet, claim, volume and Jobs stay."""
        self.safe()
        self.scale("statefulset", REHEARSAL, 0)
        self.c.wait("the rehearsal's pod goes", 600, lambda: self.states(REHEARSAL))
        self.unchanged()
        volume = self.c.need("pvc", self.claim())["spec"].get("volumeName")
        say(f"STAYS: statefulset/{REHEARSAL} at 0, pvc/{self.claim()}, pv/{volume}. Removing them is a step of its own")


STEPS = {
    "live": ("check", "copy", "stop", "start", "writers", "git", "render", "after"),
    "rehearsal": ("check", "copy", "start", "end"),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=sorted({*STEPS["live"], *STEPS["rehearsal"]}))
    parser.add_argument("--rehearsal", action="store_true", help="on a StatefulSet and a claim of its own")
    parser.add_argument("--ordinal", type=int, help="the number of the new pod (default: the next one)")
    parser.add_argument("--lost-claim", help="go on without this claim: it is gone or Lost, and so is its volume")
    parser.add_argument("--target", help="copy, stop, start: the moment of the copy, ISO 8601 with an offset")
    parser.add_argument("--from-archive", help="copy: the archive name to read (default: the drill's)")
    parser.add_argument(
        "--nightly", type=Path, help="copy: the file of render-backup-pair-restore-job.py, not --target"
    )
    parser.add_argument("--copy-job", help="stop, start: the Job that made the copy (default: that of --target)")
    parser.add_argument("--image", help="copy: the image that makes the copy; start: the image the database must have")
    parser.add_argument(
        "--return", dest="back", action="store_true", help="stop, start: to a claim that was in use before"
    )
    parser.add_argument("--archive", help="start --return: the archive name that belongs to that claim")
    parser.add_argument("--checkout", type=Path, help="git, render: the checkout")
    parser.add_argument("--kubectl", default="kubectl --context vallery")
    parser.add_argument("--poll", type=float, default=3.0, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.step not in STEPS["rehearsal" if args.rehearsal else "live"]:
        parser.error(f"{args.step} is no step of {'the rehearsal' if args.rehearsal else 'a recovery'}")
    needed = {
        "copy": [] if args.nightly else ["target"],
        "start": ["image"],
        "git": ["checkout"],
        "render": ["checkout"],
    }.get(args.step, [])
    if args.step in ("stop", "start") and not args.back and not args.copy_job:
        needed = [*needed, "target"]
    if any(getattr(args, name) is None for name in needed):
        parser.error(f"{args.step} needs --{' --'.join(needed)}")
    begin = time.monotonic()
    try:
        # After the switch the database's number is the new one; only `copy` and `check` look for the next.
        recovery = Recovery(
            Cluster(shlex.split(args.kubectl), args.poll), args.rehearsal, args.ordinal, args.lost_claim
        )
        recovery.job, recovery.target = args.copy_job or recovery.job, args.target
        extra = {
            "copy": lambda: (args.target, args.from_archive, args.image, args.nightly),
            "stop": lambda: (args.back,),
            "start": lambda: (args.image, args.back, args.archive),
            "git": lambda: (args.checkout,),
            "render": lambda: (args.checkout,),
        }.get(args.step, tuple)()
        getattr(recovery, args.step)(*extra)
    except (Stop, longhorn_room.NoRoom) as exc:
        say(f"STOPPED: {exc}")
        return 2
    say(f"{args.step}: {time.monotonic() - begin:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
