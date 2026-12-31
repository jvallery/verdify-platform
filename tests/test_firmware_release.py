"""Artifact substitution and signature failures must stop before device transport.

Compile-time credentials stay exact and out of every report, and the accepted version reaches the pod's pin.
"""

import base64
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "deploy/k8s/components/firmware-builder"
SPEC = importlib.util.spec_from_file_location("firmware_release", COMPONENT / "firmware_release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
JOB_SPEC = importlib.util.spec_from_file_location("firmware_job", ROOT / "scripts/firmware-release-job.py")
jobs = importlib.util.module_from_spec(JOB_SPEC)
JOB_SPEC.loader.exec_module(jobs)
SHA = "a" * 40
TOOLCHAIN = "example.test/compiler@sha256:" + "b" * 64
# The two lists a manifest may name, written out here so that a change in the tool fails: the list of every release
# before the archive kept the full image, and the list with it.
FOUR = {"firmware.ota.bin", "firmware.bin", "firmware.elf", "firmware.map"}
FIVE = FOUR | {"firmware.factory.bin"}
SIX = FIVE | {"credential-locations.json"}


def fixture(name):
    return b"nondeployable test fixture " + name.encode()


FULL_IMAGE = (
    (b"\xff" * 0x1000 + b"\xe9").ljust(0x8000, b"\xff")  # the boot loader starts at 0x1000
    + b"\xaa\x50".ljust(0x8000, b"\xff")  # the partition table at 0x8000
    + fixture("firmware.ota.bin")  # the application at 0x10000, the same as in the update image
)


def write_files(directory, names):
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).write_bytes(FULL_IMAGE if name == "firmware.factory.bin" else fixture(name))


def relist(directory, names):
    """Let the manifest name exactly these files, each with its true hash and size. Returns the manifest's digest."""
    path = directory / "release.json"
    data = json.loads(path.read_text())
    data["files"] = {
        name: {"sha256": release.sha256(directory / name), "bytes": (directory / name).stat().st_size} for name in names
    }
    path.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n")
    return release.sha256(path)


@pytest.fixture(params=[SIX, FIVE, FOUR], ids=["with-locations", "with-full-image", "before-full-image"])
def signed(request, tmp_path):
    directory = tmp_path / SHA
    write_files(directory, SIX)
    release.write_manifest(tmp_path, SHA, "test-only", TOOLCHAIN)
    if request.param != SIX:
        for name in SIX - request.param:
            (directory / name).unlink()
        relist(directory, request.param)
    payload = (directory / "release.json").read_bytes()
    key = ec.generate_private_key(ec.SECP256R1())
    public = tmp_path / "test.pub"
    public.write_bytes(
        key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    bundle = {
        "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
        "messageSignature": {
            "messageDigest": {
                "algorithm": "SHA2_256",
                "digest": base64.b64encode(hashlib.sha256(payload).digest()).decode(),
            },
            "signature": base64.b64encode(key.sign(payload, ec.ECDSA(hashes.SHA256()))).decode(),
        },
    }
    (directory / "release.sigstore.json").write_text(json.dumps(bundle))
    return directory, hashlib.sha256(payload).hexdigest(), public


def test_signed_private_copy_verifies_without_loading_device_transport(signed, tmp_path, capsys):
    directory, expected, public = signed
    target = tmp_path / "private"
    target.mkdir()
    release.stage(tmp_path, SHA, expected, target)
    # Mutation after staging cannot change bytes used by the verified upload.
    (directory / "firmware.ota.bin").write_bytes(b"tampered after copy")
    release.finish(target, SHA, expected, public, False, tmp_path)
    assert json.loads(capsys.readouterr().out)["device_contact"] is False


@pytest.mark.parametrize("marker", ["empty", "unreadable", "directory", "dangling-link"])
def test_withdrawal_refuses_staging_and_already_staged_upload(signed, tmp_path, monkeypatch, marker):
    directory, expected, public = signed
    staged = tmp_path / "staged"
    staged.mkdir()
    release.stage(tmp_path, SHA, expected, staged)
    flag = directory / "WITHDRAWN"
    if marker == "directory":
        flag.mkdir()
    elif marker == "dangling-link":
        flag.symlink_to(directory / "absent")
    else:
        flag.touch(mode=0o000 if marker == "unreadable" else 0o600)
    # Even a caller that already staged the release must never load the transport.
    monkeypatch.setitem(sys.modules, "esphome", None)
    for flash in (False, True):
        with pytest.raises(ValueError, match="is withdrawn \\(WITHDRAWN\\)"):
            release.finish(staged, SHA, expected, public, flash, tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="is withdrawn"):
        release.stage(tmp_path, SHA, expected, empty)
    assert list(empty.iterdir()) == []


def test_withdrawal_during_signature_verification_stops_upload(signed, monkeypatch):
    directory, expected, public = signed
    verify = release.verify_signature

    def withdraw_after_signature(*args):
        verify(*args)
        (directory / "WITHDRAWN").touch()

    monkeypatch.setattr(release, "verify_signature", withdraw_after_signature)
    monkeypatch.setitem(sys.modules, "esphome", None)
    with pytest.raises(ValueError, match="is withdrawn"):
        release.finish(directory, SHA, expected, public, True, directory.parent)


@pytest.mark.parametrize("failure", ["missing-volume", "missing-release", "unreadable-directory", "io-error"])
def test_unavailable_withdrawal_status_refuses_staged_upload(signed, tmp_path, monkeypatch, failure):
    directory, expected, public = signed
    staged = tmp_path / "staged"
    staged.mkdir()
    release.stage(tmp_path, SHA, expected, staged)
    root = tmp_path
    if failure == "missing-volume":
        root = tmp_path / "absent"
    elif failure == "missing-release":
        root = tmp_path / "empty-volume"
        root.mkdir()
    else:
        # Deterministic even when tests run as root; exercise the actual I/O failure boundary.
        def unavailable(path):
            assert path == directory
            raise PermissionError("directory unreadable") if failure == "unreadable-directory" else OSError("I/O error")

        monkeypatch.setattr(release.os, "scandir", unavailable)
    monkeypatch.setitem(sys.modules, "esphome", None)
    with pytest.raises(OSError):
        release.finish(staged, SHA, expected, public, True, root)


def test_eligibility_cli_refuses_withdrawal_and_allows_undo_without_device_contact(signed, monkeypatch, capsys):
    directory, _, _ = signed
    monkeypatch.setitem(sys.modules, "esphome", None)
    monkeypatch.setattr(
        sys, "argv", ["firmware_release.py", "check-release", "--root", str(directory.parent), "--revision", SHA]
    )
    marker = directory / "WITHDRAWN"
    marker.write_text("private reason must not be printed")
    assert release.main() == 64
    captured = capsys.readouterr()
    assert "is withdrawn" in captured.err
    assert "private reason" not in captured.err + captured.out
    marker.unlink()
    assert release.main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "source_revision": SHA,
        "withdrawn": False,
        "device_contact": False,
    }


@pytest.mark.parametrize("change", ["binary", "manifest", "digest", "signature", "key", "source", "symlink"])
def test_tampering_and_wrong_identity_refuse_before_ota(signed, tmp_path, change):
    directory, expected, public = signed
    revision = SHA
    if change == "binary":
        (directory / "firmware.ota.bin").write_bytes(b"tamper")
    elif change == "manifest":
        (directory / "release.json").write_text("{}")
    elif change == "digest":  # a signed release, but not the one that was reviewed
        expected = "0" * 64
    elif change == "signature":
        bundle = json.loads((directory / "release.sigstore.json").read_text())
        bundle["messageSignature"]["signature"] = base64.b64encode(b"not a signature").decode()
        (directory / "release.sigstore.json").write_text(json.dumps(bundle))
    elif change == "key":
        key = ec.generate_private_key(ec.SECP256R1())
        public.write_bytes(
            key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
    elif change == "source":
        revision = "c" * 40
    else:
        binary = directory / "firmware.ota.bin"
        binary.rename(tmp_path / "other")
        binary.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        release.finish(directory, revision, expected, public, True, tmp_path)


@pytest.mark.parametrize(
    ("repository", "accepted"),
    [
        ("https://github.com/jvallery/verdify-platform", True),
        # Manifests built before the D19 transfer (running and rollback releases) carry the old name.
        ("https://github.com/VerdifyConsultancy/verdify-platform", True),
        ("https://github.com/someone-else/verdify-platform", False),
    ],
)
def test_manifest_accepts_the_old_and_new_source_repository_only(signed, repository, accepted):
    directory, _, _ = signed
    manifest = directory / "release.json"
    assert json.loads(manifest.read_text())["source_repository"] == release.SOURCE_REPOSITORY
    data = json.loads(manifest.read_text())
    data["source_repository"] = repository
    manifest.write_text(json.dumps(data))
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    if accepted:
        assert release.read_manifest(directory, SHA, digest)["source_repository"] == repository
    else:
        with pytest.raises(ValueError, match="wrong source repository"):
            release.read_manifest(directory, SHA, digest)


@pytest.mark.parametrize("signed", [SIX], indirect=True)  # only current artifacts can be written
def test_release_is_immutable(signed):
    directory, _, _ = signed
    with pytest.raises(FileExistsError):
        release.write_manifest(directory.parent, SHA, "test-only", TOOLCHAIN)


def archive_environment(tmp_path):
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "REPO_ROOT": str(tmp_path / "repo"),
        "BUILD_DIR": str(tmp_path / "build/greenhouse/build"),
        "ARTIFACT_ROOT": str(tmp_path / "artifacts"),
        "ARTIFACT_DIRECTORY_NAME": SHA,
        "PYTHON": sys.executable,
        **CREDENTIALS,
    }


def archive(tmp_path, built, sources=(), local_settings=False):
    """Run the archive script as the builder Job does, over a build directory that holds these files."""
    repo, build = tmp_path / "repo", tmp_path / "build/greenhouse/build"
    write_files(build, built)
    values = [value.encode() for value in CREDENTIALS.values()]
    image = image_of(*values)
    (build / "firmware.ota.bin").write_bytes(image)
    if "firmware.factory.bin" in built:
        (build / "firmware.factory.bin").write_bytes(FULL_IMAGE[:0x10000] + image)
    for name in ("firmware.bin", "firmware.map"):  # ESPHome names these two after the device.
        (build / name).rename(build / name.replace("firmware", "greenhouse"))
    (build.parent / "src").mkdir()
    # Resolved comments and the API's byte array must disappear along with setters.
    main = generated_main() + b"// resolved: " + b" | ".join(values) + b"\n"
    main += b"const uint8_t psk[] = {0x17, 0x92, 0x63, 0x49};\napi->set_noise_psk(psk);\n"
    (build.parent / "src/main.cpp").write_bytes(main)
    (build / "project_description.json").write_text('{"project_name":"greenhouse"}')
    storage = tmp_path / "storage/greenhouse.yaml.json"
    storage.parent.mkdir()
    storage.write_text('{"name":"greenhouse","storage_version":1}')
    repo.mkdir()
    for name in sources:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(name)
    env = archive_environment(tmp_path)
    commit = ["-c", "user.name=test", "-c", "user.email=test@example.test", "commit", "-q", "--allow-empty", "-m", "x"]
    for args in (["init", "-q"], commit):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True)
    if local_settings:
        settings = tmp_path / "local-settings.yaml"
        settings.write_text(yaml.safe_dump({key: CREDENTIALS[name] for key, name in release.SECRET_KEYS.items()}))
        esphome = tmp_path / "fake-esphome"
        esphome.write_text(
            '#!/bin/bash\n[[ "$*" == "compile firmware/greenhouse.yaml" ]] && test -L firmware/secrets.yaml\n'
        )
        esphome.chmod(0o755)
        (repo / "firmware").mkdir(exist_ok=True)
        env = {k: v for k, v in env.items() if k not in CREDENTIALS and k != "ARTIFACT_DIRECTORY_NAME"}
        env.update(SECRETS_SRC=str(settings), ESPHOME_BIN=str(esphome))
        wrapper = ["bash", str(ROOT / "scripts/firmware-esphome-worktree.sh")]
        probe = subprocess.run([*wrapper, "--secrets-path"], cwd=repo, env=env, capture_output=True, text=True)
        assert probe.returncode == 0 and probe.stdout == str(settings) + "\n"
        assert not (repo / "firmware/secrets.yaml").exists()
        compiled = subprocess.run([*wrapper, "compile"], cwd=repo, env=env, capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr
        assert not (repo / "firmware/secrets.yaml").exists()
    script = ["bash", str(ROOT / "scripts/archive-firmware-artifacts.sh"), "test-only"]
    return subprocess.run(script, cwd=repo, env=env, capture_output=True, text=True)


def test_a_new_release_keeps_the_full_image_and_names_its_hash(tmp_path):
    result = archive(tmp_path, FIVE)
    assert result.returncode == 0, result.stderr
    root, directory = tmp_path / "artifacts", tmp_path / "artifacts" / SHA
    assert {line.split()[-1] for line in (directory / "SHA256SUMS").read_text().splitlines()} == FIVE
    files = release.write_manifest(root, SHA, "test-only", TOOLCHAIN)["files"]
    assert set(files) == SIX
    built = (tmp_path / "build/greenhouse/build/firmware.factory.bin").read_bytes()
    assert files["firmware.factory.bin"] == {"sha256": hashlib.sha256(built).hexdigest(), "bytes": len(built)}
    assert (directory / "firmware.map").read_bytes() == fixture("firmware.map")


def test_a_release_keeps_the_sources_it_was_built_from(tmp_path):
    sources = {
        "firmware/greenhouse.yaml",
        "firmware/partitions.csv",
        "firmware/greenhouse/controls.yaml",
        "firmware/lib/climate_law.h",
        "firmware/components/api_batch_patch/patch.py",
    }
    # Python writes __pycache__ when ESPHome loads the component; it is no source.
    result = archive(tmp_path, FIVE, [*sources, "firmware/components/api_batch_patch/__pycache__/patch.pyc"])
    assert result.returncode == 0, result.stderr
    snapshot = tmp_path / "artifacts" / SHA / "source-snapshot"
    assert {str(path.relative_to(snapshot)) for path in snapshot.rglob("*") if path.is_file()} == sources
    assert (tmp_path / "artifacts" / SHA / release.GENERATED_MAIN_CPP).read_bytes() == release.OMITTED_MAIN_CPP


def test_a_build_without_the_full_image_is_not_archived(tmp_path):
    result = archive(tmp_path, FOUR)
    assert result.returncode == 1 and "firmware.factory.bin" in result.stderr
    assert not (tmp_path / "artifacts").exists()


def test_local_archive_resolves_settings_after_compile_wrapper_cleanup(tmp_path):
    result = archive(tmp_path, FIVE, local_settings=True)
    assert result.returncode == 0, result.stderr
    directory = tmp_path / "artifacts/test-only"
    assert (directory / release.GENERATED_MAIN_CPP).read_bytes() == release.OMITTED_MAIN_CPP
    assert "local-settings.yaml" not in result.stdout + result.stderr


def test_repeat_local_archive_refuses_before_changing_any_archived_bytes(tmp_path):
    assert archive(tmp_path, FIVE, local_settings=True).returncode == 0
    directory = tmp_path / "artifacts/test-only"
    before = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
    (tmp_path / "build/greenhouse/build/firmware.ota.bin").write_bytes(b"changed fixture")
    env = archive_environment(tmp_path)
    del env["ARTIFACT_DIRECTORY_NAME"]
    command = ["bash", str(ROOT / "scripts/archive-firmware-artifacts.sh"), "test-only", "--promote-last-good"]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "use a new version/source revision" in result.stderr
    assert before == {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
    assert not (directory.parent / "last-good.ota.bin").exists()


def test_missing_local_settings_refuse_before_copying(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    env = {k: v for k, v in archive_environment(tmp_path).items() if k not in CREDENTIALS}
    env["SECRETS_SRC"] = str(tmp_path / "absent-settings")
    for command in (
        ["bash", str(ROOT / "scripts/firmware-esphome-worktree.sh"), "--secrets-path"],
        ["bash", str(ROOT / "scripts/archive-firmware-artifacts.sh"), "test-only"],
    ):
        result = subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True)
        assert result.returncode != 0 and result.stdout == ""
        assert "absent-settings" not in result.stderr
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize(
    ("full_image", "error"),
    [
        (None, "No such file"),
        (b"", "empty build output"),
        (FULL_IMAGE[:-1], "does not hold"),
        (FULL_IMAGE.replace(b"\xe9", b"\xff"), "does not hold"),
        (FULL_IMAGE.replace(b"\xaa\x50", b"\xff\xff"), "does not hold"),
    ],
    ids=["missing", "empty", "cut", "no-boot-loader", "no-partition-table"],
)
def test_a_missing_or_broken_full_image_is_not_signed(tmp_path, full_image, error):
    write_files(tmp_path / SHA, FOUR | {release.CREDENTIAL_LOCATIONS})
    if full_image is not None:
        (tmp_path / SHA / "firmware.factory.bin").write_bytes(full_image)
    with pytest.raises((OSError, ValueError), match=error):
        release.write_manifest(tmp_path, SHA, "test-only", TOOLCHAIN)
    assert not (tmp_path / SHA / "release.json").exists()


@pytest.mark.parametrize(
    "names",
    [
        FIVE - {"firmware.ota.bin"},
        FOUR - {"firmware.ota.bin"},
        FIVE | {"../outside.bin"},
        FOUR | {"bootloader.bin"},
        set(),
    ],
    ids=lambda names: "+".join(sorted(names)) or "none",
)
def test_any_third_list_is_refused_before_a_copy(tmp_path, names):
    # Every named file is there and its hash and size are right: only the list is wrong.
    root, private = tmp_path / "artifacts", tmp_path / "pod/private"
    write_files(root / SHA, SIX | names)
    release.write_manifest(root, SHA, "test-only", TOOLCHAIN)
    expected = relist(root / SHA, names)
    private.mkdir(parents=True)
    with pytest.raises(ValueError, match="incomplete or unexpected artifact set"):
        release.stage(root, SHA, expected, private)
    assert list((tmp_path / "pod").rglob("*")) == [private]


def test_every_named_file_must_be_there_with_its_hash_and_its_size(signed):
    directory, _, _ = signed
    manifest = directory / "release.json"
    data = json.loads(manifest.read_text())

    def read(name, entry):
        manifest.write_text(json.dumps({**data, "files": {**data["files"], name: entry}}))
        return release.read_manifest(directory, SHA, release.sha256(manifest))

    for name, entry in data["files"].items():
        assert read(name, entry)["files"] == data["files"]
        for wrong in ({**entry, "sha256": "0" * 64}, {**entry, "bytes": entry["bytes"] + 1}):
            with pytest.raises(ValueError, match=f"artifact bytes differ: {name}"):
                read(name, wrong)
        (directory / name).rename(directory / "elsewhere")
        with pytest.raises(FileNotFoundError, match=name):
            read(name, entry)
        (directory / "elsewhere").rename(directory / name)


def test_the_private_copy_holds_the_signed_files_and_nothing_else(signed, tmp_path):
    directory, expected, _ = signed
    names = set(release.read_manifest(directory, SHA, expected)["files"])
    # An archive also holds files its manifest does not name. A full image beside an old release is one: not signed.
    (directory / "SHA256SUMS").write_text("")
    (directory / "firmware.factory.bin").touch()
    target = tmp_path / "private"
    target.mkdir()
    release.stage(tmp_path, SHA, expected, target)
    assert {path.name for path in target.iterdir()} == names | {"release.json", "release.sigstore.json"}


@pytest.mark.parametrize("revision", ["main", "../escape", "A" * 40, "a" * 39])
def test_release_path_requires_full_source_sha(tmp_path, revision):
    with pytest.raises(ValueError):
        release.release_directory(tmp_path, revision)


def test_flashing_is_separate_and_has_no_build_or_signing_credentials():
    docs = list(yaml.safe_load_all((COMPONENT / "firmware-flasher.yaml").read_text()))
    job = next(d for d in docs if d["kind"] == "CronJob")
    assert job["spec"]["suspend"]
    pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert [c["name"] for c in pod["initContainers"]] == ["stage-reviewed-artifact", "verify-signature"]
    assert pod["containers"][0]["args"] == ["verify"]
    refs = {
        e["valueFrom"]["secretKeyRef"]["name"]
        for c in pod["initContainers"] + pod["containers"]
        for e in c.get("env", [])
        if "secretKeyRef" in e.get("valueFrom", {})
    }
    assert refs == {"verdify-firmware-ota"}
    assert all(v["name"] != "signing" for v in pod["volumes"])
    policy = next(d for d in docs if d["kind"] == "NetworkPolicy")
    # The one upload destination is admitted, and named, outside this repository.
    assert policy["spec"]["policyTypes"] == ["Egress"] and policy["spec"]["egress"] == []
    assert controller_env(pod["containers"][0]) == {"CONTROLLER_IP"}


def controller_env(container):
    """The settings a container takes from ConfigMap verdify-controller-network, each under its own name."""
    refs = {
        e["name"]: e["valueFrom"]["configMapKeyRef"]
        for e in container["env"]
        if "configMapKeyRef" in e.get("valueFrom", {})
    }
    assert all(ref == {"name": "verdify-controller-network", "key": name} for name, ref in refs.items())
    return set(refs)


def test_builder_takes_every_network_setting_the_firmware_reads():
    docs = list(yaml.safe_load_all((COMPONENT / "firmware-builder.yaml").read_text()))
    pod = next(d for d in docs if d["kind"] == "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    builder = next(c for c in pod["initContainers"] if c["name"] == "builder")
    assert controller_env(builder) == set(release.NETWORK_KEYS.values())


NETWORK = {
    "CONTROLLER_IP": "192.0.2.10",
    "CONTROLLER_GATEWAY": "192.0.2.1",
    "CONTROLLER_DNS": "192.0.2.1",
    "CONTROLLER_NTP_1": "198.51.100.1",
    "CONTROLLER_NTP_2": "203.0.113.1",
}
NETWORK_YAML = {key: NETWORK[name] for key, name in release.NETWORK_KEYS.items()}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *((name, value) for name in release.NETWORK_KEYS.values() for value in ("", "controller.example", "127.0.0.1")),
        ("CONTROLLER_GATEWAY", "198.51.100.1"),  # another subnet
        ("CONTROLLER_GATEWAY", NETWORK["CONTROLLER_IP"]),
    ],
)
def test_builder_refuses_network_settings_that_would_cut_the_controller_off(tmp_path, name, value):
    environ = {**dict.fromkeys(release.SECRET_KEYS.values(), "s3cret-value"), **NETWORK, name: value}
    path = tmp_path / "secrets.yaml"
    with pytest.raises(ValueError, match=name):
        release.write_secrets(path, environ)
    assert not path.exists()


def test_flash_refuses_without_the_controllers_address(signed, monkeypatch):
    directory, expected, public = signed
    called = []
    module = type("espota2", (), {"run_ota": staticmethod(lambda **kwargs: called.append(kwargs) or (0, None))})
    monkeypatch.setitem(sys.modules, "esphome", type("esphome", (), {"espota2": module}))
    monkeypatch.setenv("OTA_PASSWORD", "s3cret-value")
    monkeypatch.setenv("SOURCE_CHECKED", SHA)
    monkeypatch.delenv("CONTROLLER_IP", raising=False)
    with pytest.raises(ValueError, match="CONTROLLER_IP absent"):
        release.finish(directory, SHA, expected, public, True, directory.parent)
    assert called == []
    monkeypatch.setenv("CONTROLLER_IP", NETWORK["CONTROLLER_IP"])
    release.finish(directory, SHA, expected, public, True, directory.parent)
    ((upload),) = called
    assert (upload["remote_host"], upload["remote_port"]) == (NETWORK["CONTROLLER_IP"], 3232)
    assert upload["filename"] == directory / "firmware.ota.bin"


def test_a_failed_upload_is_refused_and_leaves_no_receipt(signed, tmp_path, monkeypatch, capsys):
    directory, expected, public = signed
    staged = tmp_path / "staged"
    staged.mkdir()
    release.stage(tmp_path, SHA, expected, staged)
    calls = []
    module = type("espota2", (), {"run_ota": staticmethod(lambda **kwargs: calls.append(kwargs) or (1, None))})
    monkeypatch.setitem(sys.modules, "esphome", type("esphome", (), {"espota2": module}))
    monkeypatch.setenv("OTA_PASSWORD", "s3cret-value")
    monkeypatch.setenv("SOURCE_CHECKED", SHA)
    monkeypatch.setenv("CONTROLLER_IP", NETWORK["CONTROLLER_IP"])
    argv = ["firmware_release.py", "flash", "--root", str(tmp_path), "--staged", str(staged), "--revision", SHA]
    monkeypatch.setattr(sys, "argv", [*argv, "--expected", expected, "--public-key", str(public)])
    assert release.main() == 64
    out = capsys.readouterr()
    assert len(calls) == 1  # one attempt, no retry
    assert out.out == "" and "OTA transport failed" in out.err


@pytest.mark.parametrize("mark", [None, "", "c" * 40])
def test_a_flash_job_of_an_older_helper_is_refused_before_the_transport(signed, monkeypatch, mark):
    """An old checkout copies the template's empty value: it checked neither the source nor the preflight."""
    directory, expected, public = signed
    monkeypatch.setitem(sys.modules, "esphome", None)
    monkeypatch.delenv("SOURCE_CHECKED", raising=False)
    if mark is not None:
        monkeypatch.setenv("SOURCE_CHECKED", mark)
    with pytest.raises(ValueError, match="did not check its source"):
        release.finish(directory, SHA, expected, public, True, directory.parent)


def test_verify_job_has_no_ota_credential_and_is_selected_by_deny_egress():
    docs = list(yaml.safe_load_all((COMPONENT / "firmware-flasher.yaml").read_text()))
    template = next(d for d in docs if d["kind"] == "CronJob")
    job = jobs.make_job(template, "verify", SHA, "b" * 64, "firmware-verify-fixture")
    pod = job["spec"]["template"]
    assert pod["metadata"]["labels"]["app.kubernetes.io/component"] == "firmware-artifact-verifier"
    for c in pod["spec"]["initContainers"] + pod["spec"]["containers"]:
        assert not any("secretKeyRef" in e.get("valueFrom", {}) for e in c.get("env", []))
    policy = next(d for d in docs if d["metadata"]["name"] == "firmware-verifier-deny-egress")
    assert policy["spec"]["podSelector"]["matchLabels"] == {"app.kubernetes.io/component": "firmware-artifact-verifier"}
    assert policy["spec"]["egress"] == []


@pytest.mark.parametrize("action", ["verify", "flash"])
def test_release_jobs_require_live_withdrawal_storage_including_rollback(action):
    docs = list(yaml.safe_load_all((COMPONENT / "firmware-flasher.yaml").read_text()))
    template = next(d for d in docs if d["kind"] == "CronJob")
    mount = {"name": "artifacts", "mountPath": "/artifacts", "readOnly": True}
    job = jobs.make_job(template, action, SHA, "b" * 64, "firmware-rollback-fixture")
    pod = job["spec"]["template"]["spec"]
    assert mount in pod["containers"][0]["volumeMounts"]
    assert mount in pod["initContainers"][0]["volumeMounts"]
    template["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["volumeMounts"].remove(mount)
    with pytest.raises(ValueError, match="sync release tooling"):
        jobs.make_job(template, action, SHA, "b" * 64, "firmware-rollback-fixture")


def test_only_a_flash_gets_the_second_network_card():
    """The attachment has one fixed address: a Job that contacts no device must never hold it."""
    templates = {}
    for part in ("builder", "flasher"):
        docs = yaml.safe_load_all((COMPONENT / f"firmware-{part}.yaml").read_text())
        templates[part] = next(d for d in docs if d["kind"] == "CronJob")
    original = json.dumps(templates, sort_keys=True)

    def network(pod):
        return pod["metadata"].get("annotations", {}), pod["spec"].get("nodeSelector", {})

    def job(part, action):
        return jobs.make_job(templates[part], action, SHA, "b" * 64, "firmware-network-fixture")["spec"]["template"]

    flash = job("flasher", "flash")
    assert network(flash) == (
        {"k8s.v1.cni.cncf.io/networks": "verdify-firmware-flasher-vlan10"},
        {"verdify.io/firmware-network-ready": "true"},
    )
    for container in flash["spec"]["initContainers"] + flash["spec"]["containers"]:
        assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert not flash["spec"].get("hostNetwork")
    others = (
        job("flasher", "verify"),
        job("builder", "build"),
        jobs.make_inspect_pod(templates["flasher"], "firmware-network-fixture"),
    )
    for pod in others:
        assert network(pod) == ({}, {})
        assert "cni.cncf.io" not in json.dumps(pod) and "firmware-network-ready" not in json.dumps(pod)
    assert json.dumps(templates, sort_keys=True) == original


def test_build_job_binds_compiler_and_signer_to_same_reviewed_revision():
    docs = list(yaml.safe_load_all((COMPONENT / "firmware-builder.yaml").read_text()))
    template = next(d for d in docs if d["kind"] == "CronJob")
    job = jobs.make_job(template, "build", SHA, "", "firmware-build-fixture")
    pod = job["spec"]["template"]["spec"]
    for c in pod["initContainers"] + pod["containers"]:
        assert next(e["value"] for e in c["env"] if e["name"] == "FW_REVISION") == SHA
    assert not any(v["name"] == "signing" for v in pod["initContainers"][0]["volumeMounts"])


@pytest.mark.parametrize("revision,expected", [("main", "b" * 64), (SHA, ""), (SHA, "b" * 63)])
def test_job_rejects_mutable_source_or_missing_review_digest(revision, expected):
    with pytest.raises(ValueError):
        jobs.make_job({}, "verify", revision, expected, "firmware-refusal-fixture")


def cpp_string(value: bytes) -> bytes:
    """A C literal the way ESPHome's cpp_string_escape writes it: unsafe bytes as three-digit octal."""
    safe = (bytes([b]) if 32 <= b < 127 and b not in b'"\\' else b"\\%03o" % b for b in value)
    return b'"' + b"".join(safe) + b'"'


CREDENTIALS = {
    "WIFI_SSID": 'devices."quoted" net',
    "WIFI_PASSWORD": "pa$$w\\ord: #1 'x' {y} \u00e9",
    "OTA_PASSWORD": "ota-\t-tab-\U0001f331",
    "API_ENCRYPTION_KEY": base64.b64encode(bytes(range(32))).decode(),
}


def generated_main(credentials=CREDENTIALS, wrapped=False, **literals) -> bytes:
    """What ESPHome generates; since 2026.12 the Wi-Fi literals are wrapped in ESPHOME_F()."""
    lines = [b"#include <esphome.h>"]
    for accessor, setter, name in (
        (b".", "set_ssid", "WIFI_SSID"),
        (b".", "set_password", "WIFI_PASSWORD"),
        (b"->", "set_auth_password", "OTA_PASSWORD"),
    ):
        for value in literals.get(setter, [credentials[name].encode()]):
            text = cpp_string(value)
            if wrapped and name.startswith("WIFI_"):
                text = b"ESPHOME_F(" + text + b")"
            lines.append(b"  id" + accessor + setter.encode() + b"(" + text + b");")
    return b"\n".join(lines) + b"\n"


API_BYTES = base64.b64decode(CREDENTIALS["API_ENCRYPTION_KEY"])


def generated_api(value=API_BYTES, name=b"noise_psk") -> bytes:
    """What ESPHome generates for the API input: one global array, for the OTA component and for the API."""
    items = ", ".join(str(b) for b in value).encode()
    return (
        b"static constexpr uint8_t " + name + b"[] PROGMEM = {" + items + b"};\n"
        b"  esphome_esphomeotacomponent_id->set_noise_psk(" + name + b");\n"
        b"  ha_api->set_noise_psk(" + name + b");\n"
    )


def image_of(*values: bytes) -> bytes:
    return b"\xe9firmware\0" + b"\0pad\0".join(values) + b"\0tail"


def write_build(tmp_path, main: bytes, image: bytes):
    main_cpp, binary = tmp_path / "main.cpp", tmp_path / "firmware.ota.bin"
    main_cpp.write_bytes(main)
    binary.write_bytes(image)
    return main_cpp, binary


@pytest.mark.parametrize(
    "value",
    [
        'quo"te',
        "back\\slash\\",
        "$fw_version ${x} $$",
        ": # comment",
        "'single' {flow} [seq] !tag &anchor *alias %d",
        " leading and trailing ",
        "new\nline\ttab\r",
        "del\x7f c1\x85\x9f",
        "caf\u00e9 \U0001f331",
    ],
)
def test_secrets_yaml_loads_back_exactly_and_is_private(tmp_path, value):
    path = tmp_path / "secrets.yaml"
    api = CREDENTIALS["API_ENCRYPTION_KEY"]  # The one input with a fixed form.
    environ = {**dict.fromkeys(release.SECRET_KEYS.values(), value), "API_ENCRYPTION_KEY": api, **NETWORK}
    release.write_secrets(path, environ)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert yaml.safe_load(path.read_text()) == {
        **dict.fromkeys(release.SECRET_KEYS, value),
        "api_encryption_key": api,
        **NETWORK_YAML,
    }
    # Never overwrites a file it did not create.
    with pytest.raises(OSError):
        release.write_secrets(path, environ)


def test_secrets_yaml_refuses_an_absent_credential_and_names_only_the_variable(tmp_path, monkeypatch, capsys):
    # An empty OTA password would compile a device with no OTA authentication.
    environ = {**dict.fromkeys(release.SECRET_KEYS.values(), "s3cret-value"), **NETWORK}
    environ["OTA_PASSWORD"] = ""
    path = tmp_path / "secrets.yaml"
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["firmware_release.py", "secrets-yaml", "--output", str(path)])
    assert release.main() == 64
    assert not path.exists()
    captured = capsys.readouterr()
    assert "OTA_PASSWORD absent" in captured.err and "s3cret-value" not in captured.err + captured.out


def test_c_string_bytes_reads_what_esphome_and_a_compiler_would():
    assert release.c_string_bytes(cpp_string(b'a"b\\c\xc3\xa9\x01')) == b'a"b\\c\xc3\xa9\x01'
    assert release.c_string_bytes(rb'"\n\t\x41\101\?\""') == b'\n\tAA?"'
    with pytest.raises(ValueError, match="unsupported escape"):
        release.c_string_bytes(rb'"\q"')


@pytest.mark.parametrize("wrapped", [False, True], ids=["plain", "ESPHOME_F"])
def test_check_credentials_passes_a_faithful_build_and_reports_no_value(tmp_path, wrapped):
    encoded = [value.encode() for value in CREDENTIALS.values()]
    main_cpp, binary = write_build(tmp_path, generated_main(wrapped=wrapped), image_of(*encoded))
    report = release.check_credentials(main_cpp, binary, CREDENTIALS)
    assert report == {
        setter: {"literals": 1, "equals_secret": True, "in_binary": 1} for setter in release.CREDENTIAL_SETTERS
    }
    assert not any(value in json.dumps(report) for value in CREDENTIALS.values())


@pytest.mark.parametrize(
    "main,image_values",
    [
        # The shape YAML and substitution mangling leaves: the literal is not the Secret.
        (generated_main(set_password=[b"mangled"]), [b"mangled", b'devices."quoted" net']),
        (generated_main(wrapped=True, set_password=[b"mangled"]), [b"mangled", b'devices."quoted" net']),
        # Any other expression around the literal is not one this check knows.
        (generated_main(wrapped=True).replace(b"ESPHOME_F(", b"OTHER("), None),
        (generated_main(wrapped=True).replace(b'"));', b'");'), None),
        # A second network or an absent setter is not the one credential this device joins with.
        (generated_main(set_ssid=[b'devices."quoted" net', b"other"]), None),
        (generated_main(set_auth_password=[]), None),
        # The literal is right, the binary does not carry it.
        (generated_main(), [b"unrelated"]),
    ],
)
def test_check_credentials_refuses_before_archive_and_stays_value_blind(tmp_path, main, image_values):
    values = image_values or [value.encode() for value in CREDENTIALS.values()]
    main_cpp, binary = write_build(tmp_path, main, image_of(*values))
    with pytest.raises(ValueError, match="compile-time credential check failed") as refused:
        release.check_credentials(main_cpp, binary, CREDENTIALS)
    for secret in (*CREDENTIALS.values(), "mangled", "other"):
        assert secret not in str(refused.value)


def test_check_credentials_command_reports_and_refuses_with_its_exit_code(tmp_path, monkeypatch, capsys):
    encoded = [value.encode() for value in CREDENTIALS.values()]
    main_cpp, binary = write_build(tmp_path, generated_main() + generated_api(), image_of(*encoded, API_BYTES))
    for name, value in CREDENTIALS.items():
        monkeypatch.setenv(name, value)
    argv = ["firmware_release.py", "check-credentials", "--main-cpp", str(main_cpp), "--binary", str(binary)]
    monkeypatch.setattr("sys.argv", argv)
    assert release.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["set_auth_password"]["equals_secret"] is True
    assert report["set_noise_psk"] == {"calls": 2, "api_calls": 1, "equals_secret": True, "in_binary": 1}
    # The API input alone is wrong: the command the builder runs before the signature still stops.
    binary.write_bytes(image_of(*encoded))
    assert release.main() == 64
    assert "compile-time API input check failed" in capsys.readouterr().err
    binary.write_bytes(image_of(b"unrelated"))
    assert release.main() == 64
    captured = capsys.readouterr()
    assert "compile-time credential check failed" in captured.err
    assert not any(value in captured.out + captured.err for value in CREDENTIALS.values())


OTHER_API_BYTES = bytes(range(100, 132))


def assert_no_api_value(text):
    for value in (API_BYTES, OTHER_API_BYTES):
        assert base64.b64encode(value).decode() not in text
        assert ", ".join(map(str, value[:4])) not in text


@pytest.mark.parametrize(
    "generated,compiled",
    [
        pytest.param(generated_api(OTHER_API_BYTES), OTHER_API_BYTES, id="the other field was compiled in"),
        pytest.param(b"", API_BYTES, id="no API input"),
        pytest.param(generated_api() + generated_api(OTHER_API_BYTES, b"noise_psk_2"), API_BYTES, id="two inputs"),
        pytest.param(generated_api(API_BYTES[:31]), API_BYTES, id="short array"),
        pytest.param(generated_api().replace(b"{0, 1", b"{0, 999"), API_BYTES, id="not a byte"),
        pytest.param(b"ha_api->set_noise_psk(noise_psk);\n", API_BYTES, id="no array"),
        pytest.param(generated_api().replace(b"psk(noise_psk)", b"psk(f(noise_psk))"), API_BYTES, id="unknown form"),
        pytest.param(generated_api(), OTHER_API_BYTES, id="not in the binary"),
        pytest.param(generated_api().replace(b"ha_api->", b"another->"), API_BYTES, id="not for the API"),
        pytest.param(
            generated_api() + b"static constexpr uint8_t noise_psk_2[] PROGMEM = {1, 2};\n"
            b"another->set_noise_psk(noise_psk_2);\n",
            API_BYTES,
            id="one component got another input",
        ),
    ],
)
def test_the_api_input_check_refuses_a_missing_or_wrong_input_without_its_value(tmp_path, generated, compiled):
    main_cpp, binary = write_build(tmp_path, generated_main() + generated, image_of(compiled))
    with pytest.raises(ValueError, match="compile-time API input check failed") as refused:
        release.check_api_input(main_cpp, binary, CREDENTIALS)
    assert_no_api_value(str(refused.value))


@pytest.mark.parametrize("other_form", [False, True], ids=["decimal", "hex"])
def test_the_api_input_check_passes_the_selected_input(tmp_path, other_form):
    generated = generated_api()
    if other_form:
        items = ", ".join(f"0x{b:02X}" for b in API_BYTES).encode()
        generated = b"static uint8_t const psk_2[] PROGMEM = {" + items + b"};\n"
        generated += b"ota.set_noise_psk(psk_2);\nha_api.set_noise_psk(psk_2);\n"
    main_cpp, binary = write_build(tmp_path, generated, image_of(API_BYTES))
    report = release.check_api_input(main_cpp, binary, CREDENTIALS)
    assert report == {"set_noise_psk": {"calls": 2, "api_calls": 1, "equals_secret": True, "in_binary": 1}}


@pytest.mark.parametrize("value", ["", "not base64!", base64.b64encode(b"short").decode(), "A" * 43 + "="])
def test_a_malformed_api_input_stops_before_the_compile_without_its_value(tmp_path, value):
    environ = {**CREDENTIALS, **NETWORK, "API_ENCRYPTION_KEY": value}
    path = tmp_path / "secrets.yaml"
    with pytest.raises(ValueError, match="API_ENCRYPTION_KEY") as refused:
        release.write_secrets(path, environ)
    assert not path.exists()
    assert not value or value not in str(refused.value)
    with pytest.raises(ValueError, match="API_ENCRYPTION_KEY"):
        release.check_api_input(*write_build(tmp_path, generated_api(), image_of(API_BYTES)), environ)


def parity_tree(tmp_path, running_values):
    candidate, running = "c" * 40, "d" * 40
    (tmp_path / candidate / Path(release.GENERATED_MAIN_CPP).parent).mkdir(parents=True)
    (tmp_path / running).mkdir()
    (tmp_path / candidate / release.GENERATED_MAIN_CPP).write_bytes(generated_main())
    (tmp_path / candidate / "firmware.ota.bin").write_bytes(image_of(*(v.encode() for v in CREDENTIALS.values())))
    (tmp_path / running / "firmware.ota.bin").write_bytes(image_of(*running_values))
    return candidate, running


def test_credential_parity_holds_no_secret_and_reports_only_counts(tmp_path, capsys, monkeypatch):
    candidate, running = parity_tree(tmp_path, [v.encode() for v in CREDENTIALS.values()])
    for name in CREDENTIALS:
        monkeypatch.delenv(name, raising=False)
    argv = ["firmware_release.py", "credential-parity", "--root", str(tmp_path)]
    monkeypatch.setattr("sys.argv", [*argv, "--revision", candidate, "--running", running])
    assert release.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {setter: {"literals": 1, "candidate": 1, "running": 1} for setter in release.CREDENTIAL_SETTERS}


def test_credential_parity_stops_when_the_running_image_lacks_a_candidate_credential(tmp_path):
    candidate, running = parity_tree(tmp_path, [b'devices."quoted" net', b"an older password"])
    with pytest.raises(ValueError, match="credential parity failed") as refused:
        release.credential_parity(tmp_path, candidate, running)
    assert '"running": 0' in str(refused.value)
    assert not any(value in str(refused.value) for value in CREDENTIALS.values())


def test_ota_rotation_parity_requires_a_new_ota_literal_and_unchanged_wifi(tmp_path):
    """#1009: a rotation candidate carries the next OTA password; Wi-Fi must still match."""
    ssid, wifi = (CREDENTIALS[k].encode() for k in ("WIFI_SSID", "WIFI_PASSWORD"))
    candidate, running = parity_tree(tmp_path, [ssid, wifi, b"the old ota password"])
    with pytest.raises(ValueError, match="credential parity failed"):
        release.credential_parity(tmp_path, candidate, running)
    report = release.credential_parity(tmp_path, candidate, running, rotate_ota=True)
    assert report["set_auth_password"] == {"literals": 1, "candidate": 1, "running": 0}
    assert report["ota_rotation"] is True
    assert not any(value in json.dumps(report) for value in CREDENTIALS.values())
    # The same candidate as the running image is not a rotation.
    tmp_same = tmp_path / "same"
    tmp_same.mkdir()
    candidate, running = parity_tree(tmp_same, [v.encode() for v in CREDENTIALS.values()])
    with pytest.raises(ValueError, match="credential parity failed"):
        release.credential_parity(tmp_same, candidate, running, rotate_ota=True)
    # A Wi-Fi change is never covered by a rotation.
    tmp_wifi = tmp_path / "wifi"
    tmp_wifi.mkdir()
    candidate, running = parity_tree(tmp_wifi, [ssid, b"another wifi", b"the old ota password"])
    with pytest.raises(ValueError, match="credential parity failed"):
        release.credential_parity(tmp_wifi, candidate, running, rotate_ota=True)


def indexed_parity_tree(tmp_path, running_values):
    candidate, running = parity_tree(tmp_path, running_values)
    directory = tmp_path / candidate
    main = directory / release.GENERATED_MAIN_CPP
    original = tmp_path / "original.cpp"
    main.rename(original)
    release.archive_source(original, directory / "firmware.ota.bin", directory, CREDENTIALS)
    for name in FIVE - {"firmware.ota.bin"}:
        (directory / name).write_bytes(
            FULL_IMAGE[:0x10000] + (directory / "firmware.ota.bin").read_bytes()
            if name == "firmware.factory.bin"
            else fixture(name)
        )
    release.write_manifest(tmp_path, candidate, "test-only", TOOLCHAIN)
    return candidate, running, release.sha256(directory / "release.json")


def test_archive_omits_all_generated_values_and_preserves_parity(tmp_path):
    result = archive(tmp_path, FIVE, ["firmware/greenhouse.yaml", "firmware/lib/climate_law.h"])
    assert result.returncode == 0, result.stderr
    root = tmp_path / "artifacts"
    directory = root / SHA
    assert (directory / "esphome-storage.json").is_file()
    assert (directory / "project_description.json").is_file()
    for path in directory.rglob("*"):
        if path.is_file() and path.name not in FIVE:
            contents = path.read_bytes()
            for value in CREDENTIALS.values():
                assert value.encode() not in contents
                assert cpp_string(value.encode()) not in contents
                assert hashlib.sha256(value.encode()).hexdigest().encode() not in contents
            assert b"0x17, 0x92, 0x63, 0x49" not in contents
    assert not any(value in result.stdout + result.stderr for value in CREDENTIALS.values())
    assert (tmp_path / "build/greenhouse/src/main.cpp").read_bytes() != release.OMITTED_MAIN_CPP
    assert subprocess.run(["sha256sum", "-c", "SOURCE_SHA256SUMS"], cwd=directory, capture_output=True).returncode == 0
    release.write_manifest(root, SHA, "test-only", TOOLCHAIN)
    expected = release.sha256(directory / "release.json")
    # A new candidate needs only the old running binary, not an old index or source.
    running = "d" * 40
    (root / running).mkdir()
    (root / running / "firmware.ota.bin").write_bytes((directory / "firmware.ota.bin").read_bytes())
    report = release.credential_parity(root, SHA, running, expected=expected)
    assert report == {setter: {"literals": 1, "candidate": 1, "running": 1} for setter in release.CREDENTIAL_SETTERS}


@pytest.mark.parametrize("rotate", [False, True])
@pytest.mark.parametrize("change", ["none", "wifi", "ota"])
def test_indexed_parity_preserves_match_mismatch_and_rotation(tmp_path, rotate, change):
    values = list(CREDENTIALS.values())
    if change != "none":
        values[1 if change == "wifi" else 2] = "different fixture value"
    candidate, running, expected = indexed_parity_tree(tmp_path, [v.encode() for v in values])
    if (rotate and change == "ota") or (not rotate and change == "none"):
        report = release.credential_parity(tmp_path, candidate, running, rotate, expected)
        assert bool(report.get("ota_rotation")) == rotate
    else:
        with pytest.raises(ValueError, match="credential parity failed") as refused:
            release.credential_parity(tmp_path, candidate, running, rotate, expected)
        assert not any(value in str(refused.value) for value in CREDENTIALS.values())
    # Recovery in reverse still uses the old candidate source and the new running binary.
    (tmp_path / running / Path(release.GENERATED_MAIN_CPP).parent).mkdir(parents=True)
    (tmp_path / running / release.GENERATED_MAIN_CPP).write_bytes(generated_main())
    if change == "none":
        assert release.credential_parity(tmp_path, running, candidate)["set_ssid"]["running"] == 1


@pytest.mark.parametrize("change", ["missing", "unsigned", "tampered", "no-reviewed-digest"])
def test_indexed_parity_requires_reviewed_manifest_binding(tmp_path, change):
    candidate, running, expected = indexed_parity_tree(tmp_path, [v.encode() for v in CREDENTIALS.values()])
    directory = tmp_path / candidate
    index = directory / release.CREDENTIAL_LOCATIONS
    if change == "missing":
        index.unlink()
    elif change == "unsigned":
        expected = relist(directory, FIVE)
    elif change == "tampered":
        index.write_text("{}")
    else:
        expected = ""
    with pytest.raises((ValueError, OSError)):
        release.credential_parity(tmp_path, candidate, running, expected=expected)


@pytest.mark.parametrize(
    "change",
    ["zero", "negative", "bool", "beyond", "terminator", "missing-setter", "extra-setter", "duplicate", "invalid-json"],
)
def test_indexed_parity_refuses_invalid_locations_even_with_matching_hash(tmp_path, change):
    candidate, running, _ = indexed_parity_tree(tmp_path, [v.encode() for v in CREDENTIALS.values()])
    directory = tmp_path / candidate
    index = directory / release.CREDENTIAL_LOCATIONS
    data = json.loads(index.read_text())
    entry = data["setters"]["set_ssid"]
    if change == "zero":
        entry["length"] = 0
    elif change == "negative":
        entry["offset"] = -1
    elif change == "bool":
        entry["offset"] = True
    elif change == "beyond":
        entry["offset"] = 10**9
    elif change == "terminator":
        entry["length"] -= 1
    elif change == "missing-setter":
        del data["setters"]["set_ssid"]
    elif change == "extra-setter":
        data["setters"]["unexpected"] = entry
    index.write_text(json.dumps(data))
    if change == "duplicate":
        index.write_text(index.read_text().replace('"offset":', '"offset": 0, "offset":', 1))
    elif change == "invalid-json":
        index.write_text("{invalid")
    expected = relist(directory, SIX)
    with pytest.raises(ValueError, match="credential location"):
        release.credential_parity(tmp_path, candidate, running, expected=expected)


def test_source_archive_checks_before_writing_and_never_copies_a_failed_build(tmp_path):
    main, binary = write_build(tmp_path, generated_main(), image_of(b"unrelated"))
    directory = tmp_path / "archive"
    directory.mkdir()
    with pytest.raises(ValueError, match="compile-time credential check failed"):
        release.archive_source(main, binary, directory, CREDENTIALS)
    assert list(directory.iterdir()) == []


def test_archive_source_cli_reads_local_settings_without_exposing_them(tmp_path, monkeypatch, capsys):
    main, binary = write_build(tmp_path, generated_main(), image_of(*(v.encode() for v in CREDENTIALS.values())))
    settings = tmp_path / "secrets.yaml"
    settings.write_text(
        yaml.safe_dump({key: CREDENTIALS[name] for key, name in release.SECRET_KEYS.items() if name in CREDENTIALS})
    )
    for name in release.SECRET_KEYS.values():
        monkeypatch.delenv(name, raising=False)
    directory = tmp_path / "archive"
    directory.mkdir()
    argv = [
        "firmware_release.py",
        "archive-source",
        "--main-cpp",
        str(main),
        "--binary",
        str(binary),
        "--output",
        str(directory),
        "--secrets-file",
        str(settings),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert release.main() == 0
    assert capsys.readouterr().out == ""
    # A YAML parser error can include source lines: never let those escape either.
    settings.write_text("broken: [\n" + CREDENTIALS["WIFI_PASSWORD"])
    assert release.main() == 64
    output = capsys.readouterr()
    assert "cannot parse local build settings" in output.err
    assert not any(value in output.out + output.err for value in CREDENTIALS.values())


@pytest.mark.parametrize("signed", [SIX], indirect=True)
def test_locations_tampering_is_caught_by_signature_after_rehash(signed):
    directory, _, public = signed
    (directory / release.CREDENTIAL_LOCATIONS).write_text("{}")
    relist(directory, SIX)
    with pytest.raises(ValueError, match="signed payload digest mismatch"):
        release.verify_signature(directory, public)


@pytest.mark.parametrize("action,component", [("build", "firmware-builder.yaml"), ("flash", "firmware-flasher.yaml")])
def test_ota_key_selects_the_rotation_key_and_refuses_others(action, component):
    """#1009: build with ota_password_next, flash with the key the device runs; nothing else."""
    docs = list(yaml.safe_load_all((COMPONENT / component).read_text()))
    template = next(d for d in docs if d["kind"] == "CronJob")
    expected = "" if action == "build" else "b" * 64

    def ota_keys(job):
        pod = job["spec"]["template"]["spec"]
        return {
            e["valueFrom"]["secretKeyRef"]["key"]
            for c in pod.get("initContainers", []) + pod["containers"]
            for e in c.get("env", [])
            if e["name"] == "OTA_PASSWORD"
        }

    assert ota_keys(jobs.make_job(template, action, SHA, expected, "fixture")) == {"ota_password"}
    job = jobs.make_job(template, action, SHA, expected, "fixture", "ota_password_next")
    assert ota_keys(job) == {"ota_password_next"}
    assert job["metadata"]["annotations"]["verdify.io/ota-secret-key"] == "ota_password_next"
    assert ota_keys(jobs.make_job(template, action, SHA, expected, "fixture")) == {"ota_password"}
    with pytest.raises(ValueError, match="invalid OTA key"):
        jobs.make_job(template, action, SHA, expected, "fixture", "wifi_password")


@pytest.mark.parametrize("field", [None, "ESP32_API_KEY", "ESP32_API_KEY_NEXT"])
def test_only_a_staged_release_names_its_field_in_the_manifest_and_the_receipt(tmp_path, monkeypatch, capsys, field):
    directory = tmp_path / SHA
    write_files(directory, SIX)
    argv = ["firmware_release.py", "manifest", "--root", str(tmp_path), "--revision", SHA]
    monkeypatch.setattr("sys.argv", [*argv, "--firmware-version", "test-only", "--toolchain", TOOLCHAIN])
    monkeypatch.setenv("API_KEY_FIELD", "ANOTHER_FIELD")
    assert release.main() == 64 and not (directory / "release.json").exists()
    monkeypatch.setenv("API_KEY_FIELD", field) if field else monkeypatch.delenv("API_KEY_FIELD")
    assert release.main() == 0
    digest = json.loads(capsys.readouterr().out)["manifest_sha256"]
    monkeypatch.setattr(release, "verify_signature", lambda *args: None)
    release.finish(directory, SHA, digest, tmp_path / "unused.pub", False, tmp_path)
    receipt = json.loads(capsys.readouterr().out)
    named = "ESP32_API_KEY_NEXT" if field == "ESP32_API_KEY_NEXT" else None
    assert receipt.get("api_input_field") == named
    assert json.loads((directory / "release.json").read_text()).get("api_input_field") == named


def test_the_helper_and_the_builder_know_the_same_fields():
    assert jobs.API_KEYS == release.API_FIELDS


def job_template(component):
    docs = yaml.safe_load_all((COMPONENT / component).read_text())
    return next(d for d in docs if d["kind"] == "CronJob")


def test_a_staged_api_key_changes_only_the_builders_input():
    template = job_template("firmware-builder.yaml")
    before = json.dumps(template)
    default = jobs.make_job(template, "build", SHA, "", "fixture")
    assert default == jobs.make_job(template, "build", SHA, "", "fixture", api_key="ESP32_API_KEY")
    assert "ESP32_API_KEY_NEXT" not in json.dumps(default) and "verdify.io/api-secret-key" not in json.dumps(default)

    staged = jobs.make_job(template, "build", SHA, "", "fixture", api_key="ESP32_API_KEY_NEXT")
    assert json.dumps(template) == before
    assert staged["metadata"]["annotations"].pop("verdify.io/api-secret-key") == "ESP32_API_KEY_NEXT"
    env = {e["name"]: e for e in staged["spec"]["template"]["spec"]["initContainers"][0]["env"]}
    ref = {"name": "verdify-app-secrets", "key": "ESP32_API_KEY_NEXT"}
    assert env["API_ENCRYPTION_KEY"]["valueFrom"] == {"secretKeyRef": ref}
    assert env["API_KEY_FIELD"]["value"] == "ESP32_API_KEY_NEXT"
    # Exactly these two and nothing else.
    env["API_KEY_FIELD"]["value"] = "ESP32_API_KEY"
    env["API_ENCRYPTION_KEY"]["valueFrom"]["secretKeyRef"]["key"] = "ESP32_API_KEY"
    assert staged == default


@pytest.mark.parametrize("action", ["verify", "flash"])
def test_only_a_build_takes_a_staged_api_key(action):
    template = job_template("firmware-flasher.yaml")
    with pytest.raises(ValueError, match="only a build"):
        jobs.make_job(template, action, SHA, "b" * 64, "fixture", api_key="ESP32_API_KEY_NEXT")


@pytest.mark.parametrize("field", ["", "esp32_api_key_next", "DB_PASSWORD", "ota_password_next"])
def test_no_other_field_is_selected(field):
    with pytest.raises(ValueError, match="invalid API key field"):
        jobs.make_job(job_template("firmware-builder.yaml"), "build", SHA, "", "fixture", api_key=field)


@pytest.mark.parametrize("name", ["API_KEY_FIELD", "API_ENCRYPTION_KEY"])
def test_a_builder_template_without_the_staged_input_is_refused_but_still_builds_the_default(name):
    template = job_template("firmware-builder.yaml")
    builder = template["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]
    builder["env"] = [e for e in builder["env"] if e["name"] != name]
    with pytest.raises(ValueError, match="sync release tooling"):
        jobs.make_job(template, "build", SHA, "", "fixture", api_key="ESP32_API_KEY_NEXT")
    jobs.make_job(template, "build", SHA, "", "fixture")


def test_verify_receipt_carries_the_elf_hash_the_c1_pin_needs(signed, tmp_path, capsys):
    directory, expected, public = signed
    staged = tmp_path / "staged"
    staged.mkdir()
    release.stage(tmp_path, SHA, expected, staged)
    release.finish(staged, SHA, expected, public, flash=False, root=tmp_path)
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["elf_sha256"] == release.sha256(directory / "firmware.elf")


def test_inspect_pod_is_read_only_and_can_reach_nothing():
    docs = list(yaml.safe_load_all((COMPONENT / "firmware-flasher.yaml").read_text()))
    template = next(d for d in docs if d["kind"] == "CronJob")
    original = json.dumps(template, sort_keys=True)
    pod = jobs.make_inspect_pod(template, "firmware-inspect-fixture")
    assert json.dumps(template, sort_keys=True) == original
    assert pod["kind"] == "Pod" and pod["metadata"]["namespace"] == "verdify-prod"
    assert pod["metadata"]["labels"]["app.kubernetes.io/component"] == "firmware-artifact-verifier"
    spec = pod["spec"]
    assert spec["automountServiceAccountToken"] is False and spec["activeDeadlineSeconds"] == 300
    assert "initContainers" not in spec and [c["name"] for c in spec["containers"]] == ["inspect"]
    container = spec["containers"][0]
    assert not any("valueFrom" in e for e in container["env"])
    assert {"name": "artifacts", "mountPath": "/artifacts", "readOnly": True} in container["volumeMounts"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    claims = [v["persistentVolumeClaim"] for v in spec["volumes"] if "persistentVolumeClaim" in v]
    assert claims == [{"claimName": "verdify-firmware-artifacts", "readOnly": True}]
    assert not any("secret" in v for v in spec["volumes"])
    with pytest.raises(ValueError):
        jobs.make_inspect_pod(template, "")


class FakeCluster:
    """Answers the helper's kubectl calls; records every call without a cluster."""

    def __init__(self, live, pin=""):
        self.live, self.pin, self.calls, self.writes = live, pin, [], []

    def check_output(self, argv, text=None):
        self.calls.append(argv)
        return (self.live if "psql" in argv else self.pin) + "\n"

    def run(self, argv, input=None, text=None, check=None):  # noqa: A002 - subprocess's own keyword
        self.calls.append(argv)
        self.writes.append(argv)
        self.pin = input.strip()


def test_pin_writes_atomically_and_reads_back(monkeypatch):
    cluster = FakeCluster("2026.11.3.0435.5e24d07c")
    monkeypatch.setattr(jobs, "subprocess", cluster)
    receipt = jobs.pin_expected_version(["kubectl"], "2026.11.3.0435.5e24d07c", submit=True)
    assert receipt["written"] is True and cluster.pin == "2026.11.3.0435.5e24d07c"
    write = cluster.writes[0]
    assert write[write.index("--") - 3 : write.index("--")] == ["deploy/verdify-ingestor", "-c", "ingestor"]
    assert write[-1] == (
        "cat > /srv/verdify/state/.expected-firmware-version.tmp "
        "&& mv /srv/verdify/state/.expected-firmware-version.tmp /srv/verdify/state/expected-firmware-version"
    )
    assert cluster.calls[-1][-2:] == ["cat", "/srv/verdify/state/expected-firmware-version"]


@pytest.mark.parametrize("pod", ["verdify-db-0", "verdify-db-1"])
def test_pin_without_submit_reads_the_statefulset_pod(monkeypatch, pod):
    versions = {pod: "2026.11.3.0435.5e24d07c"}
    cluster = FakeCluster(versions[pod])

    def lookup(argv, text):
        target = argv[argv.index("exec") + 1]
        assert argv[argv.index("exec") + 2 :][:4] == ["-c", "postgres", "--", "psql"]
        return versions[pod if target == "statefulset/verdify-db" else target] + "\n"

    monkeypatch.setattr(cluster, "check_output", lookup)
    monkeypatch.setattr(jobs, "subprocess", cluster)
    assert jobs.pin_expected_version(["kubectl"], versions[pod], submit=False)["written"] is False
    assert cluster.writes == []


def test_pin_failed_database_lookup_never_guesses_a_pod_or_writes(monkeypatch):
    cluster = FakeCluster("unused")

    def unavailable(argv, text):
        cluster.calls.append(argv)
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(cluster, "check_output", unavailable)
    monkeypatch.setattr(jobs, "subprocess", cluster)
    with pytest.raises(subprocess.CalledProcessError):
        jobs.pin_expected_version(["kubectl"], "2026.11.3.0435.5e24d07c", submit=True)
    assert len(cluster.calls) == 1
    assert "statefulset/verdify-db" in cluster.calls[0]
    assert cluster.writes == []


@pytest.mark.parametrize("live", ["2026.10.2.0637.620a218a-wifi-bound", ""])
def test_pin_refuses_a_version_the_controller_does_not_report(monkeypatch, live):
    cluster = FakeCluster(live)
    monkeypatch.setattr(jobs, "subprocess", cluster)
    with pytest.raises(ValueError, match="pin refused"):
        jobs.pin_expected_version(["kubectl"], "2026.11.3.0435.5e24d07c", submit=True)
    assert cluster.writes == []


@pytest.mark.parametrize("version", ["", "a b", "x;rm -rf /", "-flag", "a" * 129])
def test_pin_refuses_a_malformed_version_before_any_call(monkeypatch, version):
    cluster = FakeCluster(version)
    monkeypatch.setattr(jobs, "subprocess", cluster)
    with pytest.raises(ValueError, match="invalid firmware version"):
        jobs.pin_expected_version(["kubectl"], version, submit=True)
    assert cluster.calls == []
