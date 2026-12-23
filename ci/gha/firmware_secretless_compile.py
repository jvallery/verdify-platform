import base64
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path

VERSION = "2026.11.1"
IMAGE = "ghcr.io/esphome/esphome@sha256:eb1a5383cb1ce62df8683d7d728deaa5d8d78f0de0c6dccc9e3215cda53a1c6f"
# The one accepted toolchain (#1990): the upstream index the job image is built on. The report
# records it with the installed version.
ACCEPTED_TOOLCHAINS = {VERSION: IMAGE}
# ESPHome 2026.11.1 builds ESP32 with its native ESP-IDF toolchain by default, which runs no
# PlatformIO extra_scripts (so no API correction patch) and ignores platform_version. Select the
# PlatformIO toolchain on the command line until the native build applies the patch (#2084).
TOOLCHAIN_ARGS = {VERSION: ["--toolchain", "platformio"]}
# Printed by firmware/build_api_batch_patch.py when PlatformIO runs it; a compile without it
# built without the reviewed API correction.
PATCH_LINE = "Verified Verdify fallible DeferredBatch/overflow patch for ESPHome{version}"
TARGETS = ("greenhouse", "greenhouse-recovery")
COMPILERS = frozenset(
    prefix + "-" + suffix
    for prefix in ("xtensa-esp-elf", "xtensa-esp32-elf", "xtensa-esp32s2-elf", "xtensa-esp32s3-elf")
    for suffix in ("as", "g++", "gcc", "ld")
)
# The verdify-esphome-ci job image (ci/esphome-ci.Dockerfile, #1535) installs the
# platform and toolchain here at build time, so a run downloads nothing from
# github.com. pioarduino records absolute paths, so it is used in place; each ARC
# job has a fresh container. Without it (the plain ESPHome image) a private core
# directory downloads them, as before.
BAKED_CORE = Path("/opt/verdify-platformio")
# Static DRAM gate (#1633 RULINGS W9a, review F3-UR-4): the greenhouse image's static RAM, as PlatformIO's size check
# prints it ("RAM: [...] x% (used N bytes from M bytes)"), may not exceed phase 2's measured 114,128 B. The gate
# prints one FIRMWARE_STATIC_DRAM line per target; the coordinator reads it before the merge and from the signed
# build's log before the flash.
STATIC_DRAM_LIMIT = {"greenhouse": 114128}
# Image size gate (#1719, the controller hardware budget): the OTA image may fill at most 85 % of its app slot.
# The 4 MB build's partition table gives each of the two app slots 0x1C0000 B (1,835,008 B); 85 % is 1,559,756 B.
# One FIRMWARE_IMAGE_SIZE line per target. Static DRAM's budget line is 120,000 B; the gate above holds it tighter.
OTA_SLOT_BYTES = 0x1C0000
IMAGE_LIMIT_BYTES = OTA_SLOT_BYTES * 85 // 100
RAM_LINE = re.compile(rb"RAM:\s+\[[^\]]*\]\s+[0-9.]+%\s+\(used (\d+) bytes from (\d+) bytes\)")


def static_dram_gate(target, output):
    """Parse the compile output's RAM line, print the gate line, and fail above the target's limit."""
    found = RAM_LINE.findall(output or b"")
    limit = STATIC_DRAM_LIMIT.get(target)
    if not found:
        if limit is not None:
            raise RuntimeError(f"FIRMWARE_STATIC_DRAM: no RAM line in the {target} compile output")
        return None
    used, total = (int(x) for x in found[-1])
    verdict = "PASS" if limit is None or used <= limit else "FAIL"
    print(
        f"FIRMWARE_STATIC_DRAM target={target} used={used} limit={limit if limit is not None else 'none'} "
        f"of={total} {verdict}",
        flush=True,
    )
    if verdict == "FAIL":
        raise RuntimeError(f"static DRAM {used} B above the {limit} B limit (RULINGS W9a)")
    return used


def image_size_gate(target, image_bytes):
    """Print the image size against 85 % of the OTA slot and fail above it."""
    verdict = "PASS" if image_bytes <= IMAGE_LIMIT_BYTES else "FAIL"
    print(
        f"FIRMWARE_IMAGE_SIZE target={target} bytes={image_bytes} limit={IMAGE_LIMIT_BYTES} slot={OTA_SLOT_BYTES} "
        f"pct={100.0 * image_bytes / OTA_SLOT_BYTES:.1f} {verdict}",
        flush=True,
    )
    if verdict == "FAIL":
        raise RuntimeError(
            f"image {image_bytes} B above {IMAGE_LIMIT_BYTES} B, 85 % of the {OTA_SLOT_BYTES} B OTA slot"
        )
    return image_bytes


# CI dummy API key: it protects nothing and is never flashed (this check builds non-deployable
# firmware only). It is the base64 of the 32 ASCII bytes below, so anyone can see what it is.
# ESPHome 2026.11.1 rejects the all-zeros key as reserved, which the old dummy was (#1989).
DUMMY_API_KEY_TEXT = b"CI-NONDEPLOYABLE-DUMMY-API-KEY!!"
DUMMY_API_KEY = base64.b64encode(DUMMY_API_KEY_TEXT).decode()
DUMMY = (
    "wifi_ssid: CI-NONDEPLOYABLE\nwifi_password: CI-NONDEPLOYABLE-NOT-A-WLAN-PASSWORD\n"
    "ota_password: CI-NONDEPLOYABLE-NOT-AN-OTA-PASSWORD\napi_encryption_key: " + DUMMY_API_KEY + "\n"
    # Documentation addresses (RFC 5737): the real ones are not in this repository.
    "controller_ip: 192.0.2.10\ncontroller_gateway: 192.0.2.1\ncontroller_dns: 192.0.2.1\n"
    "controller_ntp_1: 198.51.100.1\ncontroller_ntp_2: 203.0.113.1\n"
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def selected_targets():
    # FIRMWARE_TARGET (the ci.yml firmware-secretless-compile-target matrix, #1535)
    # compiles one declared target per shard; unset or empty compiles both, as before.
    # The generated-cpp negative belongs to "greenhouse", so it runs in exactly one shard.
    target = os.environ.get("FIRMWARE_TARGET", "")
    if not target:
        return TARGETS
    if target not in TARGETS:
        raise RuntimeError(f"unknown FIRMWARE_TARGET {target!r}; expected one of {', '.join(TARGETS)}")
    return (target,)


def compiler_provenance(packages_dir):
    # Capture actual downloaded bytes before private scratch is removed.
    # These are the same sixteen compiler filenames qualified in the pinned
    # ARM64 image; host-specific hashes must be observed afresh on amd64.
    base = packages_dir.resolve()
    packages = []
    observed = []
    for manifest in sorted(packages_dir.glob("*/package.json")):
        if not manifest.resolve().is_relative_to(base):
            raise RuntimeError("provenance path escapes private packages")
        metadata = json.loads(manifest.read_text())
        binaries = []
        for binary in sorted((manifest.parent / "bin").glob("*")):
            if binary.name not in COMPILERS:
                continue
            if not binary.resolve().is_relative_to(base):
                raise RuntimeError("provenance path escapes private packages")
            if binary.is_file():
                binaries.append({"name": binary.name, "bytes": binary.stat().st_size, "sha256": digest(binary)})
                observed.append(binary.name)
        packages.append(
            {
                "name": metadata["name"],
                "version": metadata["version"],
                "package_manifest_sha256": digest(manifest),
                "compiler_binaries": binaries,
            }
        )
    if not packages:
        raise RuntimeError("compiled toolchain package provenance absent")
    if len({p["name"] for p in packages}) != len(packages):
        raise RuntimeError("duplicate compiled toolchain package identity")
    if sorted(observed) != sorted(COMPILERS):
        raise RuntimeError("compiler binary provenance incomplete or duplicated")
    return {
        "schema": "verdify-secretless-container-toolchain/v1",
        "actual_host": platform.platform(),
        "packages": packages,
    }


def source_files(root):
    # Read only tracked firmware blobs; never follow checkout symlinks, an ignored
    # secrets.yaml, .esphome cache, operator artifacts or a caller-selected file.
    names = subprocess.check_output(["git", "ls-tree", "-rz", "HEAD", "firmware"], cwd=root).split(b"\0")
    result = {}
    for entry in filter(None, names):
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = name.decode()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise RuntimeError("non-regular tracked firmware input refused")
        if any(x in path.split("/") for x in ("secrets.yaml", ".esphome", "artifacts")):
            raise RuntimeError("secret/cache/artifact tracked input refused")
        result[path] = subprocess.check_output(["git", "cat-file", "blob", oid.decode()], cwd=root)
    for target in TARGETS:
        if "firmware/" + target + ".yaml" not in result:
            raise RuntimeError("declared firmware target missing")
    # The original script applies a guarded correction to exactly this ESPHome.
    patch_script = result.get("firmware/build_api_batch_patch.py", b"")
    if not all(version.encode() in patch_script for version in ACCEPTED_TOOLCHAINS):
        raise RuntimeError("firmware/toolchain contract mismatch")
    return result


def main():
    root = Path.cwd()
    targets = selected_targets()
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    bound = os.environ.get("FLEET_CI_HEAD_REVISION")
    if bound and bound != source:
        raise RuntimeError("checkout revision differs from native requested source")
    files = source_files(root)
    report = {
        "schema": "verdify.secretless-firmware/v1",
        "source": source,
        "toolchain_image": None,
        "esphome_version": None,
        "deployable": False,
        "physical_qualification": False,
        "credentials": "public compile-only dummy values",
        "shard": os.environ.get("FIRMWARE_TARGET") or "all",
        "targets": [],
    }
    with tempfile.TemporaryDirectory(prefix="verdify-firmware-ci-", dir=root.parent) as work:
        work = Path(work)
        home = work / "home"
        home.mkdir()
        baked = (BAKED_CORE / "platforms").is_dir() and (BAKED_CORE / "packages").is_dir()
        core = BAKED_CORE if baked else work / "platformio"
        report["platformio_core"] = "baked" if baked else "private-download"
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "TMPDIR": str(work),
            "PLATFORMIO_CORE_DIR": str(core),
            # As many as the job may use processors. With two, the 1,043 files took 4 minutes (2026-12-23).
            "ESPHOME_DEFAULT_COMPILE_PROCESS_LIMIT": "8",
            "SOURCE_DATE_EPOCH": subprocess.check_output(
                ["git", "show", "-s", "--format=%ct", "HEAD"], cwd=root, text=True
            ).strip(),
        }
        import importlib.metadata

        installed = importlib.metadata.version("esphome")
        if installed not in ACCEPTED_TOOLCHAINS:
            raise RuntimeError("wrong ESPHome version; no compile performed")
        report["esphome_version"] = installed
        report["toolchain_image"] = ACCEPTED_TOOLCHAINS[installed]
        for target in targets:
            tree = work / target
            for name, content in files.items():
                dest = tree / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
            firmware = tree / "firmware"
            (firmware / "secrets.yaml").write_text(DUMMY)
            config = firmware / (target + ".yaml")
            cmd = ["esphome", *TOOLCHAIN_ARGS.get(installed, []), "-s", "fw_version", "CI-NONDEPLOYABLE-" + source[:12]]
            subprocess.run(cmd + ["config", str(config)], cwd=tree, env=env, check=True)
            compiled = subprocess.run(
                cmd + ["compile", str(config)], cwd=tree, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )
            sys.stdout.write((compiled.stdout or b"").decode(errors="replace"))
            sys.stdout.flush()
            if compiled.returncode != 0:
                raise subprocess.CalledProcessError(compiled.returncode, compiled.args)
            if PATCH_LINE.format(version=installed).encode() not in (compiled.stdout or b""):
                raise RuntimeError("compiled without the verified API correction patch")
            static_dram = static_dram_gate(target, compiled.stdout)
            binary = firmware / ".esphome/build/greenhouse/.pioenvs/greenhouse/firmware.ota.bin"
            if not binary.is_file() or not binary.stat().st_size:
                raise RuntimeError("compiler succeeded without OTA-format binary")
            image_size_gate(target, binary.stat().st_size)
            report["targets"].append(
                {
                    "target": target,
                    "config_sha256": digest(config),
                    "source_manifest_sha256": hashlib.sha256(
                        json.dumps(
                            {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}, sort_keys=True
                        ).encode()
                    ).hexdigest(),
                    "generated_cpp_sha256": digest(firmware / ".esphome/build/greenhouse/src/main.cpp"),
                    "platformio_ini_sha256": digest(firmware / ".esphome/build/greenhouse/platformio.ini"),
                    "binary_sha256": digest(binary),
                    "binary_bytes": binary.stat().st_size,
                    "static_dram_bytes": static_dram,
                    "result": "compiled",
                    "deployable": False,
                }
            )
            if target == "greenhouse":
                # Real generated API service regression: config-valid C++ must
                # fail actual compilation. Reuse only this private dummy build.
                text = config.read_text()
                if text.count("  services:\n") != 1:
                    raise RuntimeError("native generated service insertion point changed")
                config.write_text(
                    text.replace(
                        "  services:\n",
                        "  services:\n    - service: ci_generated_service_failure\n"
                        "      then:\n        - lambda: |-\n"
                        "            CI_NONDEPLOYABLE_GENERATED_SERVICE_MUST_NOT_EXIST();\n",
                        1,
                    )
                )
                subprocess.run(cmd + ["config", str(config)], cwd=tree, env=env, check=True)
                negative = subprocess.run(
                    cmd + ["compile", str(config)], cwd=tree, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
                )
                if (
                    negative.returncode == 0
                    or b"CI_NONDEPLOYABLE_GENERATED_SERVICE_MUST_NOT_EXIST" not in negative.stdout
                ):
                    raise RuntimeError("broken generated C++ did not fail compilation as expected")
                report["generated_cpp_negative"] = {
                    "result": "expected_compile_failure",
                    "exit_code": negative.returncode,
                }
        report["compiler_provenance"] = compiler_provenance(core / "packages")
        report["platformio_packages"] = {p["name"]: p["version"] for p in report["compiler_provenance"]["packages"]}
        print("FIRMWARE_SECRETLESS_RECEIPT=" + json.dumps(report, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
