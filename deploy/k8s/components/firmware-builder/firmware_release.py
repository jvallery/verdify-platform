#!/usr/bin/env python3
"""Bound archived firmware to an exact source and reviewed signed manifest.

The flash Pod stages immutable private copies, verifies the manifest with cosign,
then runs this verifier again immediately before the optional OTA call. The build
Pod writes secrets.yaml here and checks its compile-time credentials, value-blind.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

# A release built before the archive kept the full image names exactly these four, and stays usable as a way back.
OLD_FILES = ("firmware.ota.bin", "firmware.bin", "firmware.elf", "firmware.map")
# Full images preceded the value-free source index; both older sets remain valid.
FULL_IMAGE_FILES = (*OLD_FILES, "firmware.factory.bin")
CREDENTIAL_LOCATIONS = "credential-locations.json"
FILES = (*FULL_IMAGE_FILES, CREDENTIAL_LOCATIONS)
SCHEMA = "verdify.firmware-release/v1"
MAX_MANIFEST = 65536
WITHDRAWAL_MARKER = "WITHDRAWN"
# D19 (2026-11-06): the repo moved from VerdifyConsultancy to jvallery. New manifests name the
# new URL; manifests built and reviewed before the transfer still verify.
SOURCE_REPOSITORY = "https://github.com/jvallery/verdify-platform"
ACCEPTED_SOURCE_REPOSITORIES = frozenset({SOURCE_REPOSITORY, "https://github.com/VerdifyConsultancy/verdify-platform"})
# secrets.yaml key -> the builder's environment variable.
SECRET_KEYS = {
    "wifi_ssid": "WIFI_SSID",
    "wifi_password": "WIFI_PASSWORD",
    "ota_password": "OTA_PASSWORD",
    "api_encryption_key": "API_ENCRYPTION_KEY",
}
# The controller's own network settings: not secret, but kept outside the public repository
# (ConfigMap verdify-controller-network), so the firmware reads them from secrets.yaml too.
NETWORK_KEYS = {
    "controller_ip": "CONTROLLER_IP",
    "controller_gateway": "CONTROLLER_GATEWAY",
    "controller_dns": "CONTROLLER_DNS",
    "controller_ntp_1": "CONTROLLER_NTP_1",
    "controller_ntp_2": "CONTROLLER_NTP_2",
}
# ESPHome setter in the generated main.cpp -> the environment variable it must carry.
CREDENTIAL_SETTERS = {"set_ssid": "WIFI_SSID", "set_password": "WIFI_PASSWORD", "set_auth_password": "OTA_PASSWORD"}
# The API input is no string in main.cpp: ESPHome decodes it to one byte array and passes that to this setter, of the
# API component (its id in greenhouse.yaml) and of the OTA component, which inherits it.
API_SETTER = "set_noise_psk"
API_COMPONENT = b"ha_api"
# The verdify-app-secrets fields it may come from (scripts/firmware-release-job.py --api-key). The first is the default.
API_FIELDS = ("ESP32_API_KEY", "ESP32_API_KEY_NEXT")
API_INPUT = "API_ENCRYPTION_KEY"
API_INPUT_BYTES = 32
GENERATED_MAIN_CPP = "generated-src/firmware/.esphome/build/greenhouse/src/main.cpp"
OMITTED_MAIN_CPP = b"// Generated main.cpp omitted from archive; use the source snapshot and ELF for diagnostics.\n"
LOCATIONS_SCHEMA = "verdify.firmware-credential-locations/v1"
C_ESCAPES = {
    b"a": b"\a",
    b"b": b"\b",
    b"f": b"\f",
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"v": b"\v",
    b"\\": b"\\",
    b'"': b'"',
    b"'": b"'",
    b"?": b"?",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def exact_sha(value: str, length: int) -> str:
    if not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
        raise ValueError(f"expected {length}-character lowercase SHA")
    return value


def regular(path: Path) -> None:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"regular file required: {path.name}")


def release_directory(root: Path, revision: str) -> Path:
    exact_sha(revision, 40)
    regular_root = root.resolve(strict=True)
    directory = root / revision
    if directory.is_symlink() or directory.resolve(strict=True).parent != regular_root:
        raise ValueError("release directory escapes artifact root")
    return directory


def available_release(root: Path, revision: str) -> Path:
    """Require readable release storage and no withdrawal entry, regardless of its contents.

    Enumerating the directory distinguishes an absent marker from inaccessible
    storage. A broken symlink, directory or unreadable marker still withdraws it.
    No marker contents are read or printed.
    """
    directory = release_directory(root, revision)
    with os.scandir(directory) as entries:
        if any(entry.name == WITHDRAWAL_MARKER for entry in entries):
            raise ValueError(f"release {revision} is withdrawn ({WITHDRAWAL_MARKER})")
    return directory


def yaml_double_quoted(value: str) -> str:
    """One ASCII-only YAML double-quoted scalar that loads back as exactly ``value``."""
    out = ['"']
    for character in value:
        code = ord(character)
        if character in '"\\':
            out.append("\\" + character)
        elif 0x20 <= code < 0x7F:
            out.append(character)
        elif code <= 0xFFFF:
            out.append(f"\\u{code:04x}")
        else:
            out.append(f"\\U{code:08x}")
    out.append('"')
    return "".join(out)


def controller_network(environ: Mapping[str, str]) -> dict[str, str]:
    """The controller's network settings, refused unless they can work together.

    Like a Wi-Fi mismatch, a wrong address is a failure an OTA rollback cannot reach.
    """
    values = {}
    for key, name in NETWORK_KEYS.items():
        try:
            address = ipaddress.IPv4Address(environ.get(name, ""))
        except ValueError:
            raise ValueError(f"{name} is not an IPv4 address") from None
        if address.is_unspecified or address.is_multicast or address.is_loopback:
            raise ValueError(f"{name} is not a host address")
        values[key] = str(address)
    subnet = ipaddress.ip_network(values["controller_ip"] + "/24", strict=False)
    gateway = ipaddress.ip_address(values["controller_gateway"])
    if gateway not in subnet or values["controller_gateway"] == values["controller_ip"]:
        raise ValueError("CONTROLLER_GATEWAY is not another host on the controller's /24")
    return values


def api_input(environ: Mapping[str, str]) -> bytes:
    """The bytes ESPHome compiles for the API input, refused by its rules without naming the value."""
    try:
        value = base64.b64decode(environ.get(API_INPUT, ""), validate=True)
    except (binascii.Error, ValueError):
        value = b""
    if len(value) != API_INPUT_BYTES or not any(value):
        raise ValueError(f"{API_INPUT} is absent or not base64 of {API_INPUT_BYTES} bytes that are not all zero")
    return value


def write_secrets(path: Path, environ: Mapping[str, str]) -> None:
    """Write secrets.yaml from the environment with real escaping. Values never reach a log."""
    lines = [f"{key}: {yaml_double_quoted(value)}\n" for key, value in controller_network(environ).items()]
    for key, name in SECRET_KEYS.items():
        if not environ.get(name):
            raise ValueError(f"{name} absent")
        lines.append(f"{key}: {yaml_double_quoted(environ[name])}\n")
    # Before ESPHome reads the file: its message about a malformed value may quote the value.
    api_input(environ)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as stream:
        stream.writelines(lines)


def c_string_bytes(literal: bytes) -> bytes:
    """The bytes one C string literal stands for (ESPHome writes unsafe bytes as octal escapes)."""

    def one(match: re.Match[bytes]) -> bytes:
        body = match.group(1)
        if body[:1] == b"x":
            return bytes([int(body[1:], 16) & 0xFF])
        if body[:1].isdigit():
            return bytes([int(body, 8) & 0xFF])
        if body not in C_ESCAPES:
            raise ValueError("unsupported escape in a generated literal")
        return C_ESCAPES[body]

    return re.sub(rb"\\(x[0-9A-Fa-f]+|[0-7]{1,3}|.)", one, literal[1:-1], flags=re.S)


def setter_literals(source: bytes, setter: str) -> list[bytes]:
    # Since 2026.12 ESPHome writes the Wi-Fi ones as ESPHOME_F("..."), which is the plain literal on the ESP32.
    text = rb'"(?:[^"\\]|\\.)*"'
    pattern = rb"(?:\.|->)" + setter.encode() + rb"\((ESPHOME_F\()?(" + text + rb")(?(1)\))\);"
    return [c_string_bytes(literal) for _, literal in re.findall(pattern, source, flags=re.S)]


def check_credentials(main_cpp: Path, binary: Path, environ: Mapping[str, str]) -> dict:
    """Prove, value-blind, that each compile-time credential reached main.cpp intact and is in the binary.

    A Wi-Fi mismatch is the one failure an OTA rollback cannot reach, so the build stops here,
    before the archive and the signature. The report holds only setter names, counts and booleans.
    """
    source, image = main_cpp.read_bytes(), binary.read_bytes()
    report = {}
    for setter, name in CREDENTIAL_SETTERS.items():
        literals = setter_literals(source, setter)
        expected = os.fsencode(environ.get(name, ""))
        report[setter] = {
            "literals": len(literals),
            "equals_secret": bool(expected) and literals == [expected],
            "in_binary": image.count(expected + b"\0") if expected else 0,
        }
    if not all(entry["equals_secret"] and entry["in_binary"] for entry in report.values()):
        raise ValueError("compile-time credential check failed: " + json.dumps(report, sort_keys=True))
    return report


def byte_arrays(source: bytes, setter: str) -> list[tuple[bytes, bytes]]:
    """The object and the byte array of each call of the setter. An argument that is no single plain array gives b""."""
    arrays = []
    for owner, name in re.findall(rb"(\w*)(?:\.|->)" + setter.encode() + rb"\(([^;]*)\);", source):
        declared = re.findall(
            rb"\buint8_t (?:const )?" + re.escape(name) + rb"\[\] PROGMEM = \{([0-9A-Fa-fxX,\s]*)\};", source
        )
        try:
            (body,) = declared
            arrays.append((owner, bytes(int(item, 0) for item in body.decode("ascii").split(","))))
        except ValueError:
            arrays.append((owner, b""))
    return arrays


def check_api_input(main_cpp: Path, binary: Path, environ: Mapping[str, str]) -> dict:
    """Prove, value-blind, that the API component got the selected input, that no component got another, and that the
    binary carries it.

    Separate from CREDENTIAL_SETTERS, which also fixes the location index and the parity check of signed releases:
    a way back that was signed before this check stays usable.
    """
    expected = api_input(environ)
    calls = byte_arrays(main_cpp.read_bytes(), API_SETTER)
    entry = {
        "calls": len(calls),
        "api_calls": sum(owner == API_COMPONENT for owner, _ in calls),
        "equals_secret": bool(calls) and all(value == expected for _, value in calls),
        "in_binary": binary.read_bytes().count(expected),
    }
    report = {API_SETTER: entry}
    if not (entry["api_calls"] == 1 and entry["equals_secret"] and entry["in_binary"]):
        raise ValueError("compile-time API input check failed: " + json.dumps(report, sort_keys=True))
    return report


def archive_source(main_cpp: Path, binary: Path, directory: Path, environ: Mapping[str, str]) -> None:
    """Keep only locations in the image, after the compile-time check passes.

    Do not copy any generated main.cpp text: resolved configuration comments and
    byte-array initializers can carry values independently of the string setters.
    """
    check_credentials(main_cpp, binary, environ)
    source, image = main_cpp.read_bytes(), binary.read_bytes()
    setters = {}
    for setter in CREDENTIAL_SETTERS:
        (value,) = setter_literals(source, setter)
        setters[setter] = {"offset": image.index(value + b"\0"), "length": len(value)}
    locations = {"schema": LOCATIONS_SCHEMA, "setters": setters}
    with (directory / CREDENTIAL_LOCATIONS).open("x") as stream:
        json.dump(locations, stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
    target = directory / GENERATED_MAIN_CPP
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        stream.write(OMITTED_MAIN_CPP)


def indexed_literals(directory: Path, image: bytes) -> dict[str, list[bytes]]:
    path = directory / CREDENTIAL_LOCATIONS
    regular(path)
    if path.stat().st_size > MAX_MANIFEST:
        raise ValueError("invalid credential locations")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate credential location field")
            result[key] = value
        return result

    try:
        locations = json.loads(path.read_bytes(), object_pairs_hook=unique)
    except (ValueError, UnicodeError):
        raise ValueError("invalid credential locations") from None
    if (
        not isinstance(locations, dict)
        or set(locations) != {"schema", "setters"}
        or locations["schema"] != LOCATIONS_SCHEMA
        or not isinstance(locations["setters"], dict)
        or set(locations["setters"]) != set(CREDENTIAL_SETTERS)
    ):
        raise ValueError("invalid credential locations")
    result = {}
    for setter, entry in locations["setters"].items():
        if not isinstance(entry, dict) or set(entry) != {"offset", "length"}:
            raise ValueError("invalid credential location")
        offset, length = entry["offset"], entry["length"]
        if (
            type(offset) is not int
            or type(length) is not int
            or offset < 0
            or length <= 0
            or offset + length >= len(image)
            or image[offset + length] != 0
            or b"\0" in image[offset : offset + length]
        ):
            raise ValueError("invalid credential location bounds or terminator")
        result[setter] = [image[offset : offset + length]]
    return result


def credential_parity(root: Path, candidate: str, running: str, rotate_ota: bool = False, expected: str = "") -> dict:
    """Value-blind pre-flash check: the running image already carries the candidate's credentials.

    Holds no Secret: it reads candidate literals through authenticated binary locations
    (or legacy generated source), comparing both images and reporting only counts.
    For new archives, expected is the manifest digest reviewed by the signature step.
    ``rotate_ota`` (#1009) is the one planned exception: the candidate was built with the next OTA
    password, so its set_auth_password literal must be absent from the running image, while both
    Wi-Fi literals still must match.
    """
    candidate_dir, running_dir = release_directory(root, candidate), release_directory(root, running)
    locations = candidate_dir / CREDENTIAL_LOCATIONS
    indexed = locations.exists() or locations.is_symlink()
    if indexed or expected:
        manifest = read_manifest(candidate_dir, candidate, expected)
        if indexed and CREDENTIAL_LOCATIONS not in manifest["files"]:
            raise ValueError("credential locations are not in the reviewed manifest")
        indexed = CREDENTIAL_LOCATIONS in manifest["files"]
    images = {
        "candidate": (candidate_dir / "firmware.ota.bin").read_bytes(),
        "running": (running_dir / "firmware.ota.bin").read_bytes(),
    }
    if indexed:
        values = indexed_literals(candidate_dir, images["candidate"])
    else:
        source = (candidate_dir / GENERATED_MAIN_CPP).read_bytes()
        if source == OMITTED_MAIN_CPP:
            raise ValueError("credential locations missing for omitted source")
        values = {setter: setter_literals(source, setter) for setter in CREDENTIAL_SETTERS}
    report = {}
    for setter in CREDENTIAL_SETTERS:
        literals = values[setter]
        entry = {"literals": len(literals)}
        for label, image in images.items():
            entry[label] = image.count(literals[0] + b"\0") if len(literals) == 1 else 0
        report[setter] = entry

    def passes(setter: str, e: dict) -> bool:
        if rotate_ota and setter == "set_auth_password":
            return e["literals"] == 1 and e["candidate"] > 0 and e["running"] == 0
        return e["literals"] == 1 and e["candidate"] > 0 and e["running"] > 0

    if not all(passes(setter, e) for setter, e in report.items()):
        raise ValueError("credential parity failed: " + json.dumps(report, sort_keys=True))
    if rotate_ota:
        report["ota_rotation"] = True
    return report


def write_manifest(
    root: Path, revision: str, firmware_version: str, toolchain: str, api_field: str = API_FIELDS[0]
) -> dict:
    directory = release_directory(root, revision)
    if api_field not in API_FIELDS:
        raise ValueError("invalid API input field")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", firmware_version):
        raise ValueError("invalid firmware version")
    if not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", toolchain):
        raise ValueError("immutable toolchain reference required")
    files = {}
    for name in FILES:
        path = directory / name
        regular(path)
        if path.stat().st_size == 0:
            raise ValueError("empty build output")
        files[name] = {"sha256": sha256(path), "bytes": path.stat().st_size}
    # The toolchain goes on when it cannot merge the full image, and nobody tries the image before the day it is needed.
    full = (directory / "firmware.factory.bin").read_bytes()
    parts = full[0x1000:0x1001], full[0x8000:0x8002], full[0x10000:]
    if parts != (b"\xe9", b"\xaa\x50", (directory / "firmware.ota.bin").read_bytes()):
        raise ValueError("firmware.factory.bin does not hold the boot loader, the partition table and firmware.ota.bin")
    result = {
        "schema": SCHEMA,
        "source_repository": SOURCE_REPOSITORY,
        "source_revision": revision,
        "firmware_version": firmware_version,
        "device": "greenhouse",
        "toolchain": toolchain,
        "files": files,
    }
    if api_field != API_FIELDS[0]:
        # Signed with the rest: such an image cuts off every client that still uses the default field.
        result["api_input_field"] = api_field
    with (directory / "release.json").open("x") as stream:
        json.dump(result, stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
    return result


def read_manifest(directory: Path, revision: str, expected: str) -> dict:
    exact_sha(revision, 40)
    exact_sha(expected, 64)
    path = directory / "release.json"
    regular(path)
    if path.stat().st_size > MAX_MANIFEST or sha256(path) != expected:
        raise ValueError("reviewed manifest digest mismatch")
    result = json.loads(path.read_text())
    if result.get("schema") != SCHEMA or result.get("source_revision") != revision:
        raise ValueError("release identity mismatch")
    if result.get("device") != "greenhouse":
        raise ValueError("wrong device")
    if result.get("source_repository") not in ACCEPTED_SOURCE_REPOSITORIES:
        raise ValueError("wrong source repository")
    files = result.get("files")
    if not isinstance(files, dict) or set(files) not in (set(FILES), set(FULL_IMAGE_FILES), set(OLD_FILES)):
        raise ValueError("incomplete or unexpected artifact set")
    for name in files:
        entry = files[name]
        if not isinstance(entry, dict) or set(entry) != {"sha256", "bytes"}:
            raise ValueError("malformed artifact descriptor")
        exact_sha(entry["sha256"], 64)
        if type(entry["bytes"]) is not int or not 0 < entry["bytes"] <= 128 * 1024 * 1024:
            raise ValueError("invalid artifact size")
        artifact = directory / name
        regular(artifact)
        if artifact.stat().st_size != entry["bytes"] or sha256(artifact) != entry["sha256"]:
            raise ValueError(f"artifact bytes differ: {name}")
    return result


def stage(root: Path, revision: str, expected: str, destination: Path) -> None:
    source = available_release(root, revision)
    files = read_manifest(source, revision, expected)["files"]
    # Copy into the Pod's private emptyDir. The verifier and uploader never use
    # mutable PVC artifact paths after this point, including the signature bundle.
    # Withdrawal status is deliberately re-read from the PVC before upload.
    if any(destination.iterdir()):
        raise ValueError("staging directory must be empty")
    for name in (*files, "release.json", "release.sigstore.json"):
        path = source / name
        regular(path)
        if path.stat().st_size > 128 * 1024 * 1024:
            raise ValueError("artifact exceeds staging bound")
        shutil.copyfile(path, destination / name)
    read_manifest(destination, revision, expected)


def verify_signature(directory: Path, public_key: Path) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    bundle_path = directory / "release.sigstore.json"
    regular(bundle_path)
    if bundle_path.stat().st_size > MAX_MANIFEST:
        raise ValueError("signature bundle too large")
    bundle = json.loads(bundle_path.read_text())
    if bundle.get("mediaType") != "application/vnd.dev.sigstore.bundle.v0.3+json":
        raise ValueError("unsupported signature bundle")
    payload = (directory / "release.json").read_bytes()
    message = bundle["messageSignature"]
    digest = message["messageDigest"]
    if (
        digest["algorithm"] != "SHA2_256"
        or base64.b64decode(digest["digest"], validate=True) != hashlib.sha256(payload).digest()
    ):
        raise ValueError("signed payload digest mismatch")
    key = serialization.load_pem_public_key(public_key.read_bytes())
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("trusted key must be P-256")
    try:
        key.verify(base64.b64decode(message["signature"], validate=True), payload, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ValueError("firmware signature mismatch") from exc


def finish(directory: Path, revision: str, expected: str, public_key: Path, flash: bool, root: Path) -> None:
    manifest = read_manifest(directory, revision, expected)
    verify_signature(directory, public_key)
    available_release(root, revision)
    if flash and os.environ.get("SOURCE_CHECKED") != revision:
        raise ValueError("this flash Job comes from a helper that did not check its source: update the clone to main")
    if flash:
        # cosign verification is a preceding mandatory initContainer. Device
        # transport is imported only after private-copy byte validation.
        from esphome import espota2

        password = os.environ.get("OTA_PASSWORD")
        if not password:
            raise ValueError("OTA credential absent")
        controller = os.environ.get("CONTROLLER_IP")
        if not controller:
            raise ValueError("CONTROLLER_IP absent")
        rc, _ = espota2.run_ota(
            remote_host=controller,
            remote_port=3232,
            password=password,
            filename=directory / "firmware.ota.bin",
        )
        if rc:
            raise RuntimeError("OTA transport failed")
    receipt = {
        "source_revision": revision,
        "firmware_version": manifest["firmware_version"],
        "manifest_sha256": expected,
        "elf_sha256": manifest["files"]["firmware.elf"]["sha256"],
        "verified_artifact_bytes": True,
        "device_contact": flash,
    }
    if "api_input_field" in manifest:
        receipt["api_input_field"] = manifest["api_input_field"]
    print(json.dumps(receipt, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "secrets-yaml",
            "check-credentials",
            "archive-source",
            "credential-parity",
            "manifest",
            "stage",
            "verify",
            "flash",
            "check-release",
        ),
    )
    parser.add_argument("--root", type=Path, default=Path("/artifacts"))
    parser.add_argument("--staged", type=Path, default=Path("/verified"))
    parser.add_argument("--revision", default=os.environ.get("FW_REVISION", ""))
    parser.add_argument("--expected", default=os.environ.get("EXPECTED_MANIFEST_SHA256", ""))
    parser.add_argument("--firmware-version", default=os.environ.get("FW_VERSION", ""))
    parser.add_argument("--toolchain", default=os.environ.get("FIRMWARE_TOOLCHAIN_IMAGE", ""))
    parser.add_argument("--public-key", type=Path, default=Path("/trust/cosign.pub"))
    parser.add_argument("--output", type=Path, help="secrets-yaml: the file to create")
    parser.add_argument(
        "--secrets-file", type=Path, help="archive-source: local build settings if absent from environment"
    )
    parser.add_argument("--main-cpp", type=Path, help="check-credentials: the generated main.cpp")
    parser.add_argument("--binary", type=Path, help="check-credentials: the compiled firmware.ota.bin")
    parser.add_argument("--running", default="", help="credential-parity: the running image's full source SHA")
    parser.add_argument(
        "--rotate-ota",
        action="store_true",
        help="credential-parity: the candidate carries the next OTA password (#1009); it must differ",
    )
    args = parser.parse_args()
    try:
        if args.action == "secrets-yaml":
            write_secrets(args.output, os.environ)
        elif args.action == "check-credentials":
            report = check_credentials(args.main_cpp, args.binary, os.environ)
            report.update(check_api_input(args.main_cpp, args.binary, os.environ))
            print(json.dumps(report, sort_keys=True))
        elif args.action == "archive-source":
            environ = dict(os.environ)
            if not all(environ.get(name) for name in CREDENTIAL_SETTERS.values()) and args.secrets_file:
                import yaml

                try:
                    settings = yaml.safe_load(args.secrets_file.read_text())
                except yaml.YAMLError:
                    raise ValueError("cannot parse local build settings") from None
                if not isinstance(settings, dict):
                    raise ValueError("invalid local build settings")
                for key, name in SECRET_KEYS.items():
                    if name not in environ and isinstance(settings.get(key), str):
                        environ[name] = settings[key]
            archive_source(args.main_cpp, args.binary, args.output, environ)
        elif args.action == "credential-parity":
            print(
                json.dumps(
                    credential_parity(args.root, args.revision, args.running, args.rotate_ota, args.expected),
                    sort_keys=True,
                )
            )
        elif args.action == "manifest":
            field = os.environ.get("API_KEY_FIELD", API_FIELDS[0])
            write_manifest(args.root, args.revision, args.firmware_version, args.toolchain, field)
            print(
                json.dumps(
                    {
                        "source_revision": args.revision,
                        "manifest_sha256": sha256(args.root / args.revision / "release.json"),
                    }
                )
            )
        elif args.action == "stage":
            stage(args.root, args.revision, args.expected, args.staged)
        elif args.action == "check-release":
            available_release(args.root, args.revision)
            print(json.dumps({"source_revision": args.revision, "withdrawn": False, "device_contact": False}))
        else:
            finish(args.staged, args.revision, args.expected, args.public_key, args.action == "flash", args.root)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
        print(f"firmware release refused: {exc}", file=sys.stderr)
        return 64
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
