from pathlib import Path

import yaml

from verdify_public.build_provenance import image_git_sha

REPO_ROOT = Path(__file__).resolve().parents[1]
SELECTED_DOCKERFILES = (
    "api/Dockerfile",
    "mcp/Dockerfile",
    "ingestor/Dockerfile",
)


def test_runtime_revision_prefers_valid_build_arg_then_uses_baked_receipt(tmp_path):
    receipt = tmp_path / "source-revision"
    receipt.write_text("b" * 40 + "\n")

    assert image_git_sha("a" * 40, receipt) == "a" * 40
    assert image_git_sha("unknown", receipt) == "b" * 40
    assert image_git_sha("", receipt) == "b" * 40

    receipt.write_text("ref: refs/heads/main\n")
    assert image_git_sha("unknown", receipt) == "unknown"
    assert image_git_sha("A" * 40, receipt) == "unknown"
    assert image_git_sha("unknown", tmp_path / "missing") == "unknown"


def test_managed_build_context_exposes_only_detached_head_metadata():
    dockerignore = (REPO_ROOT / ".dockerignore").read_text().splitlines()
    git_rules = [line for line in dockerignore if line in {".git", "!.git", ".git/*", "!.git/HEAD"}]
    assert git_rules == [".git", "!.git", ".git/*", "!.git/HEAD"]

    api_dockerfile = (REPO_ROOT / "api/Dockerfile").read_text()
    assert "COPY .git /tmp/verdify-git-metadata" in api_dockerfile
    assert "grep -Eq '^[0-9a-f]{40}$'" in api_dockerfile
    assert "COPY --from=source-metadata /out/source-revision /etc/verdify/source-revision" in api_dockerfile


def test_dockerfiles_do_not_override_managed_reserved_oci_labels():
    for relative in SELECTED_DOCKERFILES:
        dockerfile = (REPO_ROOT / relative).read_text()
        assert "org.opencontainers.image.revision=$GIT_SHA" not in dockerfile
        assert "org.opencontainers.image.created=$BUILD_TIME" not in dockerfile
        assert "org.opencontainers.image.source=" in dockerfile


def test_lab_publisher_leaves_build_time_to_the_build_script():
    # The lab publisher's file keeps revision=$GIT_SHA (it is not in
    # SELECTED_DOCKERFILES above), so the build time is the only label the
    # recipe must not write: the build script writes it from the real build.
    dockerfile = (REPO_ROOT / "scripts/Dockerfile.lab-publisher").read_text()
    assert "org.opencontainers.image.created" not in dockerfile
    assert "BUILD_TIME" not in dockerfile
    assert "org.opencontainers.image.revision=$GIT_SHA" in dockerfile

    # The reproducible-builds timestamp stands before the first RUN that
    # installs or runs Python, and stays an ARG so it never reaches the
    # running container.
    lines = dockerfile.splitlines()
    arg_lines = [i for i, line in enumerate(lines) if line.startswith("ARG SOURCE_DATE_EPOCH=")]
    assert len(arg_lines) == 1
    first_run = next(i for i, line in enumerate(lines) if line.startswith("RUN "))
    assert arg_lines[0] < first_run
    assert "ENV SOURCE_DATE_EPOCH" not in dockerfile


def test_runtime_images_carry_their_revision_and_run_as_the_deployed_user():
    for relative in SELECTED_DOCKERFILES:
        dockerfile = (REPO_ROOT / relative).read_text()
        assert "ENV VERDIFY_GIT_SHA=$GIT_SHA" in dockerfile
        manifest = REPO_ROOT / "deploy/k8s/base" / f"{relative.split('/')[0]}-deployment.yaml"
        deployment = next(d for d in yaml.safe_load_all(manifest.read_text()) if d and d["kind"] == "Deployment")
        user = deployment["spec"]["template"]["spec"]["securityContext"]["runAsUser"]
        # A different numeric user cannot open appuser's private home, where asyncpg looks for its SSL files.
        assert f"useradd -m -u {user} -s /usr/sbin/nologin appuser" in dockerfile
        assert "USER appuser" in dockerfile
