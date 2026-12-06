"""Render the full overlay so later patches cannot reintroduce host pinning."""

import subprocess

import pytest
import yaml


@pytest.fixture(scope="module")
def workloads():
    rendered = subprocess.check_output(["kustomize", "build", "deploy/k8s/overlays/prod"], text=True)
    return {(item["kind"], item["metadata"]["name"]): item for item in yaml.safe_load_all(rendered) if item}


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
        "requests": {"cpu": "1500m", "memory": "3584Mi"},
        "limits": {"memory": "6Gi"},
    }


def test_replicated_tiers_honor_taints(workloads):
    for name in ("verdify-api", "verdify-lab", "verdify-mcp", "verdify-traefik", "verdify-grafana-render-cache"):
        constraints = workloads["Deployment", name]["spec"]["template"]["spec"]["topologySpreadConstraints"]
        assert constraints and all(c["nodeTaintsPolicy"] == "Honor" for c in constraints)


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


def test_lab_origin_recreates_without_losing_publisher_attachment_cohort(workloads):
    origin = workloads["Deployment", "verdify-lab-cache-origin"]
    assert origin["spec"]["replicas"] == 1
    assert origin["spec"]["strategy"] == {"type": "Recreate"}
    claim = next(v for v in origin["spec"]["template"]["spec"]["volumes"] if v["name"] == "origin")
    assert claim["persistentVolumeClaim"] == {"claimName": "verdify-lab-site-cache", "readOnly": True}
    publisher = workloads["CronJob", "verdify-lab-publisher"]["spec"]["jobTemplate"]["spec"]["template"]
    for template in (origin["spec"]["template"], publisher):
        assert template["metadata"]["labels"]["verdify.ai/lab-cache-cohort"] == "portable-rwo"
        affinity = template["spec"]["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        assert affinity == [
            {
                "labelSelector": {"matchLabels": {"verdify.ai/lab-cache-cohort": "portable-rwo"}},
                "topologyKey": "kubernetes.io/hostname",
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
    assert writer["resources"]["requests"] == {"cpu": "1", "memory": "2496Mi", "ephemeral-storage": "2Gi"}
    mounts = {item["name"]: item["mountPath"] for item in writer["volumeMounts"]}
    assert mounts["public-transfer"] == "/transfer"
    volumes = {item["name"]: item for item in pod["volumes"]}
    assert volumes["public-transfer"]["emptyDir"] == {"sizeLimit": "2Gi"}
