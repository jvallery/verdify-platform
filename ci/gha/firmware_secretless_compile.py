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
# ESPHome 2026.11.1 builds ESP32 with its native ESP-IDF toolchain by default. The firmware stays on
# PlatformIO until this check has compiled it natively (#2223).
TOOLCHAIN_ARGS = {VERSION: ["--toolchain", "platformio"]}
# The reviewed correction of ESPHome's API sources. As a program it refuses a build that was compiled without it.
CORRECTION = "firmware/components/api_batch_patch/patch.py"
TARGET = "greenhouse"  # firmware/greenhouse.yaml, the one image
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
# Static DRAM gate (#1633 RULINGS W9a, review F3-UR-4): the image's static RAM, as PlatformIO's size check
# prints it ("RAM: [...] x% (used N bytes from M bytes)"), may not exceed phase 2's measured 114,128 B. The gate
# prints one FIRMWARE_STATIC_DRAM line; the coordinator reads it before the merge and from the signed
# build's log before the flash.
STATIC_DRAM_LIMIT = 114128
# Image size gate (#1719, the controller hardware budget): the OTA image may fill at most 85 % of its app slot.
# The 4 MB build's partition table gives each of the two app slots 0x1C0000 B (1,835,008 B); 85 % is 1,559,756 B.
# It prints one FIRMWARE_IMAGE_SIZE line. Static DRAM's budget line is 120,000 B; the gate above holds it tighter.
OTA_SLOT_BYTES = 0x1C0000
IMAGE_LIMIT_BYTES = OTA_SLOT_BYTES * 85 // 100
# A release goes out over the air: it replaces the application, never the partition table or the boot loader on the
# controller. So a build must have the controller's own table (firmware/partitions.csv) and must leave the settings
# below as they are: the start of the application, its rollback after a bad update and the stored settings (NVS)
# depend on them. None: the option is off.
PARTITION_TABLE_SHA256 = "44e11987bb63688eb3fd048bb6560019238ebea4506d618f0958d444b2cef07a"
BOOT_SETTINGS = {
    "CONFIG_IDF_TARGET": '"esp32"',
    "CONFIG_ESP32_REV_MIN_FULL": "0",
    # Not CONFIG_ESPTOOLPY_FLASHMODE: ESP-IDF writes "dio" there for QIO and QOUT too.
    "CONFIG_ESPTOOLPY_FLASHMODE_DIO": "y",
    "CONFIG_ESPTOOLPY_FLASHFREQ": '"40m"',
    "CONFIG_ESPTOOLPY_FLASHSIZE": '"4MB"',
    "CONFIG_PARTITION_TABLE_OFFSET": "0x8000",
    "CONFIG_PARTITION_TABLE_MD5": "y",
    "CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE": "y",
    "CONFIG_BOOTLOADER_APP_ANTI_ROLLBACK": None,
    # The application stops the watchdog that the boot loader started.
    "CONFIG_BOOTLOADER_WDT_DISABLE_IN_USER_CODE": None,
    "CONFIG_SECURE_BOOT": None,
    "CONFIG_SECURE_SIGNED_APPS_NO_SECURE_BOOT": None,
    "CONFIG_SECURE_FLASH_ENC_ENABLED": None,
    "CONFIG_NVS_ENCRYPTION": None,
    # An older boot loader does not start an application with code in this memory.
    "CONFIG_ESP_SYSTEM_ESP32_SRAM1_REGION_AS_IRAM": None,
}
RAM_LINE = re.compile(rb"RAM:\s+\[[^\]]*\]\s+[0-9.]+%\s+\(used (\d+) bytes from (\d+) bytes\)")


def static_dram_gate(output):
    """Parse the compile output's RAM line, print the gate line, and fail above the limit."""
    found = RAM_LINE.findall(output or b"")
    if not found:
        raise RuntimeError("FIRMWARE_STATIC_DRAM: no RAM line in the compile output")
    used, total = (int(x) for x in found[-1])
    verdict = "PASS" if used <= STATIC_DRAM_LIMIT else "FAIL"
    print(
        f"FIRMWARE_STATIC_DRAM target={TARGET} used={used} limit={STATIC_DRAM_LIMIT} of={total} {verdict}", flush=True
    )
    if verdict == "FAIL":
        raise RuntimeError(f"static DRAM {used} B above the {STATIC_DRAM_LIMIT} B limit (RULINGS W9a)")
    return used


def image_size_gate(image_bytes):
    """Print the image size against 85 % of the OTA slot and fail above it."""
    verdict = "PASS" if image_bytes <= IMAGE_LIMIT_BYTES else "FAIL"
    print(
        f"FIRMWARE_IMAGE_SIZE target={TARGET} bytes={image_bytes} limit={IMAGE_LIMIT_BYTES} slot={OTA_SLOT_BYTES} "
        f"pct={100.0 * image_bytes / OTA_SLOT_BYTES:.1f} {verdict}",
        flush=True,
    )
    if verdict == "FAIL":
        raise RuntimeError(
            f"image {image_bytes} B above {IMAGE_LIMIT_BYTES} B, 85 % of the {OTA_SLOT_BYTES} B OTA slot"
        )
    return image_bytes


def partition_table_gate(path):
    """Print the hash of the built partition table and refuse any other table than the controller's."""
    found = digest(path)
    verdict = "PASS" if found == PARTITION_TABLE_SHA256 else "FAIL"
    print(f"FIRMWARE_PARTITION_TABLE target={TARGET} sha256={found} {verdict}", flush=True)
    if verdict == "FAIL":
        raise RuntimeError(f"not the controller's partition table, whose sha256 is {PARTITION_TABLE_SHA256}")
    return found


def sdkconfig_gate(path):
    """Print the generated sdkconfig and its hash, and refuse a change of the settings above."""
    text = path.read_text()
    options = dict(line.split("=", 1) for line in text.splitlines() if line.startswith("CONFIG_"))
    wrong = {name: options.get(name) for name, value in BOOT_SETTINGS.items() if options.get(name) != value}
    verdict = "FAIL" if wrong else "PASS"
    # The whole file, folded in the log: when the hash changes, two runs show which options did.
    print(f"::group::{path.name}\n{text}\n::endgroup::")
    print(f"FIRMWARE_SDKCONFIG target={TARGET} sha256={digest(path)} {verdict}", flush=True)
    if wrong:
        raise RuntimeError(f"settings that must not change with an update over the air: {wrong}")
    return digest(path)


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
    if "firmware/" + TARGET + ".yaml" not in result:
        raise RuntimeError("declared firmware target missing")
    # The correction is made for exactly this ESPHome.
    if not all(version.encode() in result.get(CORRECTION, b"") for version in ACCEPTED_TOOLCHAINS):
        raise RuntimeError("firmware/toolchain contract mismatch")
    return result


def main():
    root = Path.cwd()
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
        tree = work / TARGET
        for name, content in files.items():
            dest = tree / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        firmware = tree / "firmware"
        (firmware / "secrets.yaml").write_text(DUMMY)
        config = firmware / (TARGET + ".yaml")
        cmd = ["esphome", *TOOLCHAIN_ARGS.get(installed, []), "-s", "fw_version", "CI-NONDEPLOYABLE-" + source[:12]]
        subprocess.run(cmd + ["config", str(config)], cwd=tree, env=env, check=True)
        compiled = subprocess.run(
            cmd + ["compile", str(config)], cwd=tree, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        sys.stdout.write((compiled.stdout or b"").decode(errors="replace"))
        sys.stdout.flush()
        if compiled.returncode != 0:
            raise subprocess.CalledProcessError(compiled.returncode, compiled.args)
        project = firmware / ".esphome/build/greenhouse"
        subprocess.run([sys.executable, str(tree / CORRECTION), str(project)], env=env, check=True)
        built = json.loads((firmware / ".esphome/storage/greenhouse.yaml.json").read_text())
        print(
            f"FIRMWARE_BUILD target={TARGET} esphome={built['esphome_version']} toolchain={built['toolchain']} "
            f"esp_idf={built['framework_version']}",
            flush=True,
        )
        static_dram = static_dram_gate(compiled.stdout)
        binary = project / ".pioenvs/greenhouse/firmware.ota.bin"
        if not binary.is_file() or not binary.stat().st_size:
            raise RuntimeError("compiler succeeded without OTA-format binary")
        image_size_gate(binary.stat().st_size)
        partition_table = partition_table_gate(project / ".pioenvs/greenhouse/partitions.bin")
        sdkconfig = sdkconfig_gate(project / "sdkconfig.greenhouse")
        report["targets"].append(
            {
                "target": TARGET,
                "config_sha256": digest(config),
                "source_manifest_sha256": hashlib.sha256(
                    json.dumps(
                        {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}, sort_keys=True
                    ).encode()
                ).hexdigest(),
                "toolchain": built["toolchain"],
                "generated_cpp_sha256": digest(project / "src/main.cpp"),
                "platformio_ini_sha256": digest(project / "platformio.ini"),
                "partition_table_sha256": partition_table,
                "sdkconfig_sha256": sdkconfig,
                "binary_sha256": digest(binary),
                "binary_bytes": binary.stat().st_size,
                "static_dram_bytes": static_dram,
                "result": "compiled",
                "deployable": False,
            }
        )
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
        if negative.returncode == 0 or b"CI_NONDEPLOYABLE_GENERATED_SERVICE_MUST_NOT_EXIST" not in negative.stdout:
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
