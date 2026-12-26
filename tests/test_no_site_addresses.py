"""This repository is public: scripts/check-private-names.py passes on the tree and refuses each kind of private name.

Every planted value here is invented. A planted value is put together at run time where the guard would see it in this file.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check-private-names.py"
spec = importlib.util.spec_from_file_location("check_private_names", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

HOSTS = guard.own_hosts((ROOT / guard.HOSTS_FILE).read_text(encoding="utf-8"))
DOMAIN = next(iter(HOSTS)).split(".", 1)[1]
SYSTEM = next(host for host, scope in HOSTS.items() if scope == "system")
PUBLISHED = next(host for host, scope in HOSTS.items() if scope == "published")
LATITUDE, LONGITUDE = "12." + "3456", "-65." + "4321"
MAC = ":".join(("02", "00", "5e", "ab", "cd", "ef"))
OWNER = "jvallery"


def kinds(text, name="docs/page.md"):
    return {kind for _, kind in guard.scan(name, text, HOSTS)}


@pytest.mark.parametrize(
    "kind, text",
    [
        *(("address", f"a {network[-2]}:8123 b {network[-2]}/32") for network in guard.PRIVATE),
        ("position", f"LATITUDE={LATITUDE}"),
        ("position", f"?latitude={LATITUDE}&x=1"),
        ("position", f"lat_rad double precision := RADIANS({LATITUDE});"),
        ("position", f"static constexpr float GH_LONGITUDE_DEG = {LONGITUDE}f;"),
        ("position", f"lon −{LONGITUDE[1:]}"),
        ("position", f"({LATITUDE}/{LONGITUDE})"),
        ("position", f"  {LATITUDE},\n  {LONGITUDE},"),
        ("position", f"{LATITUDE}° N"),
        ("device", f"the meter {MAC}"),
        ("device", f"the meter {MAC.replace(':', '-').upper()}"),
        ("device", f"sensor.meter_{MAC.replace(':', '')}_power"),
        ("device", f'EXPECTED_MAC = "{MAC.replace(":", "").upper()}"'),
        ("host", "it ran on " + "node" + "77."),
        ("host", "it ran on " + "vm-example-" + "worker7"),
        ("host", "it ran on " + "pve" + "7"),
        ("host", "http://printer" + ".internal:80/"),
        ("host", "printer" + ".lan"),
        ("host", f"https://invented.{DOMAIN}/x"),
        ("host", f"https://{SYSTEM}/x"),
        ("repository", f"https://github.com/{OWNER}/" + "invented-private/blob/main/x.md"),
        ("repository", f"git@github.com:{OWNER}/" + "invented-private.git"),
        ("repository", f"see {OWNER}/" + "invented-private#12"),
    ],
)
def test_the_guard_refuses(kind, text):
    assert kinds(text) == {kind}


def test_the_guard_passes_what_names_nothing_private():
    assert not kinds("10.0.0.0/8 192.168.0.0/16 10.43.0.10 10.42.0.0/16 192.0.2.10 1.10.0.0.1")
    assert not kinds("lat 12.35, lon -65.43; the latest 1.2345; LAT_DEG and _ZENITH_DEG 90.833; flat 1.2345")
    assert not kinds("4f9d2c1e-7b8a-4c3d-9e2f-1a2b3c4d5e6f run_202601021530 commit 0123456789ab at 12:34:56")
    assert not kinds("node 24, node:24, K3S-2, nodeSelector, db.verdify-prod.svc.cluster.local")
    assert not kinds(
        f"https://{PUBLISHED}/ and https://github.com/{OWNER}/verdify-platform/issues/1 and {OWNER}/weather#1"
    )
    assert not kinds(f"plain {OWNER}/" + "invented-private")
    # The running system names its own hosts, and code may cite an issue.
    assert not kinds(f"image: {SYSTEM}/x  # {OWNER}/" + "invented-private#12", "deploy/k8s/x.yaml")
    assert kinds(f"image: invented.{DOMAIN}/x", "deploy/k8s/x.yaml") == {"host"}


def test_the_message_names_file_and_line_and_never_the_value(tmp_path):
    planted = {
        "docs/a.md": f"one\ntwo\nlatitude {LATITUDE}\n",
        ".env.example": f"METER={MAC}\n",
        "deploy/b.yaml": f"a: 1\nb: https://invented.{DOMAIN}/\n",
        "README.md": f"\nhttps://github.com/{OWNER}/" + "invented-private\n",
    }
    for name, text in {**planted, guard.HOSTS_FILE: (ROOT / guard.HOSTS_FILE).read_text(encoding="utf-8")}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    expected = {
        "docs/a.md": "docs/a.md:3: position",
        ".env.example": ".env.example:1: device",
        "deploy/b.yaml": "deploy/b.yaml:2: host",
        "README.md": "README.md:2: repository",
    }
    for name, message in expected.items():
        assert guard.check(tmp_path, [name], {}) == [message]


def test_an_exception_covers_its_kind_only_and_ends_with_its_finding(tmp_path):
    (tmp_path / "deploy").mkdir()
    (tmp_path / guard.HOSTS_FILE).write_text((ROOT / guard.HOSTS_FILE).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "a.py").write_text(f"LATITUDE = {LATITUDE}\n# {MAC}\n", encoding="utf-8")
    assert guard.check(tmp_path, ["a.py"], {"a.py": ({"position"}, "")}) == ["a.py:2: device"]
    [gone] = guard.check(tmp_path, ["a.py"], {"a.py": ({"position", "device", "host"}, "")})
    assert gone.startswith("a.py: holds no host any more")


def test_no_document_and_no_example_file_has_an_exception():
    assert not [name for name in guard.EXCEPTIONS if guard.is_document(name)]
    documents = ("docs/x.json", "AGENTS.md", ".env.example", "firmware/secrets.example.yaml", "version-register.json")
    assert all(map(guard.is_document, documents))


def test_no_tracked_file_holds_a_private_name():
    result = subprocess.run([sys.executable, str(SCRIPT)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr  # file, line and kind only


def test_the_required_secret_scan_runs_the_guard():
    assert "python3 scripts/check-private-names.py" in (ROOT / "ci/gha/gitleaks.sh").read_text(encoding="utf-8")
