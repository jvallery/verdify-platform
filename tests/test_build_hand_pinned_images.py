"""build.yml builds verdify-timescaledb but never auto-pins it (#1458).

Repinning verdify-db restarts the database, so its digest stays a hand-edited,
attended release step: the pin jobs must not depend on or reference the build.
The images that build.yml does pin go to two standing pull requests (#2218).
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
HAND_PINNED = ("grafana-image-renderer", "timescaledb", "esphome-ci", "ci-validate")
HOST_IMAGES = ("api", "mcp", "ingestor", "migrate", "setpoint-server", "lab-publisher")


def _jobs():
    return yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())["jobs"]


def _profiles():
    spec = importlib.util.spec_from_file_location("verdify_path_impact", ROOT / "ci/gha/verdify_path_impact.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PROFILES


def test_timescaledb_builds_on_path_impact_from_its_dockerfile():
    jobs = _jobs()
    job = jobs["timescaledb"]
    assert job["needs"] == ["impact"]
    assert job["if"] == "${{ needs.impact.outputs.timescaledb == 'true' }}"
    assert job["with"] == {
        "image": "verdifyconsultancy/verdify-timescaledb",
        "dockerfile": "db/Dockerfile.timescaledb",
        "push": True,
    }
    assert job["uses"] == jobs["grafana-image-renderer"]["uses"]
    assert jobs["impact"]["outputs"]["timescaledb"] == "${{ steps.impact.outputs.timescaledb }}"
    assert _profiles()["timescaledb"] == "db/Dockerfile.timescaledb"


def test_every_place_names_one_digest_of_the_database_image():
    """The digest is moved by hand in a dozen files (#2390). One that stays behind would run the old image unnoticed."""
    named = {}
    for path in (ROOT / "deploy").rglob("*"):
        if path.is_file():
            text = path.read_text(errors="replace")
            if digests := re.findall(r"verdify-timescaledb(?::[\w.-]+)?@(sha256:[0-9a-f]{64})", text):
                named[str(path.relative_to(ROOT))] = set(digests)
    register = json.loads((ROOT / "version-register.json").read_text())["components"]
    named["version-register.json"] = {
        entry["installed"]["digest"] for entry in register if entry["component"] == "verdify-timescaledb"
    }
    database = named["deploy/k8s/base/db-statefulset.yaml"]
    assert len(database) == 1
    assert {path: digests for path, digests in named.items() if digests != database} == {}


def _pin_jobs():
    return {name: job for name, job in _jobs().items() if job.get("uses", "").endswith("/estate-pin-bump.yml")}


def test_only_the_hand_pinned_images_stay_out_of_the_pin_jobs():
    pinned = [image for job in _pin_jobs().values() for image in job["needs"]]
    assert sorted([*pinned, *HAND_PINNED]) == sorted(_profiles())


def test_the_dashboard_web_does_not_wait_for_a_host_release():
    """Its digest deploys on merge, so it has a standing pull request of its own (#2218)."""
    jobs = _jobs()
    expected = {
        "host-images": ("deploy/k8s/overlays/prod/kustomization.yaml", HOST_IMAGES),
        "dashboard-web": ("deploy/k8s/dashboard/kustomization.yaml", ("dashboard-web",)),
    }
    assert set(_pin_jobs()) == {f"pin-{standing}" for standing in expected}
    for standing, (path, images) in expected.items():
        pin = jobs[f"pin-{standing}"]
        assert pin["with"]["standing"] == standing
        assert pin["needs"] == list(images)
        assert pin["with"]["pins"].splitlines() == [
            f"{path} registry.vallery.net/{jobs[image]['with']['image']} ${{{{ needs.{image}.outputs.digest }}}}"
            for image in images
        ]


def _starts(job, results):
    """GitHub's answer to the job's `if:` when the image jobs ended like this."""
    results = [results.get(image, "skipped") for image in job["needs"]]
    condition = job["if"].removeprefix("${{").removesuffix("}}")
    if "cancelled()" not in condition:  # without a status function GitHub puts success() in front
        condition = f"{all(result == 'success' for result in results)} && {condition}"
    for github, python in (
        ("needs.*.result", repr(results)),
        ("vars.VERDIFY_GHA_BUILD", "'true'"),
        ("cancelled()", "False"),
        ("&&", "and"),
        ("!", "not "),
    ):
        condition = condition.replace(github, python)
    return eval(condition, {"contains": lambda values, value: value in values})  # noqa: S307


@pytest.mark.parametrize(
    ("results", "started"),
    [
        (dict.fromkeys((*HOST_IMAGES, "dashboard-web"), "success"), {"pin-host-images", "pin-dashboard-web"}),
        *(({image: "success"}, {"pin-host-images"}) for image in HOST_IMAGES),
        ({"timescaledb": "success"}, set()),
        # Run 51291399895: two images failed, and the one pin job of that time opened #2293 without them.
        (
            dict.fromkeys(("api", "mcp", "setpoint-server", "dashboard-web"), "success")
            | dict.fromkeys(("ingestor", "lab-publisher"), "failure"),
            {"pin-dashboard-web"},
        ),
        ({"api": "success", "migrate": "cancelled"}, set()),
        ({"api": "success", "dashboard-web": "failure"}, {"pin-host-images"}),
    ],
)
def test_a_failed_image_leaves_its_pin_pull_request_alone(results, started):
    """A pin job starts when the run built one of its images and none of them failed (#2218)."""
    assert {name for name, job in _pin_jobs().items() if _starts(job, results)} == started


def test_ci_validate_builds_on_path_impact_from_its_dockerfile():
    # estate-ci#229: the verdify-platform-ci job image; its digest is pinned in estate-ci runners.yaml.
    jobs = _jobs()
    job = jobs["ci-validate"]
    assert job["needs"] == ["impact"]
    assert job["if"] == "${{ needs.impact.outputs.ci-validate == 'true' }}"
    assert job["with"] == {
        "image": "verdifyconsultancy/verdify-ci-validate",
        "dockerfile": "ci/validate.Dockerfile",
        "push": True,
        "build-args": "GIT_SHA=${{ github.sha }}",
    }
    assert job["uses"] == jobs["timescaledb"]["uses"]
    assert jobs["impact"]["outputs"]["ci-validate"] == "${{ steps.impact.outputs.ci-validate }}"
    assert _profiles()["ci-validate"] == "ci/validate.Dockerfile"
