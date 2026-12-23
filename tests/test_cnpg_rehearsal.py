"""The ended CloudNativePG rehearsal: its image source stays pinned and no overlay deploys it (#396)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_operand_restores_required_vector_version_from_verified_source():
    source = (ROOT / "deploy/k8s/cnpg/image/Dockerfile").read_text()
    assert "ARG PGVECTOR_VERSION=0.8.1" in source
    assert "sha256sum -c -" in source
    assert "standard-bookworm@sha256:" in source


def test_retired_rehearsal_has_no_active_deployment_source():
    assert not (ROOT / "deploy/k8s/cnpg/rehearsal").exists()
    for path in (ROOT / "deploy/k8s").rglob("kustomization.yaml"):
        assert "cnpg/rehearsal" not in path.read_text(), path
