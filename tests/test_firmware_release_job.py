"""The signed path makes Jobs only for reviewed sources, and a flash Job only behind the preflight.

Every test runs the real script in a complete folder: a clone of a small repository that stands in for GitHub, the real
preflight, a last-good rollback file, and a stub kubectl that answers every read well and records what is created.
Then exactly one thing is wrong. No cluster, database or device is touched.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT = Path("deploy/k8s/components/firmware-builder")
WAY_BACK_LIST = COMPONENT / "way-back-releases.json"
URL = "https://github.com/jvallery/verdify-platform.git"
MANIFEST = "b" * 64
REASON = "The running release cannot hold heat; going back"
IMAGE = b"offline test image; never an ESP32 image"

KUBECTL = r"""#!/usr/bin/env bash
printf '%s\n' "$*" | head -1 >> "$STUB_DIR/calls"
[[ "$1 $2" == "--context vallery" ]] || exit 9
q="${@: -1}"
case " $* " in
  *" get cronjob "*) cat "$STUB_DIR/$(sed 's/.* get cronjob \([a-z-]*\) .*/\1/' <<<"$*").json"; exit ;;
  *" create -f - "*) cat > "$STUB_DIR/created.json"; exit ;;
  *" exec "*) ;;
  *) exit 9 ;;
esac
[[ -z "${STUB_DB_DOWN:-}" ]] || exit 1
case "$q" in
  *"FROM alert_log WHERE disposition"*) echo "${STUB_ALERTS:-0}" ;;
  *"FROM climate WHERE"*) echo "${STUB_CLIMATE_AGE:-30}" ;;
  *"preflight:law-heartbeat"*) echo 30 ;;
  *"preflight:law-dr"*) echo none ;;
  *"preflight:source-of-outdoor"*) echo station ;;
  *"weather_forecast"*) echo 70 ;;
  *"INSERT INTO alert_log"*) printf '%s\n' "$q" >> "$STUB_DIR/audit" ;;
esac
"""


def git(cwd, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True, env=clean_env()
    ).stdout.strip()


def clean_env():
    drop = ("GIT_", "DB_", "PG", "VERDIFY_", "ALLOW_FIRMWARE", "FIRMWARE_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    return {**env, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


class Folder:
    """The operator's clone, its GitHub and its cluster."""

    def __init__(self, tmp):
        self.github, self.clone, self.stub = tmp / "github", tmp / "clone", tmp / "stub"
        for name in (
            "scripts/firmware-release-job.py",
            "scripts/firmware-deploy-preflight.sh",
            "scripts/lib/psql-verdify.sh",
            "verdify_schemas/climate_law.yaml",
        ):
            (self.github / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO_ROOT / name, self.github / name)
        git(tmp, "init", "-q", "-b", "main", str(self.github))
        self.on_main = self.commit("reviewed")
        # Two commits that never reached main.
        git(self.github, "checkout", "-q", "-b", "side")
        self.way_back, self.unlisted = self.commit("way back"), self.commit("unlisted")
        git(self.github, "checkout", "-q", "main")
        self.write_list(self.github, self.way_back)
        self.commit("list the way back")
        git(tmp, "clone", "-q", str(self.github), str(self.clone))
        git(self.clone, "remote", "set-url", "origin", URL)
        self.github_answers(True)

        artifacts = self.clone / "firmware/artifacts"
        artifacts.mkdir(parents=True)
        self.last_good = artifacts / "last-good.ota.bin"
        self.last_good.write_bytes(IMAGE)
        (artifacts / "last-good.sha256").write_text(hashlib.sha256(IMAGE).hexdigest() + "\n")

        (self.stub / "bin").mkdir(parents=True)
        (self.stub / "bin/kubectl").write_text(KUBECTL)
        (self.stub / "bin/kubectl").chmod(0o755)
        for part in ("builder", "flasher"):
            docs = yaml.safe_load_all((REPO_ROOT / COMPONENT / f"firmware-{part}.yaml").read_text())
            job = next(d for d in docs if d["kind"] == "CronJob")
            (self.stub / f"verdify-firmware-{part}.json").write_text(json.dumps(job))

    def commit(self, message):
        git(self.github, "add", "-A")
        git(self.github, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.github, "rev-parse", "HEAD")

    @staticmethod
    def write_list(root, revision):
        (root / COMPONENT).mkdir(parents=True, exist_ok=True)
        entry = {"source_revision": revision, "manifest_sha256": MANIFEST}
        (root / WAY_BACK_LIST).write_text(json.dumps({"releases": [entry]}))

    def github_answers(self, yes, url=URL):
        config = self.clone / ".git/config"
        text = config.read_text().split("[url ")[0]
        config.write_text(text + f'[url "{self.github if yes else self.github / "gone"}"]\n\tinsteadOf = {url}\n')

    def run(self, action, revision, *extra, manifest=MANIFEST, **env):
        expected = [] if action == "build" else ["--expected", manifest]
        return subprocess.run(
            ["python3", "scripts/firmware-release-job.py", action, "--revision", revision, *expected]
            + ["--name", "fixture-job", *extra],
            cwd=self.clone,
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **clean_env(),
                "PATH": f"{self.stub / 'bin'}:{os.environ['PATH']}",
                "HOME": str(self.stub),
                "STUB_DIR": str(self.stub),
                "FIRMWARE_OTA_FREEZE_OVERRIDE_LOG": str(self.stub / "override.log"),
                **env,
            },
        )

    def created(self):
        path = self.stub / "created.json"
        return json.loads(path.read_text()) if path.exists() else None


@pytest.fixture
def folder(tmp_path):
    return Folder(tmp_path)


def assert_refused(folder, result, message):
    assert result.returncode == 64, result.stdout + result.stderr
    assert message in result.stderr
    assert folder.created() is None


def test_a_flash_of_main_passes_the_preflight_and_is_created(folder):
    result = folder.run("flash", folder.on_main, "--submit")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "✓ Last-good rollback artifact present" in result.stdout
    job = folder.created()
    assert job["metadata"]["annotations"]["verdify.io/firmware-source"] == folder.on_main
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["args"] == ["flash"]
    assert {"name": "SOURCE_CHECKED", "value": folder.on_main} in container["env"]


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"STUB_ALERTS": "1"}, "1 unresolved critical/legacy-high alert(s)"),
        ({"STUB_CLIMATE_AGE": "301"}, "Climate telemetry stale or missing (301s)"),
        ({"STUB_DB_DOWN": "1"}, "the flash preflight refused"),
    ],
)
def test_submit_is_refused_when_one_reading_is_wrong(folder, env, message):
    result = folder.run("flash", folder.on_main, "--submit", **env)
    assert_refused(folder, result, message)
    assert "the flash preflight refused" in result.stderr


@pytest.mark.parametrize("fault", ["missing", "changed", "unrecorded"])
def test_submit_is_refused_without_a_proven_rollback_file(folder, fault):
    if fault == "missing":
        folder.last_good.unlink()
    elif fault == "changed":
        folder.last_good.write_bytes(IMAGE + b"x")
    else:
        folder.last_good.with_name("last-good.sha256").unlink()
    message = {"missing": "No last-good rollback", "changed": "SHA-256 mismatch", "unrecorded": "No recorded SHA-256"}
    assert_refused(folder, folder.run("flash", folder.on_main, "--submit"), message[fault])


def test_the_way_back_goes_out_during_a_critical_alert_with_the_written_override(folder):
    """The alert can be the reason to go back. Only the preflight's own override opens it, and it is recorded."""
    alert = {"STUB_ALERTS": "1", "STUB_CLIMATE_AGE": "999"}
    assert_refused(folder, folder.run("flash", folder.way_back, "--submit", **alert), "unresolved critical")
    alert["ALLOW_FIRMWARE_DEPLOY_GUARD_OVERRIDE"] = "1"
    unwritten = folder.run("flash", folder.way_back, "--submit", **alert)
    assert_refused(folder, unwritten, "FIRMWARE_DEPLOY_OVERRIDE_REASON is required")
    result = folder.run("flash", folder.way_back, "--submit", FIRMWARE_DEPLOY_OVERRIDE_REASON=REASON, **alert)
    assert result.returncode == 0, result.stdout + result.stderr
    assert folder.created()["metadata"]["annotations"]["verdify.io/firmware-source"] == folder.way_back
    assert REASON in (folder.stub / "audit").read_text()
    # A read-only session, the library's default, would lose the record.
    assert "default_transaction_read_only" not in (folder.stub / "calls").read_text()


def test_the_preflight_reads_production_whatever_the_shell_names(folder):
    elsewhere = {"VERDIFY_DB_BACKEND": "dsn", "VERDIFY_KUBECTL": "true", "VERDIFY_PSQL_MODE": "direct"}
    assert_refused(
        folder, folder.run("flash", folder.on_main, "--submit", STUB_ALERTS="1", **elsewhere), "1 unresolved"
    )


@pytest.mark.parametrize("submit", [[], ["--submit"]], ids=["print", "submit"])
@pytest.mark.parametrize("action", ["build", "flash"])
def test_a_commit_outside_main_is_refused(folder, action, submit):
    result = folder.run(action, folder.unlisted, *submit)
    assert_refused(folder, result, "is not on main")
    assert result.stdout == ""


@pytest.mark.parametrize("action", ["verify", "flash", "inspect", "pin"])
@pytest.mark.parametrize("field", ["ESP32_API_KEY", "ESP32_API_KEY_NEXT"])
def test_the_api_key_field_is_refused_outside_a_build(folder, action, field):
    result = folder.run(action, folder.on_main, "--api-key", field, "--submit")
    assert result.returncode == 64 and "--api-key is for a build only" in result.stderr
    assert folder.created() is None and not (folder.stub / "calls").exists()


def test_a_staged_build_is_created_and_an_unknown_field_is_not(folder):
    for field in ("", "ANOTHER_FIELD"):
        refused = folder.run("build", folder.on_main, "--api-key", field, "--submit")
        assert refused.returncode == 64 and "takes the name of a field" in refused.stderr
        assert "ANOTHER_FIELD" not in refused.stdout + refused.stderr
        assert folder.created() is None
    assert folder.run("build", folder.on_main, "--api-key", "ESP32_API_KEY_NEXT", "--submit").returncode == 0
    assert folder.created()["metadata"]["annotations"]["verdify.io/api-secret-key"] == "ESP32_API_KEY_NEXT"


def test_the_way_back_is_never_built(folder):
    """Not even when the caller names the listed manifest."""
    for extra in ([], ["--expected", MANIFEST]):
        assert_refused(folder, folder.run("build", folder.way_back, "--submit", *extra), "is not on main")


def test_the_way_back_needs_its_own_manifest(folder):
    result = folder.run("flash", folder.way_back, "--submit", manifest="c" * 64)
    assert_refused(folder, result, "does not name it with this manifest")


def test_a_list_that_is_not_on_main_counts_for_nothing(folder):
    folder.write_list(folder.clone, folder.unlisted)
    assert_refused(folder, folder.run("flash", folder.unlisted, "--submit"), "is not on main")


def test_a_commit_merged_a_moment_ago_is_fetched(folder):
    merged = folder.commit("merged after the clone")
    assert folder.run("build", merged, "--submit").returncode == 0
    assert folder.created()["metadata"]["annotations"]["verdify.io/firmware-source"] == merged


@pytest.mark.parametrize("source", ["on_main", "way_back"])
def test_without_github_the_last_fetched_main_decides(folder, source):
    folder.github_answers(False)
    result = folder.run("flash", getattr(folder, source), "--submit")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "GitHub does not answer" in result.stderr
    assert folder.created()


def test_without_github_an_unknown_commit_stays_refused(folder):
    merged = folder.commit("merged after the clone")
    folder.github_answers(False)
    for revision in (merged, folder.unlisted):
        assert_refused(folder, folder.run("flash", revision, "--submit"), "GitHub does not answer")


def test_a_clone_of_another_repository_proves_nothing(folder):
    git(folder.clone, "remote", "set-url", "origin", str(folder.github))
    assert_refused(folder, folder.run("flash", folder.on_main, "--submit"), "main cannot be checked")


@pytest.mark.parametrize("url", ["git@github.com:jvallery/verdify-platform.git", URL.removesuffix(".git")])
def test_the_other_addresses_of_this_repository_are_accepted(folder, url):
    git(folder.clone, "remote", "set-url", "origin", url)
    folder.github_answers(True, url)
    assert folder.run("flash", folder.on_main, "--submit").returncode == 0


def test_a_list_that_cannot_be_read_says_so(folder):
    git(folder.github, "rm", "-q", str(WAY_BACK_LIST))
    folder.commit("no list")
    assert_refused(folder, folder.run("flash", folder.way_back, "--submit"), "cannot be read in this clone")


@pytest.mark.parametrize("damaged", [False, True])
def test_a_promotion_records_the_hash_and_keeps_the_old_file_when_the_archive_is_damaged(folder, damaged):
    shutil.copy(REPO_ROOT / "Makefile", folder.clone / "Makefile")
    archive = folder.last_good.parent / "v1"
    archive.mkdir()
    (archive / "metadata.env").touch()
    (archive / "firmware.ota.bin").write_bytes(b"new" + b"x" * damaged)
    digest = hashlib.sha256(b"new").hexdigest()
    (archive / "SHA256SUMS").write_text(f"{digest}  firmware.ota.bin\n")
    command = ["make", "-s", "firmware-promote-last-good", "FW_VERSION=v1"]
    result = subprocess.run(command, cwd=folder.clone, env=clean_env(), capture_output=True, text=True)
    assert (result.returncode != 0) == damaged, result.stdout + result.stderr
    assert folder.last_good.read_bytes() == (IMAGE if damaged else b"new")
    recorded = folder.last_good.with_name("last-good.sha256").read_text().strip()
    assert recorded == hashlib.sha256(folder.last_good.read_bytes()).hexdigest()


def test_the_saved_way_back_is_complete_and_needs_neither_github_nor_the_database_when_it_is_sent(folder):
    """The runbook saves this output before a flash; `kubectl create -f` of the file is the way back of last resort."""
    result = folder.run("flash", folder.way_back, STUB_DB_DOWN="1")
    assert result.returncode == 0, result.stderr
    assert "the flash preflight did not run" in result.stderr
    assert folder.created() is None
    assert not any(" exec " in call for call in (folder.stub / "calls").read_text().splitlines())
    folder.run("flash", folder.way_back, "--submit")
    assert json.loads(result.stdout) == folder.created()


def test_verify_contacts_no_device_and_needs_no_preflight(folder):
    result = folder.run("verify", folder.unlisted, "--submit", STUB_ALERTS="1")
    assert result.returncode == 0, result.stderr
    assert folder.created()["spec"]["template"]["spec"]["containers"][0]["args"] == ["verify"]


@pytest.mark.parametrize(("source", "code"), [("on_main", 0), ("way_back", 64), ("unlisted", 64)])
def test_the_builder_takes_only_a_commit_on_main(folder, tmp_path, source, code):
    """The template's own lines, from the clone to the checkout, against the small repository."""
    job = json.loads((folder.stub / "verdify-firmware-builder.json").read_text())
    script = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]["args"][0]
    lines = script[
        script.index("git clone") : script.index(
            'test "$(bash scripts/archive-firmware-artifacts.sh --format-version)"'
        )
    ]
    assert URL in lines
    work = tmp_path / "work"
    lines = lines.replace(URL, f"file://{folder.github}").replace("/work", str(work))
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", lines],
        env={**clean_env(), "FW_REVISION": getattr(folder, source)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stderr
    assert ("is not on main" in result.stderr) == bool(code)
    assert (git(work, "rev-parse", "HEAD") == getattr(folder, source)) == (code == 0)


def test_the_real_list_names_each_way_back_exactly():
    releases = json.loads((REPO_ROOT / WAY_BACK_LIST).read_text())["releases"]
    # A new entry is a decision: it is reviewed here as well as in the list.
    assert [(r["source_revision"], r["manifest_sha256"]) for r in releases] == [
        (
            "ddeb6d5a05c8364b37842b41e1cb3aafaa327307",
            "c946f17e2915cc81e791ae5a44bfb312bf9b5250861cca7cfdcfe7a3563cfcdf",
        )
    ]
    assert all(r["firmware_version"].endswith(r["source_revision"][:8]) and r["reason"] for r in releases)
