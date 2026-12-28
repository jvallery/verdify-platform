"""Render the full overlay so later patches cannot reintroduce host pinning."""

import pytest
from conftest import rendered_objects

from scripts.lab_cache_generation import MAX_TREE


@pytest.fixture(scope="module")
def workloads():
    return {(item["kind"], item["metadata"]["name"]): item for item in rendered_objects()}


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("StatefulSet", "verdify-db"),
        ("Deployment", "verdify-grafana"),
        ("Deployment", "verdify-hermes-iris"),
    ],
)
def test_retained_state_has_worker_pool_eligibility_without_hostname(workloads, kind, name):
    spec = workloads[kind, name]["spec"]["template"]["spec"]
    assert spec["nodeSelector"] == {
        "kubernetes.io/os": "linux",
        "agentfleet.vallery.net/control-plane": "false",
        "storage.vallery.net/longhorn-attach": "true",
    }
    assert "nodeAffinity" not in spec.get("affinity", {})


def test_database_runs_on_data_tier_priority_sized_to_use(workloads):
    spec = workloads["StatefulSet", "verdify-db"]["spec"]["template"]["spec"]
    assert spec["priorityClassName"] == "estate-production"  # vp#1546, D-328
    assert spec["tolerations"] == []
    postgres = next(c for c in spec["containers"] if c["name"] == "postgres")
    assert postgres["resources"] == {
        "requests": {"cpu": "1500m", "memory": "5120Mi"},
        "limits": {"memory": "6Gi"},
    }


def test_replicated_tiers_honor_taints(workloads):
    for name in ("verdify-api", "verdify-lab", "verdify-mcp", "verdify-traefik", "verdify-grafana-render-cache"):
        constraints = workloads["Deployment", name]["spec"]["template"]["spec"]["topologySpreadConstraints"]
        assert constraints and all(c["nodeTaintsPolicy"] == "Honor" for c in constraints)


def test_replicas_prefer_different_power_circuits(workloads):
    replicated = {
        name: item["spec"]
        for (kind, name), item in workloads.items()
        if kind == "Deployment" and item["spec"].get("replicas", 1) > 1
    }
    assert "verdify-lab-cache-origin" in replicated
    for name, spec in replicated.items():
        rules = spec["template"]["spec"]["topologySpreadConstraints"]
        assert [rule for rule in rules if rule["topologyKey"] == "vallery.net/power-circuit"] == [
            {
                "maxSkew": 1,
                "nodeTaintsPolicy": "Honor",
                "topologyKey": "vallery.net/power-circuit",
                "whenUnsatisfiable": "ScheduleAnyway",
                "matchLabelKeys": ["pod-template-hash"],
                "labelSelector": {"matchLabels": spec["selector"]["matchLabels"]},
            }
        ], name


def test_portability_keeps_singleton_storage_and_recreate_boundaries(workloads):
    db = workloads["StatefulSet", "verdify-db"]
    assert db["spec"]["replicas"] == 1
    assert db["spec"]["volumeClaimTemplates"][0]["apiVersion"] == "v1"
    assert db["spec"]["volumeClaimTemplates"][0]["kind"] == "PersistentVolumeClaim"
    assert db["spec"]["volumeClaimTemplates"][0]["metadata"]["name"] == "db-data"
    assert db["spec"]["volumeClaimTemplates"][0]["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert "ServerSideApply=true" in db["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    for name in ("verdify-grafana", "verdify-hermes-iris", "verdify-ingestor"):
        assert workloads["Deployment", name]["spec"]["replicas"] == 1
        assert workloads["Deployment", name]["spec"]["strategy"]["type"] == "Recreate"


def test_lab_writer_keeps_the_cache_claim_without_following_the_origin(workloads):
    """#1959: the publisher schedules wherever its request fits; nothing else mounts its RWO claim."""
    pod = workloads["CronJob", "verdify-lab-publisher"]["spec"]["jobTemplate"]["spec"]["template"]
    assert "verdify.ai/lab-cache-cohort" not in pod["metadata"]["labels"]
    assert "podAffinity" not in pod["spec"].get("affinity", {}) and "nodeSelector" not in pod["spec"]
    assert pod["spec"]["priorityClassName"] == "estate-batch"
    assert [v["persistentVolumeClaim"] for v in pod["spec"]["volumes"] if "persistentVolumeClaim" in v] == [
        {"claimName": "verdify-lab-site-cache"}
    ]
    for (kind, name), item in workloads.items():
        if kind in {"Deployment", "StatefulSet", "CronJob"} and name != "verdify-lab-publisher":
            assert "verdify-lab-site-cache" not in str(item), name


def test_lab_origin_serves_only_the_verified_public_generation(workloads):
    origin = workloads["Deployment", "verdify-lab-cache-origin"]["spec"]
    pod = origin["template"]["spec"]
    # #2098 (STD-HA-08): two origins on different nodes and Proxmox hosts, one disruption at a time.
    assert origin["replicas"] == 2
    anti = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert anti == [
        {
            "labelSelector": {"matchLabels": {"app.kubernetes.io/component": "lab-cache-origin"}},
            "topologyKey": "kubernetes.io/hostname",
        }
    ]
    spread = {t["topologyKey"]: t for t in pod["topologySpreadConstraints"]}
    for key in ("kubernetes.io/hostname", "topology.vallery.net/proxmox-host"):
        assert spread[key]["whenUnsatisfiable"] == "DoNotSchedule"
        assert spread[key]["labelSelector"] == {"matchLabels": {"app.kubernetes.io/component": "lab-cache-origin"}}
    budget = workloads["PodDisruptionBudget", "verdify-lab-cache-origin"]["spec"]
    assert budget["maxUnavailable"] == 1 and budget["unhealthyPodEvictionPolicy"] == "AlwaysAllow"
    assert budget["selector"] == {"matchLabels": {"app.kubernetes.io/component": "lab-cache-origin"}}
    # A serving pod reads manifest, files and receipt from one origin while the two may differ briefly.
    assert workloads["Service", "verdify-lab-cache-origin"]["spec"]["sessionAffinity"] == "ClientIP"
    # A replacement fills its own cache before the old origin goes; the serving pods keep their last tree.
    assert origin["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}}
    assert "verdify.ai/lab-cache-cohort" not in origin["template"]["metadata"]["labels"]
    assert "podAffinity" not in pod.get("affinity", {}) and "nodeSelector" not in pod
    assert pod["automountServiceAccountToken"] is False
    assert all("persistentVolumeClaim" not in volume for volume in pod["volumes"])
    volumes = {v["name"]: v for v in pod["volumes"]}
    # A refresh can hold the current and previous trees, the archive and the unpacked candidate.
    cache_mib = 6656
    assert cache_mib * 1024**2 >= 4 * MAX_TREE
    cache_size = f"{cache_mib}Mi"
    assert volumes["origin"]["emptyDir"] == {"sizeLimit": cache_size}
    containers = {c["name"]: c for c in pod["containers"]}
    nginx, reader = containers["origin"], containers["refresh-public-generation"]
    assert reader["command"] == [
        "python3",
        "/app/scripts/lab-public-transfer.py",
        "receive",
        "--root",
        "/origin/private",
    ]
    publisher = workloads["CronJob", "verdify-lab-publisher"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert reader["image"] == publisher["containers"][0]["image"] and "@sha256:" in reader["image"]
    assert reader["envFrom"] == [{"configMapRef": {"name": "verdify-lab-public-store"}}]
    keys = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in reader["env"] if "valueFrom" in e}
    assert keys == {
        k: {"name": "verdify-lab-public-reader", "key": k} for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
    }
    assert reader["securityContext"]["readOnlyRootFilesystem"] is True
    assert reader["resources"]["requests"] == {"cpu": "100m", "memory": "128Mi", "ephemeral-storage": cache_size}
    assert reader["resources"]["limits"]["ephemeral-storage"] == cache_size
    # nginx gets no store setting or credential and reads the cache read-only.
    assert not nginx.get("env") and not nginx.get("envFrom")
    assert nginx["readinessProbe"]["httpGet"]["path"] == "/manifest.json"
    mounts = {m["name"]: m for m in nginx["volumeMounts"]}
    assert mounts["origin"] == {"name": "origin", "mountPath": "/origin", "readOnly": True}
    config = workloads["ConfigMap", "verdify-lab-cache-origin-config"]["data"][mounts["config"]["subPath"]]
    assert "alias /origin/private/current/manifest.json;" in config
    assert "alias /origin/private/current/publication-status.json;" in config
    assert "alias /origin/private/current/public/;" in config
    assert config.count("alias ") == 3 and "location / { return 404; }" in config
    net = workloads["NetworkPolicy", "verdify-lab-cache-origin"]["spec"]
    assert net["ingress"] == [
        {
            "from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/component": "lab-site"}}}],
            "ports": [{"port": 8080, "protocol": "TCP"}],
        }
    ]
    # Only DNS here; the store owner's policy adds the one route to the object store.
    assert net["egress"] == [
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                }
            ],
            "ports": [{"port": 53, "protocol": "UDP"}, {"port": 53, "protocol": "TCP"}],
        }
    ]


def test_lab_publisher_uploads_the_public_generation_with_its_own_key(workloads):
    """#1959: the publisher writes one publication.tar to the separate public-generation bucket."""
    cron = workloads["CronJob", "verdify-lab-publisher"]["spec"]
    pod = cron["jobTemplate"]["spec"]["template"]["spec"]
    assert cron["concurrencyPolicy"] == "Forbid"
    assert pod["priorityClassName"] == "estate-batch"
    writer = pod["containers"][0]
    assert "@sha256:" in writer["image"]
    env = {item["name"]: item for item in writer["env"]}
    for key in ("LAB_PUBLIC_BUCKET", "LAB_PUBLIC_S3_ENDPOINT_URL"):
        assert env[key]["valueFrom"]["configMapKeyRef"] == {"name": "verdify-lab-public-store", "key": key}
    assert env["LAB_PUBLIC_SCRATCH"]["value"] == "/transfer"
    # Writes use the publisher's existing key; the origin's read-only key never reaches the writer.
    assert writer["envFrom"][-1] == {"secretRef": {"name": "verdify-lab-publisher-s3"}}
    assert "verdify-lab-public-reader" not in str(writer)
    assert writer["resources"]["requests"] == {"cpu": "500m", "memory": "768Mi", "ephemeral-storage": "2Gi"}
    mounts = {item["name"]: item["mountPath"] for item in writer["volumeMounts"]}
    assert mounts["public-transfer"] == "/transfer"
    volumes = {item["name"]: item for item in pod["volumes"]}
    assert volumes["public-transfer"]["emptyDir"] == {"sizeLimit": "2Gi"}


def test_dump_runs_even_on_spring_clock_change(workloads):
    spec = workloads["CronJob", "verdify-db-backup"]["spec"]
    assert spec["schedule"] == "17 2 * * *"
    assert spec["timeZone"] == "Etc/UTC"
