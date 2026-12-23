"""Failure-isolation tests for the in-cluster Lab publication wrapper."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from yaml.constructor import ConstructorError

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "lab-publish-k3s.sh"
PREPARE_CACHE = REPO_ROOT / "scripts" / "prepare-lab-cache.sh"
# A missing value that reached rendered text: the scanner refuses it, and its output must not repeat it.
UNSAFE_TEXT = "USD None"


def _prepare_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "VERDIFY_PUBLIC_OUTPUT_GUARD": str(REPO_ROOT / "scripts" / "check-public-output.py"),
            "VERDIFY_PUBLIC_OUTPUT_PYTHON": sys.executable,
        }
    )
    env.update(extra or {})
    return env


def _read_layout_attestation(path: Path) -> tuple[dict[str, object], str]:
    raw = path.read_text(encoding="utf-8")
    value = json.loads(raw)
    assert set(value) == {"contract", "root_identity", "schema_version", "tree_digest"}
    assert value["contract"] == "verdify.public-output-layout-attestation"
    assert value["schema_version"] == 1
    assert all(
        isinstance(value[key], str) and value[key].startswith("sha256:") and len(value[key]) == len("sha256:") + 64
        for key in ("root_identity", "tree_digest")
    )
    assert raw == json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
    return value, raw


class _UniqueKeyLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys instead of silently applying last-key-wins."""


def _construct_unique_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _load_unique_yaml(path: Path) -> list[dict]:
    return list(yaml.load_all(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader))


def _resource(documents: list[dict], kind: str, name: str) -> dict:
    return next(
        document
        for document in documents
        if document.get("kind") == kind and document.get("metadata", {}).get("name") == name
    )


# Must stay in step with LAB_IDENTITY_ROUTES in scripts/prepare-lab-cache.sh.
LAB_IDENTITY_ROUTES = ("greenhouse.html", "climate.html", "record.html", "start/contact.html")


def _write_lab_site_tree(root: Path, homepage: str = "baked fallback") -> None:
    """Smallest tree prepare-lab-cache will accept as a Verdify Lab build.

    A bare index.html is exactly the shape of the Quartz-stock-docs build that
    the verdify-lab image baked and that reached lab.verdify.ai on 2026-07-26,
    so is_lab_site_tree() requires routes that only the site's own pages give.
    """
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(homepage, encoding="utf-8")
    for route in LAB_IDENTITY_ROUTES:
        target = root / route
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"verdify {route}", encoding="utf-8")


def _write_stock_quartz_tree(root: Path) -> None:
    """An upstream `npx quartz build` with no Verdify content tree.

    quartz.config.ts still stamps og:site_name "Verdify Lab" onto this build,
    and advanced/ features/ plugins/ exist in both trees, so branding and
    directory names cannot discriminate — only content-derived routes can.
    """
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        '<title>Welcome to Quartz 4 — Verdify Lab</title><meta name="og:site_name" content="Verdify Lab"/>',
        encoding="utf-8",
    )
    for page in ("philosophy.html", "authoring-content.html", "migrating-from-Quartz-3.html"):
        (root / page).write_text("upstream quartz docs", encoding="utf-8")
    for directory in ("advanced", "features", "plugins", "static", "tags"):
        (root / directory).mkdir(exist_ok=True)
        (root / directory / "index.html").write_text("quartz section", encoding="utf-8")


def test_manifest_loader_rejects_duplicate_keys():
    with pytest.raises(ConstructorError, match="duplicate key 'initContainers'"):
        yaml.load(
            "spec:\n  initContainers: []\n  initContainers: []\n",
            Loader=_UniqueKeyLoader,  # noqa: S506 - stricter SafeLoader subclass
        )


# The store holds more photos than the pages name. The stand-in copies what --include asks for, as the real tool does,
# and keeps the object that lab-public-transfer.py uploads.
FAKE_AWS = r"""#!{python}
import os, shutil, subprocess, sys, time
from pathlib import Path

fixture = Path(os.environ["FIXTURE_DIR"])
args = sys.argv[1:]
with (fixture / "aws.log").open("a") as log:
    log.write(os.environ["FIXTURE_RUN"] + ": " + " ".join(args) + "\n")
if "put-object" in args:
    if os.environ.get("FIXTURE_FAIL") == "upload":
        sys.exit("no answer")
    if os.environ.get("FIXTURE_CONTENTION"):
        receipt = Path(os.environ["VERDIFY_SCRIPT_ROOT"]) / "lab-publish-receipt.py"
        state = Path(os.environ["LAB_WORK_ROOT"]) / "state"
        shutil.copy(state / "publish-status.json", fixture / "status-during-upload.json")
        subprocess.run([sys.executable, receipt, "contention", "--state-dir", state], check=True)
    shutil.copy(args[args.index("--body") + 1], fixture / "publication.tar")
    print('{{"ETag": "stored"}}')
    sys.exit()
if os.environ.get("FIXTURE_BLOCK"):
    (fixture / "blocked").touch()
    while not (fixture / "release").exists():
        time.sleep(0.02)
if error := os.environ.get("FIXTURE_STORE_ERROR"):
    sys.exit(error)
target = Path(args[args.index("sync") + 2])
target.mkdir(parents=True)
for option, value in zip(args, args[1:]):
    if option == "--include" and (fixture / "store" / value).exists():
        shutil.copy(fixture / "store" / value, target)
"""

# Stands in for the two scripts that read the database. Every other step runs the real script.
FAKE_PYTHON = r"""#!{python}
import os, subprocess, sys, time
from pathlib import Path

fixture = Path(os.environ["FIXTURE_DIR"])
script, args = Path(sys.argv[1]).name, sys.argv[2:]
with (fixture / "steps.log").open("a") as log:
    log.write(script + "\n")
if os.environ.get("FIXTURE_FAIL") == script:
    sys.exit(23)
if os.environ.get("FIXTURE_HANG") == script:
    time.sleep(30)
option = dict(zip(args, args[1:]))
if script == "lab-export-csv.py":
    Path(option["--out"]).mkdir(parents=True)
    (Path(option["--out"]) / "verdify-daily.csv").write_text("date\n2027-01-15\n")
elif script == "lab-numbers.py":
    for page in Path(option["--pages"]).glob("*.md"):
        text = page.read_text().replace("<!-- block: walls -->", os.environ["FIXTURE_NUMBER"])
        (Path(option["--out"]) / page.name).write_text(text)
else:
    rc = subprocess.run([sys.executable, *sys.argv[1:]]).returncode
    if os.environ.get("FIXTURE_FAIL") == "commit" and "publish" in args:
        os.unlink(option["--receipt"])
    sys.exit(rc)
"""

# Stands in for Quartz: every file of the source becomes a file of the site.
FAKE_BUILD = """#!/usr/bin/env bash
set -euo pipefail
if [[ "${FIXTURE_FAIL:-}" == build ]]; then exit 75; fi
rm -rf "$VERDIFY_SITE_PUBLIC"
cp -RL "$VERDIFY_SITE_RUNTIME/content" "$VERDIFY_SITE_PUBLIC"
mv "$VERDIFY_SITE_PUBLIC/index.md" "$VERDIFY_SITE_PUBLIC/index.html"
"""

FAKE_DATE = """#!/usr/bin/env bash
if [[ "$*" == "-u +%s" ]]; then echo "$FIXTURE_NOW"; else exec /bin/date "$@"; fi
"""

HOUR = 1_800_000_000  # an epoch second at :00
SHARE_PICTURE = "og-image-v3.jpg"


class Harness:
    """Runs the real publisher in a folder of its own."""

    def __init__(self, tmp_path: Path):
        self.dir = tmp_path / "fixture"
        self.work = tmp_path / "work"
        self.pages = tmp_path / "pages"
        self.scratch = tmp_path / "scratch"
        self.block_signal = self.dir / "blocked"
        self.block_release = self.dir / "release"
        for folder in (self.dir / "store", self.pages, self.scratch, tmp_path / "bin", tmp_path / "runtime"):
            folder.mkdir(parents=True)
        for name in ("snow.jpg", SHARE_PICTURE, "nobody-names-me.jpg"):
            (self.dir / "store" / name).write_bytes(b"\xff\xd8\xff\xd9")  # the shortest JPEG
        self.page = self.pages / "index.md"
        self.page.write_text('# Home\n\n<!-- block: walls -->\n\n<img src="/static/photos/snow.jpg" alt="Snow">\n')
        commands = {"bin/aws": FAKE_AWS, "bin/date": FAKE_DATE, "python": FAKE_PYTHON, "build": FAKE_BUILD}
        for name, text in commands.items():
            command = tmp_path / name
            command.write_text(text.format(python=sys.executable) if "{python}" in text else text)
            command.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "PYTHON": str(tmp_path / "python"),
            "AWS_ACCESS_KEY_ID": "fixture",
            "AWS_SECRET_ACCESS_KEY": "fixture",
            "LAB_S3_BUCKET": "fixture-bucket",
            "LAB_S3_ENDPOINT_URL": "https://store.example.invalid",
            "LAB_PUBLIC_BUCKET": "public-bucket",
            "LAB_PUBLIC_S3_ENDPOINT_URL": "https://store.example.invalid",
            "LAB_PUBLIC_SCRATCH": str(self.scratch),
            "LAB_PAGES_DIR": str(self.pages),
            "LAB_WORK_ROOT": str(self.work),
            "LAB_SITE_RUNTIME": str(tmp_path / "runtime"),
            "LAB_BUILD_SCRIPT": str(tmp_path / "build"),
            "VERDIFY_SCRIPT_ROOT": str(REPO_ROOT / "scripts"),
            "VERDIFY_SITE_SOURCE": str(REPO_ROOT / "site"),
            "FIXTURE_DIR": str(self.dir),
            "FIXTURE_NOW": str(HOUR + 10 * 60),
            "FIXTURE_NUMBER": "77.9 %",
            "FIXTURE_RUN": "default",
        }

    def start(self, **env: str) -> subprocess.Popen:
        command = ["bash", str(SCRIPT)]
        return subprocess.Popen(command, env=self.env | env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def __call__(self, **env: str) -> subprocess.CompletedProcess:
        process = self.start(**env)
        out, err = process.communicate(timeout=60)
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)

    def log(self, name: str) -> list[str]:
        path = self.dir / name
        return path.read_text().splitlines() if path.exists() else []

    def status(self) -> dict:
        return json.loads((self.work / "state" / "publish-status.json").read_bytes())

    def last_published(self, minutes_ago: int) -> None:
        at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        (self.work / "state").mkdir(parents=True)
        (self.work / "state" / "publish-status.json").write_text(
            json.dumps({"schema_version": 1, "last_success": {"at_utc": at.strftime("%Y-%m-%dT%H:%M:%SZ")}})
        )

    def published(self) -> dict[str, bytes]:
        """The files of the object in the public bucket."""
        with tarfile.open(self.dir / "publication.tar") as bundle:
            names = sorted(json.load(bundle.extractfile("manifest.json"))["files"])
            return {name: bundle.extractfile(f"files/{i:06d}").read() for i, name in enumerate(names)}

    def published_receipt(self) -> dict:
        with tarfile.open(self.dir / "publication.tar") as bundle:
            return json.load(bundle.extractfile("publication-status.json"))


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def test_a_run_publishes_pages_files_and_only_the_named_photos(harness):
    page = harness.page.read_bytes()

    run = harness()

    assert run.returncode == 0, run.stdout + run.stderr
    published = harness.published()
    assert sorted(published) == [
        "index.html",
        "static/data/verdify-daily.csv",
        f"static/photos/{SHARE_PICTURE}",
        "static/photos/snow.jpg",
    ]
    assert b"77.9 %" in published["index.html"]
    # The two calls to the store: the photos are read, the site is written to the other bucket. The sources stay.
    read, write = harness.log("aws.log")
    assert " s3 sync s3://fixture-bucket/lab/photos/ " in read and " --exclude * " in read
    assert " s3api put-object --bucket public-bucket --key publication.tar " in write
    assert harness.page.read_bytes() == page
    assert harness.log("steps.log") == [
        "lab-export-csv.py",
        "lab-numbers.py",
        "check-public-output.py",
        "lab-public-transfer.py",
    ]
    assert list(harness.scratch.iterdir()) == []

    status = harness.status()
    assert status == harness.published_receipt()
    assert status["last_attempt"]["outcome"] == "succeeded" and status["last_attempt"]["failure_class"] is None
    assert status["last_success"]["source"] == "s3_content_prefix"
    assert "fixture-bucket" not in run.stdout + run.stderr + json.dumps(status)


@pytest.mark.parametrize(
    ("step", "failure_class"),
    [
        ("lab-export-csv.py", "data_files"),
        ("lab-numbers.py", "numbers"),
        ("check-public-output.py", "source_guard"),
        ("build", "build_or_output_guard"),
        ("upload", "public_generation_upload"),
        ("commit", "receipt_commit"),
    ],
)
def test_a_failed_step_leaves_the_last_publication(harness, step, failure_class):
    assert harness().returncode == 0
    before, good = (harness.dir / "publication.tar").read_bytes(), harness.status()

    run = harness(FIXTURE_FAIL=step, FIXTURE_NUMBER="81.0 %")

    assert run.returncode == 1 and f"class={failure_class};" in run.stderr
    assert "Lab publish complete" not in run.stdout
    status = harness.status()
    assert status["last_attempt"]["failure_class"] == failure_class
    assert status["last_success"] == good["last_success"]
    assert status["served_public_sha256"] == good["served_public_sha256"]
    # Only a run that breaks after its upload has replaced the public object.
    assert ((harness.dir / "publication.tar").read_bytes() == before) == (step != "commit")
    assert list(harness.scratch.iterdir()) == []

    assert harness(FIXTURE_NUMBER="82.0 %").returncode == 0
    assert harness.status()["last_attempt"]["outcome"] == "succeeded"
    assert b"82.0 %" in harness.published()["index.html"]


def test_the_output_guard_reads_the_filled_pages_before_the_build(harness):
    run = harness(FIXTURE_NUMBER="It costs USD None a day.")
    assert run.returncode == 1 and "class=source_guard;" in run.stderr
    assert not (harness.work / "public").exists() and not (harness.dir / "publication.tar").exists()


@pytest.mark.parametrize("minute", [2, 9, 31, 32, 39, 61])
def test_a_closed_database_window_ends_the_run_quietly(harness, minute):
    harness.last_published(minutes_ago=5 * 60 + 50)
    run = harness(FIXTURE_NOW=str(HOUR + minute * 60))
    assert run.returncode == 0, run.stdout + run.stderr
    assert "class=database_window_closed;" in run.stderr
    assert not harness.log("steps.log") and not harness.log("aws.log")
    assert harness.status()["last_attempt"]["failure_class"] == "database_window_closed"
    assert list(harness.scratch.iterdir()) == []


def test_a_script_that_the_window_cuts_off_ends_the_run_quietly(harness):
    harness.last_published(minutes_ago=60)
    # The first script must be through before the window closes, also on a busy worker: ten seconds are left.
    run = harness(FIXTURE_NOW=str(HOUR + 31 * 60 - 10), FIXTURE_HANG="lab-numbers.py")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "class=database_window_closed;" in run.stderr
    assert harness.log("steps.log") == ["lab-export-csv.py", "lab-numbers.py"] and not harness.log("aws.log")


@pytest.mark.parametrize("minutes_ago", [6 * 60 + 1, None])
def test_a_closed_database_window_fails_the_run_once_the_last_publication_is_old(harness, minutes_ago):
    if minutes_ago:
        harness.last_published(minutes_ago=minutes_ago)
    run = harness(FIXTURE_NOW=str(HOUR + 35 * 60))
    assert run.returncode == 3 and "class=database_window_closed;" in run.stderr
    assert "The lab site has not been published for more than six hours" in run.stderr
    assert harness.status()["last_attempt"]["failure_class"] == "database_window_closed"


@pytest.mark.parametrize("minute", [10, 27, 40, 57])
def test_an_open_database_window_lets_the_run_through(harness, minute):
    assert harness(FIXTURE_NOW=str(HOUR + minute * 60)).returncode == 0


@pytest.mark.parametrize(
    ("error", "failure_class"),
    [
        ("An error occurred (AccessDenied) when calling ListObjectsV2 on fixture-bucket", "credentials_permission"),
        ('Could not connect to the endpoint URL: "https://store.example.invalid/fixture-bucket"', "dns"),
    ],
)
def test_a_store_error_is_named_without_endpoint_or_bucket(harness, error, failure_class):
    run = harness(FIXTURE_STORE_ERROR=error)
    assert run.returncode == 1 and f"class=photos_{failure_class};" in run.stderr
    assert len(harness.log("aws.log")) == 2  # one retry
    assert f"not copied: {SHARE_PICTURE} snow.jpg" in run.stderr
    assert "fixture-bucket" not in run.stdout + run.stderr and "example.invalid" not in run.stdout + run.stderr
    assert not (harness.dir / "publication.tar").exists()


def test_a_photo_that_is_not_in_the_store_stops_the_run(harness):
    (harness.dir / "store" / "snow.jpg").unlink()
    run = harness()
    assert run.returncode == 1 and "class=photo_missing;" in run.stderr
    assert "Lab photos not copied: snow.jpg" in run.stderr
    assert not (harness.dir / "publication.tar").exists()


def test_missing_public_destination_never_claims_success(harness):
    run = harness(LAB_PUBLIC_BUCKET="")
    assert run.returncode == 1 and not harness.log("steps.log") and not harness.log("aws.log")
    status = harness.status()
    assert status["last_attempt"]["failure_class"] == "public_generation_configuration"
    assert status["last_success"] is None and status["served_public_sha256"] is None


def test_publication_commits_only_after_ack_and_preserves_contention(harness):
    run = harness(FIXTURE_CONTENTION="1")
    assert run.returncode == 0, run.stdout + run.stderr
    during = json.loads((harness.dir / "status-during-upload.json").read_bytes())
    assert during["last_success"] is None and during["last_attempt"]["outcome"] == "running"
    committed, packed = harness.status(), harness.published_receipt()
    assert committed["last_contention_at_utc"] and not packed["last_contention_at_utc"]
    assert committed == {**packed, "last_contention_at_utc": committed["last_contention_at_utc"]}
    started = datetime.fromisoformat(during["last_attempt"]["at_utc"])
    assert datetime.fromisoformat(packed["last_success"]["fresh_until_utc"]) == started + timedelta(hours=3)


def test_capture_deadline_is_independent_of_build_time():
    spec = importlib.util.spec_from_file_location("receipt", SCRIPT.with_name("lab-publish-receipt.py"))
    receipt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(receipt)
    fresh = receipt.FRESH_SECONDS
    assert fresh == 3 * 3600
    captured = datetime(2026, 1, 1, 23, 55, tzinfo=UTC)
    attempt = {"at_utc": "2026-01-01T23:55:00Z", "outcome": "running"}
    for elapsed in (0, 480, fresh - 60):
        deadline = receipt._fresh_until(attempt, captured + timedelta(seconds=elapsed), fresh)
        assert deadline == captured + timedelta(seconds=fresh)
    for elapsed in (-1, fresh - 59, fresh):
        with pytest.raises(ValueError):
            receipt._fresh_until(attempt, captured + timedelta(seconds=elapsed), fresh)
    with pytest.raises(ValueError):
        receipt._fresh_until(None, captured, fresh)


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 60
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists(), "the run never reached the store"


def test_outer_lock_ends_a_second_run_before_it_reads_anything(harness):
    winner = harness.start(FIXTURE_RUN="winner", FIXTURE_BLOCK="1")
    try:
        _wait_for(harness.block_signal)
        steps = harness.log("steps.log")

        loser = harness(FIXTURE_RUN="loser")

        assert loser.returncode == 75, loser.stdout + loser.stderr
        assert "class=active_cache_contention" in loser.stderr
        assert harness.log("steps.log") == steps
        assert not any(call.startswith("loser:") for call in harness.log("aws.log"))
        busy = harness.status()
        assert busy["last_contention_at_utc"].endswith("Z") and busy["last_success"] is None
    finally:
        harness.block_release.touch()
    out, err = winner.communicate(timeout=60)
    assert winner.returncode == 0, out + err
    finished = harness.status()
    assert finished["last_attempt"]["outcome"] == "succeeded"
    assert finished["last_contention_at_utc"] == busy["last_contention_at_utc"]


def test_released_lock_file_does_not_look_like_active_contention(harness):
    assert harness().returncode == 0
    assert (harness.work / "locks" / "publish-wrapper.lock").is_file()
    assert harness().returncode == 0
    status = harness.status()
    assert status["last_contention_at_utc"] is None
    assert status["last_attempt"]["outcome"] == "succeeded"


def test_k3s_build_lock_contention_is_a_publish_failure():
    wrapper = SCRIPT.read_text(encoding="utf-8")
    rebuild = (REPO_ROOT / "scripts" / "rebuild-site.sh").read_text(encoding="utf-8")

    assert 'VERDIFY_SITE_BUILD_LOCKED_RC="$LOCKED_RC"' in wrapper and "LOCKED_RC=75" in wrapper
    assert "LOCKED_RC=${VERDIFY_SITE_BUILD_LOCKED_RC:-0}" in rebuild
    assert 'exit "$LOCKED_RC"' in rebuild


def test_private_work_root_is_descriptor_normalized_before_publish(harness):
    harness.work.mkdir(mode=0o770)
    harness.work.chmod(0o770)

    run = harness()

    assert run.returncode == 0, run.stdout + run.stderr
    assert harness.work.stat().st_mode & 0o777 == 0o700


def test_cache_initializer_preserves_legacy_last_good_and_private_layout(tmp_path: Path):
    work = tmp_path / "work"
    legacy = work / "public"
    bootstrap = tmp_path / "bootstrap"
    _write_lab_site_tree(legacy, homepage="legacy last-good")
    _write_lab_site_tree(bootstrap)
    work.chmod(0o770)  # Models the fsGroup-writable PVC root.

    proc = subprocess.run(
        [
            "bash",
            str(PREPARE_CACHE),
            "--root",
            str(work / "publisher"),
            "--legacy",
            str(legacy),
            "--bootstrap",
            str(bootstrap),
        ],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    private_root = work / "publisher"
    assert private_root.stat().st_uid == os.getuid()
    assert private_root.stat().st_mode & 0o777 == 0o700
    assert (private_root / "public").stat().st_mode & 0o777 == 0o755
    assert (private_root / "public" / "index.html").read_text(encoding="utf-8") == "legacy last-good"
    _read_layout_attestation(private_root / ".layout-v2-scanned-ready")
    assert not list(private_root.glob(".layout-v2-init.*"))


@pytest.mark.parametrize("hazard", ["content", "entry-symlink", "root-symlink"])
def test_cache_initializer_never_promotes_unsafe_old_recovery_residue(tmp_path: Path, hazard: str):
    private_root = tmp_path / "work" / "publisher"
    old = private_root / ".layout-v1-old"
    if hazard == "root-symlink":
        outside = tmp_path / "outside-old"
        outside.mkdir()
        (outside / "index.html").write_text("outside old", encoding="utf-8")
        private_root.mkdir(parents=True)
        old.symlink_to(outside, target_is_directory=True)
    else:
        old.mkdir(parents=True)
    if hazard == "content":
        (old / "index.html").write_text(f"hidden {UNSAFE_TEXT}", encoding="utf-8")
    elif hazard == "entry-symlink":
        outside = tmp_path / "outside.html"
        outside.write_text("outside", encoding="utf-8")
        (old / "index.html").symlink_to(outside)

    proc = subprocess.run(
        ["bash", str(PREPARE_CACHE), "--root", str(private_root)],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    output = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert output.strip() == "Lab cache recovery residue validation failed"
    assert UNSAFE_TEXT.casefold() not in output.casefold()
    assert old.is_dir()
    assert old.is_symlink() is (hazard == "root-symlink")
    assert not (private_root / "public").exists()


def test_cache_initializer_never_follows_forged_marker_public_symlink(tmp_path: Path):
    private_root = tmp_path / "work" / "publisher"
    outside = tmp_path / "outside"
    private_root.mkdir(parents=True)
    outside.mkdir()
    (outside / "index.html").write_text("outside must remain private", encoding="utf-8")
    public = private_root / "public"
    public.symlink_to(outside, target_is_directory=True)
    marker = private_root / ".layout-v2-scanned-ready"
    forged = (
        '{"contract":"verdify.public-output-layout-attestation",'
        f'"root_identity":"sha256:{"0" * 64}","schema_version":1,'
        f'"tree_digest":"sha256:{"1" * 64}"}}\n'
    )
    marker.write_text(forged, encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(PREPARE_CACHE), "--root", str(private_root)],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0
    assert (proc.stdout + proc.stderr).strip() == "Lab cache public root is not a directory"
    assert public.is_symlink()
    assert (outside / "index.html").read_text(encoding="utf-8") == "outside must remain private"
    assert marker.read_text(encoding="utf-8") == forged


@pytest.mark.parametrize(
    "hazard",
    [
        "locks-symlink",
        "locks-file",
        "locks-mode",
        "lock-symlink",
        "lock-hardlink",
        "lock-directory",
        "lock-fifo",
        "lock-mode",
    ],
)
def test_cache_lock_paths_fail_closed_without_following_or_mutating_outside_targets(tmp_path: Path, hazard: str):
    private_root = tmp_path / "work" / "publisher"
    locks = private_root / "locks"
    lock_file = locks / "publish-wrapper.lock"
    outside_directory = tmp_path / "outside-locks"
    outside_file = tmp_path / "outside-lock"
    private_root.mkdir(parents=True)
    outside_directory.mkdir(mode=0o750)
    (outside_directory / "sentinel").write_text("outside directory sentinel", encoding="utf-8")
    outside_file.write_text("outside lock sentinel", encoding="utf-8")
    outside_file.chmod(0o640)
    outside_directory_mode = outside_directory.stat().st_mode & 0o777
    outside_file_mode = outside_file.stat().st_mode & 0o777

    if hazard == "locks-symlink":
        locks.symlink_to(outside_directory, target_is_directory=True)
    elif hazard == "locks-file":
        locks.write_text("not a directory", encoding="utf-8")
    else:
        locks.mkdir(mode=0o700)
        if hazard == "locks-mode":
            locks.chmod(0o755)
        elif hazard == "lock-symlink":
            lock_file.symlink_to(outside_file)
        elif hazard == "lock-hardlink":
            os.link(outside_file, lock_file)
        elif hazard == "lock-directory":
            lock_file.mkdir()
        elif hazard == "lock-fifo":
            os.mkfifo(lock_file)
        elif hazard == "lock-mode":
            lock_file.write_text("existing lock bytes", encoding="utf-8")
            lock_file.chmod(0o640)

    proc = subprocess.run(
        ["bash", str(PREPARE_CACHE), "--root", str(private_root)],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert proc.returncode == 2
    assert (proc.stdout + proc.stderr).strip() == "Lab cache lock initialization failed"
    assert (outside_directory / "sentinel").read_text(encoding="utf-8") == "outside directory sentinel"
    assert outside_file.read_text(encoding="utf-8") == "outside lock sentinel"
    assert outside_directory.stat().st_mode & 0o777 == outside_directory_mode
    assert outside_file.stat().st_mode & 0o777 == outside_file_mode
    assert not (private_root / "public").exists()


@pytest.mark.parametrize(
    ("entrypoint", "lock_fd"),
    [(PREPARE_CACHE, 9), (SCRIPT, 8)],
    ids=["initializer", "publisher"],
)
def test_cache_lock_reentry_rejects_forged_unrelated_descriptor_without_mutation(
    tmp_path: Path,
    entrypoint: Path,
    lock_fd: int,
):
    private_root = tmp_path / "work" / "publisher"
    locks = private_root / "locks"
    locks.mkdir(parents=True, mode=0o700)
    private_root.chmod(0o700)
    locks.chmod(0o700)
    named_lock = locks / "publish-wrapper.lock"
    unrelated = tmp_path / "unrelated.lock"
    named_lock.write_text("named lock sentinel", encoding="utf-8")
    unrelated.write_text("unrelated lock sentinel", encoding="utf-8")
    named_lock.chmod(0o600)
    unrelated.chmod(0o600)
    assert unrelated.stat().st_uid == os.getuid()

    command = ["bash", str(entrypoint)]
    env = _prepare_environment(
        {
            "FORGED_FD_PATH": str(unrelated),
            "LAB_S3_BUCKET": "fixture-bucket",
            "LAB_WORK_ROOT": str(private_root),
            "VERDIFY_CACHE_LOCK_HELD_FD": str(lock_fd),
            "VERDIFY_CACHE_LOCK_HELPER": str(REPO_ROOT / "scripts" / "prepare-lab-cache-lock.py"),
            "VERDIFY_CACHE_PYTHON": sys.executable,
            "VERDIFY_SCRIPT_ROOT": str(REPO_ROOT / "scripts"),
        }
    )
    launcher = f'exec {lock_fd}<>"$FORGED_FD_PATH"; exec "$@"'

    proc = subprocess.run(
        ["bash", "-c", launcher, "forged-lock-test", *command],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert proc.returncode == 2
    assert (proc.stdout + proc.stderr).strip() == "Lab cache lock initialization failed"
    assert named_lock.read_text(encoding="utf-8") == "named lock sentinel"
    assert unrelated.read_text(encoding="utf-8") == "unrelated lock sentinel"
    assert named_lock.stat().st_mode & 0o777 == 0o600
    assert unrelated.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in private_root.iterdir()) == ["locks"]
    assert sorted(path.name for path in locks.iterdir()) == ["publish-wrapper.lock"]


@pytest.mark.parametrize(
    ("entrypoint", "lock_fd"),
    [(PREPARE_CACHE, 9), (SCRIPT, 8)],
    ids=["initializer", "publisher"],
)
def test_forged_unrelated_descriptor_never_creates_missing_cache_root(
    tmp_path: Path,
    entrypoint: Path,
    lock_fd: int,
):
    private_root = tmp_path / "missing" / "publisher"
    unrelated = tmp_path / "unrelated.lock"
    unrelated.write_text("unrelated lock sentinel", encoding="utf-8")
    unrelated.chmod(0o600)
    command = ["bash", str(entrypoint)]
    env = _prepare_environment(
        {
            "FORGED_FD_PATH": str(unrelated),
            "LAB_S3_BUCKET": "fixture-bucket",
            "LAB_WORK_ROOT": str(private_root),
            "VERDIFY_CACHE_LOCK_HELD_FD": str(lock_fd),
            "VERDIFY_CACHE_LOCK_HELPER": str(REPO_ROOT / "scripts" / "prepare-lab-cache-lock.py"),
            "VERDIFY_CACHE_PYTHON": sys.executable,
            "VERDIFY_SCRIPT_ROOT": str(REPO_ROOT / "scripts"),
        }
    )
    launcher = f'exec {lock_fd}<>"$FORGED_FD_PATH"; exec "$@"'

    proc = subprocess.run(
        ["bash", "-c", launcher, "forged-lock-test", *command],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert proc.returncode == 2
    assert (proc.stdout + proc.stderr).strip() == "Lab cache lock initialization failed"
    assert not private_root.exists()
    assert unrelated.read_text(encoding="utf-8") == "unrelated lock sentinel"
    assert unrelated.stat().st_uid == os.getuid()
    assert unrelated.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("entrypoint", [PREPARE_CACHE, SCRIPT], ids=["initializer", "publisher"])
def test_cache_root_intermediate_symlink_preserves_outside_tree(
    tmp_path: Path,
    entrypoint: Path,
):
    declared_parent = tmp_path / "declared"
    outside_parent = tmp_path / "outside"
    outside_root = outside_parent / "publisher"
    declared_parent.mkdir()
    outside_root.mkdir(parents=True, mode=0o750)
    outside_root.chmod(0o750)
    sentinel = outside_root / "sentinel"
    sentinel.write_text("outside tree sentinel", encoding="utf-8")
    sentinel.chmod(0o640)
    (declared_parent / "intermediate").symlink_to(outside_parent, target_is_directory=True)
    declared_root = declared_parent / "intermediate" / "publisher"
    outside_root_mode = outside_root.stat().st_mode & 0o777
    sentinel_mode = sentinel.stat().st_mode & 0o777

    command = ["bash", str(entrypoint)]
    if entrypoint == PREPARE_CACHE:
        command.extend(["--root", str(declared_root)])
    env = _prepare_environment(
        {
            "LAB_S3_BUCKET": "fixture-bucket",
            "LAB_WORK_ROOT": str(declared_root),
            "VERDIFY_CACHE_LOCK_HELPER": str(REPO_ROOT / "scripts" / "prepare-lab-cache-lock.py"),
            "VERDIFY_CACHE_PYTHON": sys.executable,
            "VERDIFY_SCRIPT_ROOT": str(REPO_ROOT / "scripts"),
        }
    )

    proc = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert proc.returncode == 2
    assert (proc.stdout + proc.stderr).strip() == "Lab cache lock initialization failed"
    assert sentinel.read_text(encoding="utf-8") == "outside tree sentinel"
    assert outside_root.stat().st_mode & 0o777 == outside_root_mode
    assert sentinel.stat().st_mode & 0o777 == sentinel_mode
    assert sorted(path.name for path in outside_root.iterdir()) == ["sentinel"]


def test_cache_initializer_existing_marker_never_skips_changed_live_validation(tmp_path: Path):
    private_root = tmp_path / "work" / "publisher"
    live = private_root / "public"
    live.mkdir(parents=True)
    (live / "index.html").write_text("clean first version", encoding="utf-8")
    command = ["bash", str(PREPARE_CACHE), "--root", str(private_root)]

    first = subprocess.run(
        command,
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    marker_path = private_root / ".layout-v2-scanned-ready"
    first_marker, first_raw = _read_layout_attestation(marker_path)

    (live / "index.html").write_text("clean second version with different length", encoding="utf-8")
    second = subprocess.run(
        command,
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    second_marker, second_raw = _read_layout_attestation(marker_path)
    assert second_marker["root_identity"] == first_marker["root_identity"]
    assert second_marker["tree_digest"] != first_marker["tree_digest"]
    assert second_raw != first_raw

    (live / "index.html").write_text(f"unsafe {UNSAFE_TEXT}", encoding="utf-8")
    third = subprocess.run(
        command,
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )
    output = third.stdout + third.stderr
    assert third.returncode != 0
    assert output.strip() == "Lab cache public tree validation failed"
    assert UNSAFE_TEXT.casefold() not in output.casefold()
    assert marker_path.read_text(encoding="utf-8") == second_raw


def test_cache_initializer_validates_then_recovers_clean_old_residue(tmp_path: Path):
    private_root = tmp_path / "work" / "publisher"
    old = private_root / ".layout-v1-old"
    old.mkdir(parents=True)
    (old / "index.html").write_text("validated old last-good", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(PREPARE_CACHE), "--root", str(private_root)],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    live = private_root / "public"
    assert live.is_dir() and not live.is_symlink()
    assert (live / "index.html").read_text(encoding="utf-8") == "validated old last-good"
    assert not old.exists()
    _read_layout_attestation(private_root / ".layout-v2-scanned-ready")


def test_cache_initializer_does_not_scan_unserved_legacy_on_warm_tree(tmp_path: Path):
    work = tmp_path / "work"
    live = work / "publisher" / "public"
    legacy = work / "public"
    live.mkdir(parents=True)
    legacy.mkdir()
    (live / "index.html").write_text("existing last-good", encoding="utf-8")
    (legacy / "unsafe.html").write_text(f"hidden {UNSAFE_TEXT}", encoding="utf-8")
    (legacy / "unsafe-link").symlink_to(legacy / "unsafe.html")

    proc = subprocess.run(
        [
            "bash",
            str(PREPARE_CACHE),
            "--root",
            str(work / "publisher"),
            "--legacy",
            str(legacy),
        ],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    assert "scans=1" in output
    assert UNSAFE_TEXT.casefold() not in output.casefold()
    assert (live / "index.html").read_text(encoding="utf-8") == "existing last-good"
    _read_layout_attestation(work / "publisher" / ".layout-v2-scanned-ready")
    assert (legacy / "unsafe-link").is_symlink()


@pytest.mark.parametrize("hazard", ["content", "symlink", "hardlink", "special"])
def test_cache_initializer_rejects_unsafe_bootstrap_and_preserves_live(tmp_path: Path, hazard: str):
    work = tmp_path / "work"
    live = work / "publisher" / "public"
    bootstrap = tmp_path / "bootstrap"
    live.mkdir(parents=True)
    bootstrap.mkdir()
    (live / "old-only.html").write_text("existing last-good", encoding="utf-8")
    if hazard == "content":
        (bootstrap / "index.html").write_text(f"hidden {UNSAFE_TEXT}", encoding="utf-8")
    elif hazard == "symlink":
        target = tmp_path / "outside.html"
        target.write_text("outside", encoding="utf-8")
        (bootstrap / "index.html").symlink_to(target)
    elif hazard == "hardlink":
        source = bootstrap / "index.html"
        source.write_text("baked fallback", encoding="utf-8")
        os.link(source, bootstrap / "alias.html")
    else:
        os.mkfifo(bootstrap / "blocked.pipe")

    proc = subprocess.run(
        [
            "bash",
            str(PREPARE_CACHE),
            "--root",
            str(work / "publisher"),
            "--bootstrap",
            str(bootstrap),
        ],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    output = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert output.strip() == "Lab cache public tree validation failed"
    assert UNSAFE_TEXT.casefold() not in output.casefold()
    assert (live / "old-only.html").read_text(encoding="utf-8") == "existing last-good"
    assert not (live / "index.html").exists()
    assert not (work / "publisher" / ".layout-v2-scanned-ready").exists()
    assert not list((work / "publisher").glob(".layout-v2-init.*"))


def _seed_identity_variant(bootstrap: Path, variant: str) -> None:
    if variant == "stock-quartz":
        _write_stock_quartz_tree(bootstrap)
    elif variant == "stock-quartz-plus-one-page":
        # The obvious bypass: bolt one page onto the stock tree.
        _write_stock_quartz_tree(bootstrap)
        (bootstrap / "greenhouse.html").write_text("dummy", encoding="utf-8")
    elif variant == "missing-one-identity-route":
        _write_lab_site_tree(bootstrap)
        (bootstrap / "climate.html").unlink()
    elif variant == "symlinked-identity-route":
        _write_lab_site_tree(bootstrap)
        target = bootstrap / "start" / "contact.html"
        target.unlink()
        target.symlink_to(bootstrap / "index.html")
    else:  # pragma: no cover - guards against a typo in the parametrisation
        raise AssertionError(f"unknown variant {variant}")


@pytest.mark.parametrize(
    "variant",
    [
        "stock-quartz",
        "stock-quartz-plus-one-page",
        "missing-one-identity-route",
        "symlinked-identity-route",
    ],
)
def test_cache_initializer_refuses_a_bootstrap_that_is_not_the_lab_site(tmp_path: Path, variant: str):
    """Regression for 2026-07-26: an emptied cache PVC seeded Quartz's own docs.

    The content-policy scanner passes an upstream Quartz build — nothing in it
    is prohibited, it is simply not this site — so lab.verdify.ai served
    "Welcome to Quartz 4". Identity is checked separately, on the exact copied
    candidate, and a foreign tree fails the rollout rather than reaching the
    public site.
    """
    work = tmp_path / "work"
    work.mkdir(mode=0o770)  # Models the fsGroup-writable PVC root.
    bootstrap = tmp_path / "bootstrap"
    _seed_identity_variant(bootstrap, variant)

    proc = subprocess.run(
        [
            "bash",
            str(PREPARE_CACHE),
            "--root",
            str(work / "publisher"),
            "--bootstrap",
            str(bootstrap),
        ],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0
    assert not (work / "publisher" / "public" / "index.html").exists()
    assert not (work / "publisher" / ".layout-v2-scanned-ready").exists()
    assert not list((work / "publisher").glob(".layout-v2-init.*"))
    if variant == "symlinked-identity-route":
        # The policy scanner owns symlink hazards and rejects first.
        assert proc.stderr.strip() == "Lab cache public tree validation failed"
    else:
        assert proc.stderr.strip() == "Lab cache candidate is not a Verdify Lab build; refusing to install it"


def test_cache_initializer_refuses_to_promote_a_foreign_legacy_tree(tmp_path: Path):
    """The legacy path needs the same identity gate as the bootstrap path.

    On 2026-07-26 the legacy directory was itself the stock Quartz tree, so a
    v1 -> v2 promotion of it would have republished exactly what the incident
    put on the public site.
    """
    work = tmp_path / "work"
    work.mkdir(mode=0o770)
    legacy = work / "public"
    _write_stock_quartz_tree(legacy)

    proc = subprocess.run(
        [
            "bash",
            str(PREPARE_CACHE),
            "--root",
            str(work / "publisher"),
            "--legacy",
            str(legacy),
        ],
        env=_prepare_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0
    assert proc.stderr.strip() == "Lab cache candidate is not a Verdify Lab build; refusing to install it"
    assert not (work / "publisher" / "public" / "index.html").exists()
    # The legacy tree itself is left untouched for the operator to inspect.
    assert (legacy / "index.html").is_file()


def test_cache_initializer_scans_copied_candidate_before_install(tmp_path: Path):
    work = tmp_path / "work"
    live = work / "publisher" / "public"
    bootstrap = tmp_path / "bootstrap"
    live.mkdir(parents=True)
    (live / "old-only.html").write_text("existing last-good", encoding="utf-8")
    _write_lab_site_tree(bootstrap)
    guard_count = tmp_path / "guard-count"
    guard = tmp_path / "guard.sh"
    guard.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
count=0
if [[ -f "$FIXTURE_GUARD_COUNT" ]]; then count="$(<"$FIXTURE_GUARD_COUNT")"; fi
count=$((count + 1))
printf '%s\n' "$count" > "$FIXTURE_GUARD_COUNT"
if [[ "$count" -eq 3 ]]; then exit 7; fi
""",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [
            "bash",
            str(PREPARE_CACHE),
            "--root",
            str(work / "publisher"),
            "--bootstrap",
            str(bootstrap),
        ],
        env=_prepare_environment(
            {
                "VERDIFY_PUBLIC_OUTPUT_GUARD": str(guard),
                "VERDIFY_PUBLIC_OUTPUT_PYTHON": "bash",
                "FIXTURE_GUARD_COUNT": str(guard_count),
            }
        ),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0
    assert proc.stderr.strip() == "Lab cache public tree validation failed"
    assert guard_count.read_text(encoding="utf-8").strip() == "3"
    assert (live / "old-only.html").read_text(encoding="utf-8") == "existing last-good"
    assert not (live / "index.html").exists()
    assert not (work / "publisher" / ".layout-v2-scanned-ready").exists()
    assert not list((work / "publisher").glob(".layout-v2-init.*"))


@pytest.mark.parametrize("site_first", [False, True])
def test_cache_initializer_is_independent_of_pod_start_order(tmp_path: Path, site_first: bool):
    work = tmp_path / "work"
    work.mkdir(mode=0o770)
    bootstrap = tmp_path / "bootstrap"
    _write_lab_site_tree(bootstrap)
    common = [
        "bash",
        str(PREPARE_CACHE),
        "--root",
        str(work / "publisher"),
        "--legacy",
        str(work / "public"),
    ]
    publisher_init = common
    site_init = [*common, "--bootstrap", str(bootstrap)]

    first, second = (site_init, publisher_init) if site_first else (publisher_init, site_init)
    subprocess.run(first, env=_prepare_environment(), check=True, capture_output=True, text=True)
    subprocess.run(second, env=_prepare_environment(), check=True, capture_output=True, text=True)

    assert (work / "publisher" / "public" / "index.html").read_text(encoding="utf-8") == "baked fallback"
    assert (work / "publisher" / ".layout-v2-scanned-ready").is_file()


def test_site_initializer_waits_for_active_publisher_lock(harness, tmp_path: Path):
    subprocess.run(
        ["bash", str(PREPARE_CACHE), "--root", str(harness.work)],
        env=_prepare_environment(),
        check=True,
        capture_output=True,
        text=True,
    )
    bootstrap = tmp_path / "bootstrap"
    _write_lab_site_tree(bootstrap)

    publisher = harness.start(FIXTURE_BLOCK="1")
    initializer = None
    try:
        _wait_for(harness.block_signal)

        initializer = subprocess.Popen(
            [
                "bash",
                str(PREPARE_CACHE),
                "--root",
                str(harness.work),
                "--bootstrap",
                str(bootstrap),
            ],
            env=_prepare_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.2)
        assert initializer.poll() is None
        assert not (harness.work / "public" / "index.html").exists()
    finally:
        harness.block_release.touch()

    publisher_stdout, publisher_stderr = publisher.communicate(timeout=60)
    assert publisher.returncode == 0, publisher_stdout + publisher_stderr
    assert initializer is not None
    initializer_stdout, initializer_stderr = initializer.communicate(timeout=60)
    assert initializer.returncode == 0, initializer_stdout + initializer_stderr
    assert "77.9 %" in (harness.work / "public" / "index.html").read_text(encoding="utf-8")  # not the fallback


def test_deployed_cache_layout_is_unique_restricted_and_preserves_time_budget():
    publisher_docs = _load_unique_yaml(REPO_ROOT / "deploy/k8s/components/lab-site/lab-publisher.yaml")
    site_docs = _load_unique_yaml(REPO_ROOT / "deploy/k8s/components/lab-site/lab-site.yaml")
    cronjob = _resource(publisher_docs, "CronJob", "verdify-lab-publisher")
    deployment = _resource(site_docs, "Deployment", "verdify-lab")
    nginx_config = _resource(site_docs, "ConfigMap", "verdify-lab-nginx-config")
    publisher_spec = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    site_spec = deployment["spec"]["template"]["spec"]

    assert publisher_spec["securityContext"]["fsGroupChangePolicy"] == "OnRootMismatch"
    assert site_spec["securityContext"]["fsGroupChangePolicy"] == "OnRootMismatch"

    # The publisher retains RWO custody. Serving pods have independent validated
    # caches and must not inherit its co-location or credentials.
    assert deployment["spec"]["replicas"] == 1
    assert deployment["spec"]["strategy"]["rollingUpdate"] == {"maxUnavailable": 0, "maxSurge": 1}
    # #1959: the publisher no longer follows the origin; it schedules wherever its request fits.
    assert "podAffinity" not in publisher_spec.get("affinity", {})
    assert "verdify.ai/lab-cache-cohort" not in cronjob["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    publisher_cache = next(v for v in publisher_spec["volumes"] if v["name"] == "lab-cache")
    assert publisher_cache["persistentVolumeClaim"]["claimName"] == "verdify-lab-site-cache"
    assert "podAffinity" not in site_spec.get("affinity", {})
    assert "verdify.ai/lab-cache-cohort" not in deployment["spec"]["template"]["metadata"]["labels"]
    serving_cache = next(v for v in site_spec["volumes"] if v["name"] == "lab-cache")
    assert serving_cache == {"name": "lab-cache", "emptyDir": {"sizeLimit": "4Gi"}}
    assert site_spec["automountServiceAccountToken"] is False
    for pod_spec in (publisher_spec, site_spec):
        assert "nodeSelector" not in pod_spec
        assert not pod_spec.get("tolerations")

    # The Application's storage ignores are tested where the Application is declared (jvallery/estate-platform);
    # the product PVC shape stays here.
    cache_pvc = _resource(publisher_docs, "PersistentVolumeClaim", "verdify-lab-site-cache")
    assert cache_pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert [item["name"] for item in publisher_spec["initContainers"]] == ["prepare-private-work-root"]
    assert [item["name"] for item in site_spec["initContainers"]] == ["prepare-private-public-root"]

    publisher_init = publisher_spec["initContainers"][0]
    site_prepare = site_spec["initContainers"][0]
    assert publisher_init["command"] == [
        "prepare-lab-cache",
        "--root",
        "/work/publisher",
        "--legacy",
        "/work/public",
    ]
    assert site_prepare["command"] == ["python3", "/app/scripts/sync-lab-serving-cache.py", "--once"]
    refresher = next(c for c in site_spec["containers"] if c["name"] == "cache-refresh")
    assert refresher["command"] == ["python3", "/app/scripts/sync-lab-serving-cache.py"]
    assert "envFrom" not in refresher and "env" not in refresher
    assert site_prepare["image"] == publisher_init["image"]

    site_container = site_spec["containers"][0]
    served_mount = next(mount for mount in site_container["volumeMounts"] if mount["name"] == "lab-cache")
    assert served_mount == {
        "name": "lab-cache",
        "mountPath": "/lab-cache",
        "readOnly": True,
    }
    assert "subPath" not in served_mount
    nginx_default = nginx_config["data"]["default.conf"]
    assert "root /lab-cache/publisher/public;" in nginx_default
    assert "location = /_publication-status.json" in nginx_default
    assert "alias /lab-cache/publisher/state/publish-status.json;" in nginx_default
    assert "root /usr/share/nginx/html;" not in nginx_default
    assert "try_files $uri $uri.html $uri/index.html =404;" in nginx_default
    # The first pattern that fits wins, so the addresses that moved stand above the rule for a slash at the end.
    moved = nginx_default.index('location ~ ^/(data/)?plans(/|$) {\n        return 302 "/ai#daily-plans";')
    tags = nginx_default.index("location ~ ^/tags(/|$) {\n        return 302 /;")
    assert moved < tags < nginx_default.index("location ~ ^(.+)/$")
    assert "location ^~ /static/data/hourly-performance/ {\n        return 302 /data;" in nginx_default
    assert not any(volume["name"] == "bootstrap" for volume in site_spec["volumes"])

    publisher_container = publisher_spec["containers"][0]
    publisher_env = {item["name"]: item.get("value") for item in publisher_container["env"]}
    assert publisher_env["LAB_WORK_ROOT"] == "/work/publisher"
    assert cronjob["spec"]["concurrencyPolicy"] == "Forbid"
    assert cronjob["spec"]["jobTemplate"]["spec"]["backoffLimit"] == 0
    # The database is open to the job from :10 to :31, also after the latest start.
    assert cronjob["spec"]["schedule"] == "10 * * * *"
    latest_start = cronjob["spec"]["startingDeadlineSeconds"]
    assert latest_start == 600
    # The pages come from Git, read-only, by the fixed name that deploy/k8s/lab-content renders.
    assert publisher_env["LAB_PAGES_DIR"] == "/pages"
    assert {"name": "pages", "mountPath": "/pages", "readOnly": True} in publisher_container["volumeMounts"]
    assert {"name": "pages", "configMap": {"name": "verdify-lab-pages"}} in publisher_spec["volumes"]
    # Only a pod that was pushed off (drain, eviction, preemption) is replaced; every real error still ends the Job.
    assert cronjob["spec"]["jobTemplate"]["spec"]["podFailurePolicy"] == {
        "rules": [{"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget", "status": "True"}]}]
    }
    assert "statement_timeout=45000 " in publisher_env["PGOPTIONS"]
    assert cronjob["spec"]["jobTemplate"]["spec"]["ttlSecondsAfterFinished"] == 3600
    # Every step can use its own time limit before the Job's ends the run, and the latest run ends before the next.
    limits = re.findall(r"^(\w+)_TIMEOUT=(\d+)$", SCRIPT.read_text(encoding="utf-8"), re.MULTILINE)
    assert {name for name, _ in limits} == {"DATABASE", "PHOTOS", "GUARD", "BUILD"}
    steps = sum(int(seconds) * (2 if name in ("DATABASE", "PHOTOS") else 1) for name, seconds in limits)
    prepare_cache, upload = 300, 360
    job_deadline = cronjob["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    assert prepare_cache + steps + upload < job_deadline
    assert latest_start + job_deadline + publisher_spec.get("terminationGracePeriodSeconds", 30) < 3600

    for pod_spec in (publisher_spec, site_spec):
        pod_security = pod_spec["securityContext"]
        assert pod_security["runAsNonRoot"] is True
        assert pod_security["runAsUser"] == 1000
        assert pod_security["seccompProfile"]["type"] == "RuntimeDefault"
        for container in [*pod_spec["initContainers"], *pod_spec["containers"]]:
            security = container["securityContext"]
            assert security["allowPrivilegeEscalation"] is False
            assert security.get("runAsNonRoot", pod_security["runAsNonRoot"]) is True
            assert security.get("runAsUser", pod_security["runAsUser"]) != 0
            capabilities = security["capabilities"]
            assert capabilities.get("add", []) == []
            assert "ALL" in capabilities["drop"]


def test_rendered_prod_uses_only_the_cache_backed_quartz_runtime():
    rendered = subprocess.run(
        ["kustomize", "build", "deploy/k8s/overlays/prod"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    resources = [resource for resource in yaml.safe_load_all(rendered) if isinstance(resource, dict)]
    deployment = next(
        resource
        for resource in resources
        if resource.get("kind") == "Deployment" and resource.get("metadata", {}).get("name") == "verdify-lab"
    )
    cronjob = next(
        resource
        for resource in resources
        if resource.get("kind") == "CronJob" and resource.get("metadata", {}).get("name") == "verdify-lab-publisher"
    )
    pvc = next(
        resource
        for resource in resources
        if resource.get("kind") == "PersistentVolumeClaim"
        and resource.get("metadata", {}).get("name") == "verdify-lab-site-cache"
    )

    deployment_pod = deployment["spec"]["template"]["spec"]
    publisher_pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    site_container = next(item for item in deployment_pod["containers"] if item["name"] == "lab-site")
    assert deployment["spec"]["replicas"] == 2
    assert "nodeSelector" not in deployment_pod
    assert "podAffinity" not in deployment_pod["affinity"]
    anti = deployment_pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert anti == [
        {
            "labelSelector": {"matchLabels": {"app.kubernetes.io/component": "lab-site"}},
            "topologyKey": "kubernetes.io/hostname",
        }
    ]
    assert deployment_pod["topologySpreadConstraints"][0]["whenUnsatisfiable"] == "DoNotSchedule"
    assert [item["name"] for item in deployment_pod["initContainers"]] == ["prepare-private-public-root"]
    assert site_container["image"] == (
        "registry.vallery.net/jvallery/mirror-docker-io-library-nginx:1.30.9-alpine-slim-f8c02640176d"
        "@sha256:f8c02640176dd66d41b71105439a3cfd2de635700ffc8d82838f01b303325a64"
    )
    assert "verdify-lab-astro" not in site_container["image"]
    assert {item["name"] for item in site_container["volumeMounts"]} == {
        "lab-cache",
        "tmp",
        "nginx-cache",
        "nginx-run",
        "nginx-config",
    }
    assert {item["name"] for item in deployment_pod["volumes"]} == {
        "lab-cache",
        "tmp",
        "nginx-cache",
        "nginx-run",
        "nginx-config",
    }
    assert not any(
        key.startswith("operations.vallery.net/temporary-") for key in deployment["metadata"].get("annotations", {})
    )

    assert "nodeSelector" not in publisher_pod
    assert "podAffinity" not in publisher_pod.get("affinity", {})
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert pvc["spec"]["storageClassName"] == "longhorn-v1-rebuildable-rwo"


def test_publisher_image_and_ci_own_the_canonical_cache_scanner_and_shared_package():
    dockerfile = (REPO_ROOT / "scripts" / "Dockerfile.lab-publisher").read_text(encoding="utf-8")
    initializer = PREPARE_CACHE.read_text(encoding="utf-8")
    ci_gate = (REPO_ROOT / "scripts" / "ci-local.sh").read_text(encoding="utf-8")

    assert "install -m 0755 /app/scripts/check-public-output.py /usr/local/bin/check-public-output" in dockerfile
    assert "VERDIFY_PUBLIC_OUTPUT_GUARD=/usr/local/bin/check-public-output" in dockerfile
    assert "prepare-lab-cache-lock.py /usr/local/bin/prepare-lab-cache-lock" in dockerfile
    assert "VERDIFY_PUBLIC_OUTPUT_GUARD:-/usr/local/bin/check-public-output" in initializer
    assert "VERDIFY_PUBLIC_OUTPUT_GUARD_TIMEOUT:-300" in initializer
    assert "PUBLIC_OUTPUT_GUARD_TIMEOUT > 600" in initializer
    assert initializer.count('validate_public_tree "$BOOTSTRAP"') == 1
    assert initializer.count('validate_public_tree "$LEGACY"') == 1
    assert 'validate_public_tree "$candidate"' in initializer
    assert 'exec 9>"$LOCK_FILE"' not in initializer
    assert 'mkdir -p -- "$LOCK_DIR"' not in initializer
    assert "prepare-lab-cache-lock" in initializer
    assert "prepare-lab-cache-lock" in (REPO_ROOT / "scripts" / "lab-publish-k3s.sh").read_text(encoding="utf-8")

    ruff_lines = [line for line in ci_gate.splitlines() if line.lstrip().startswith("$RUFF ")]
    assert len(ruff_lines) == 2
    assert all("verdify_public/" in line for line in ruff_lines)
    for test_file in (
        "test_api_public_output_policy.py",
        "test_generate_daily_plan.py",
        "test_lab_publish_k3s_guard.py",
        "test_public_output_generators.py",
        "test_public_output_guard.py",
        "test_public_output_policy.py",
        "test_public_zone_renderer.py",
    ):
        assert f"tests/{test_file}" in ci_gate
