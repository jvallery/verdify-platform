"""Unit tests for the GHA firmware-secretless-compile program (#1397 step 5).

Moved from jvallery/agents (test_render_ci_submission_admission.py), where they
exercised the inline program of the native registry step. That step is retired
and ci/gha/firmware_secretless_compile.py is now the only copy, so the tests
load it from here. The compiler is faked; simulated compiles are never actual
compile credit.
"""

import base64
import contextlib
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REAL_RUN = subprocess.run

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "ci/gha/firmware_secretless_compile.py"
_SPEC = importlib.util.spec_from_file_location("firmware_secretless_compile_under_test", PROGRAM)
MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(MODULE)


class FirmwareProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = Path.cwd()
        os.chdir(self.root)
        # No baked core unless a test provides one (the CI job image has one).
        baked = patch.object(MODULE, "BAKED_CORE", self.root.parent / (self.root.name + "-no-baked-core"))
        baked.start()
        self.addCleanup(baked.stop)
        subprocess.run(["git", "init", "-q"], check=True)
        f = self.root / "firmware"
        f.mkdir()
        (f / "greenhouse.yaml").write_text("api:\n  services:\n    - service: example\n      then: []\n")
        (f / "greenhouse-recovery.yaml").write_text("packages:\n  base: !include greenhouse.yaml\n")
        (f / "build_api_batch_patch.py").write_text("VERSION='2026.11.1'\n")
        self.commit()
        self.source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        self.commands = []
        self.ram_used = {}

    def tearDown(self):
        os.chdir(self.old)
        self.tmp.cleanup()

    def commit(self):
        subprocess.run(["git", "add", "firmware"], check=True)
        subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"],
            check=True,
        )

    def fake_compile(self, cmd, **kw):
        self.commands.append((cmd, kw))
        self.assertEqual(
            set(kw["env"]),
            {
                "PATH",
                "HOME",
                "TMPDIR",
                "PLATFORMIO_CORE_DIR",
                "ESPHOME_DEFAULT_COMPILE_PROCESS_LIMIT",
                "SOURCE_DATE_EPOCH",
            },
        )
        self.assertIn(cmd[-2], ("config", "compile"))
        config = Path(cmd[-1])
        self.assertNotEqual(config.parent, self.root / "firmware")
        self.assertEqual((config.parent / "secrets.yaml").read_text(), MODULE.DUMMY)
        if cmd[-2] == "compile":
            if "CI_NONDEPLOYABLE_GENERATED_SERVICE_MUST_NOT_EXIST" in config.read_text():
                return subprocess.CompletedProcess(
                    cmd, 1, b"error: CI_NONDEPLOYABLE_GENERATED_SERVICE_MUST_NOT_EXIST not declared"
                )
            out = config.parent / ".esphome/build/greenhouse"
            (out / ".pioenvs/greenhouse").mkdir(parents=True, exist_ok=True)
            (out / "src").mkdir(exist_ok=True)
            (out / ".pioenvs/greenhouse/firmware.ota.bin").write_bytes(b"NONDEPLOYABLE fixture binary")
            (out / "src/main.cpp").write_text("fixture generated C++")
            (out / "platformio.ini").write_text("fixture toolchain config")
            pkg = Path(kw["env"]["PLATFORMIO_CORE_DIR"]) / "packages/compiler"
            pkg.mkdir(parents=True, exist_ok=True)
            (pkg / "package.json").write_text('{"name":"compiler_fixture","version":"1.0"}')
            (pkg / "bin").mkdir(exist_ok=True)
            for prefix in ("xtensa-esp-elf", "xtensa-esp32-elf", "xtensa-esp32s2-elf", "xtensa-esp32s3-elf"):
                for suffix in ("as", "g++", "gcc", "ld"):
                    (pkg / "bin" / f"{prefix}-{suffix}").write_bytes(b"NONDEPLOYABLE compiler fixture")
            ram = self.ram_used.get(config.stem, 113000)
            shown = self.version_override or self.version
            patch_line = "" if self.omit_patch_line else MODULE.PATCH_LINE.format(version=shown) + "\n"
            return subprocess.CompletedProcess(
                cmd, 0, f"{patch_line}RAM:   [=         ]  34.5% (used {ram} bytes from 327680 bytes)\n".encode()
            )
        return subprocess.CompletedProcess(cmd, 0)

    version = "2026.11.1"
    omit_patch_line = False
    version_override = None

    def invoke(self, runner=None, version="2026.11.1", bound=None, target=""):
        self.version = version
        env = {
            "FLEET_CI_HEAD_REVISION": bound or self.source,
            "FIRMWARE_TARGET": target,
            "OTA_PASSWORD": "not-forwarded",
            "KUBECONFIG": "/not-forwarded",
        }
        out = io.StringIO()
        selected = runner or self.fake_compile

        def dispatch(cmd, **kw):
            # platform helpers shell out to uname/file on macOS; only ESPHome is faked.
            return REAL_RUN(cmd, **kw) if cmd[0] in ("git", "uname", "file") else selected(cmd, **kw)

        with (
            patch.dict(os.environ, env),
            patch.object(importlib.metadata, "version", return_value=version),
            patch.object(subprocess, "run", side_effect=dispatch),
            contextlib.redirect_stdout(out),
        ):
            MODULE.main()
        return json.loads(out.getvalue().split("FIRMWARE_SECRETLESS_RECEIPT=")[1])

    def test_both_targets_compile_and_real_generated_cpp_negative_is_required(self):
        # An ignored operator secret and symlink are not read/exported.
        (self.root / "firmware/secrets.yaml").symlink_to("/definitely-not-readable-live-secret")
        receipt = self.invoke()
        self.assertEqual([x["target"] for x in receipt["targets"]], list(MODULE.TARGETS))
        self.assertFalse(receipt["deployable"])
        self.assertFalse(receipt["physical_qualification"])
        self.assertEqual(receipt["generated_cpp_negative"]["result"], "expected_compile_failure")
        self.assertEqual(sum(c[-2] == "compile" for c, _ in self.commands), 3)
        self.assertEqual(
            (self.root / "firmware/greenhouse.yaml").read_text(),
            "api:\n  services:\n    - service: example\n      then: []\n",
        )
        packages = receipt["compiler_provenance"]["packages"]
        self.assertEqual(receipt["platformio_packages"], {p["name"]: p["version"] for p in packages})
        self.assertEqual(sum(len(p["compiler_binaries"]) for p in packages), 16)
        self.assertFalse(Path(self.commands[-1][1]["env"]["PLATFORMIO_CORE_DIR"]).exists())
        self.assertEqual(receipt["platformio_core"], "private-download")
        self.assertEqual(receipt["shard"], "all")

    def test_greenhouse_shard_compiles_one_target_and_owns_the_negative(self):
        # #1535: the compile runs as one matrix shard per target.
        receipt = self.invoke(target="greenhouse")
        self.assertEqual(receipt["shard"], "greenhouse")
        self.assertEqual([x["target"] for x in receipt["targets"]], ["greenhouse"])
        self.assertEqual(receipt["generated_cpp_negative"]["result"], "expected_compile_failure")
        self.assertEqual(sum(c[-2] == "compile" for c, _ in self.commands), 2)
        self.assertEqual(sum(len(p["compiler_binaries"]) for p in receipt["compiler_provenance"]["packages"]), 16)

    def test_recovery_shard_compiles_only_recovery_without_the_negative(self):
        receipt = self.invoke(target="greenhouse-recovery")
        self.assertEqual(receipt["shard"], "greenhouse-recovery")
        self.assertEqual([x["target"] for x in receipt["targets"]], ["greenhouse-recovery"])
        self.assertNotIn("generated_cpp_negative", receipt)
        self.assertEqual(sum(c[-2] == "compile" for c, _ in self.commands), 1)
        self.assertTrue(all(Path(c[-1]).name == "greenhouse-recovery.yaml" for c, _ in self.commands))

    def test_unknown_target_refuses_before_compilation(self):
        with self.assertRaisesRegex(RuntimeError, "unknown FIRMWARE_TARGET"):
            self.invoke(target="greenhouse-typo")
        self.assertFalse(self.commands)

    def test_baked_core_of_the_job_image_is_used_in_place(self):
        # #1535: the verdify-esphome-ci image installs the platform and toolchain
        # at /opt/verdify-platformio; the compile must use it, not download again.
        with tempfile.TemporaryDirectory() as baked:
            core = Path(baked)
            (core / "platforms").mkdir()
            (core / "packages").mkdir()
            with patch.object(MODULE, "BAKED_CORE", core):
                receipt = self.invoke()
            self.assertEqual(receipt["platformio_core"], "baked")
            self.assertEqual({kw["env"]["PLATFORMIO_CORE_DIR"] for _, kw in self.commands}, {str(core)})
            self.assertEqual(sum(len(p["compiler_binaries"]) for p in receipt["compiler_provenance"]["packages"]), 16)

    def test_normal_compiler_failure_is_not_a_pass(self):
        def failing(cmd, **kw):
            if cmd[-2] == "compile":
                raise subprocess.CalledProcessError(1, cmd)
            return self.fake_compile(cmd, **kw)

        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke(failing)

    def test_only_2026_11_1_compiles_on_platformio_and_is_recorded(self):
        # #1990: 2026.6.5 is no longer accepted; the receipt names 2026.11.1 and its upstream index.
        self.assertEqual(MODULE.VERSION, "2026.12.2")
        self.assertEqual(
            MODULE.IMAGE,
            "ghcr.io/esphome/esphome@sha256:f3f2d2d5b1dd3baed58d9e465b8971515a1af4cf008d6fbaf988fa12d677eaab",
        )
        self.assertEqual(MODULE.ACCEPTED_TOOLCHAINS, {"2026.11.1": MODULE.IMAGE})
        receipt = self.invoke(version="2026.11.1")
        self.assertEqual(receipt["esphome_version"], "2026.11.1")
        self.assertEqual(receipt["toolchain_image"], MODULE.IMAGE)
        # 2026.11.1 defaults ESP32 to its native ESP-IDF toolchain, which would skip the
        # PlatformIO extra_script that applies the API correction; PlatformIO is selected.
        esphome = [c for c, _ in self.commands if c[0] == "esphome"]
        self.assertTrue(esphome)
        for c in esphome:
            self.assertEqual(c[1:3], ["--toolchain", "platformio"])

    def test_2026_6_5_is_refused_before_compilation(self):
        with self.assertRaisesRegex(RuntimeError, "wrong ESPHome"):
            self.invoke(version="2026.6.5")
        self.assertFalse(self.commands)

    def test_compile_without_the_verified_api_patch_is_refused(self):
        self.omit_patch_line = True
        with self.assertRaisesRegex(RuntimeError, "without the verified API correction patch"):
            self.invoke(version="2026.11.1")

    def test_patch_line_of_another_release_is_refused(self):
        # The line must name the installed release: a 2026.6.5 line on a 2026.11.1 compile is refused.
        self.version_override = "2026.6.5"
        with self.assertRaisesRegex(RuntimeError, "without the verified API correction patch"):
            self.invoke(version="2026.11.1")

    def test_dummy_api_key_is_a_labelled_32_byte_non_zero_key(self):
        # ESPHome 2026.11.1 rejects the all-zeros key; the dummy must decode to 32 bytes and say what it is.
        line = [x for x in MODULE.DUMMY.splitlines() if x.startswith("api_encryption_key: ")]
        self.assertEqual(len(line), 1)
        raw = base64.b64decode(line[0].split(": ", 1)[1], validate=True)
        self.assertEqual(len(raw), 32)
        self.assertNotEqual(raw, bytes(32))
        self.assertEqual(raw, MODULE.DUMMY_API_KEY_TEXT)
        self.assertIn(b"CI-NONDEPLOYABLE", raw)

    def test_patch_script_must_cover_every_accepted_toolchain(self):
        (self.root / "firmware/build_api_batch_patch.py").write_text("VERSION='2026.10.0'\n")
        self.commit()
        self.source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        with self.assertRaisesRegex(RuntimeError, "toolchain contract mismatch"):
            self.invoke()
        self.assertFalse(self.commands)

    def test_wrong_toolchain_refuses_before_compilation(self):
        with self.assertRaisesRegex(RuntimeError, "wrong ESPHome"):
            self.invoke(version="2026.6.2")
        self.assertFalse(self.commands)

    def test_wrong_native_source_refuses(self):
        with self.assertRaisesRegex(RuntimeError, "revision differs"):
            self.invoke(bound="0" * 40)
        self.assertFalse(self.commands)

    def test_tracked_secret_or_symlink_refuses_without_reading_target(self):
        (self.root / "firmware/secrets.yaml").write_text("dummy forbidden tracked config")
        self.commit()
        with self.assertRaisesRegex(RuntimeError, "tracked input refused"):
            MODULE.source_files(self.root)
        (self.root / "firmware/secrets.yaml").unlink()
        (self.root / "firmware/leak").symlink_to("/absent-private-operator-file")
        self.commit()
        with self.assertRaisesRegex(RuntimeError, "non-regular"):
            MODULE.source_files(self.root)

    def test_wrong_reason_or_successful_negative_cannot_qualify(self):
        for result in (subprocess.CompletedProcess([], 1, b"network down"), subprocess.CompletedProcess([], 0, b"")):

            def broken(cmd, **kw):
                if cmd[-2] == "compile" and "CI_NONDEPLOYABLE_GENERATED" in Path(cmd[-1]).read_text():
                    return result
                return self.fake_compile(cmd, **kw)

            with self.assertRaisesRegex(RuntimeError, r"broken generated C\+\+"):
                self.invoke(broken)

    def test_static_dram_gate_prints_one_line_and_fails_above_the_limit(self):
        # Review F3-UR-4 (RULINGS W9a): one FIRMWARE_STATIC_DRAM line per target, the greenhouse limit 114,128 B.
        self.ram_used = {"greenhouse": 114128}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            MODULE.static_dram_gate("greenhouse", b"RAM:   [===       ]  34.8% (used 114128 bytes from 327680 bytes)\n")
        self.assertEqual(
            out.getvalue().strip(), "FIRMWARE_STATIC_DRAM target=greenhouse used=114128 limit=114128 of=327680 PASS"
        )
        receipt = self.invoke()
        self.assertEqual({t["target"]: t["static_dram_bytes"] for t in receipt["targets"]}["greenhouse"], 114128)
        self.ram_used = {"greenhouse": 114129}
        with self.assertRaisesRegex(RuntimeError, "static DRAM 114129 B above the 114128 B limit"):
            self.invoke()
        with self.assertRaisesRegex(RuntimeError, "no RAM line"):
            MODULE.static_dram_gate("greenhouse", b"Linking .pioenvs/greenhouse/firmware.elf\n")
        self.assertIsNone(MODULE.static_dram_gate("greenhouse-recovery", b""))

    def test_image_size_gate_fails_above_85_percent_of_the_ota_slot(self):
        # #1719: the image may fill at most 85 % of the 0x1C0000 B app slot (1,559,756 B).
        self.assertEqual(MODULE.IMAGE_LIMIT_BYTES, 1559756)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            MODULE.image_size_gate("greenhouse", 1559756)
        self.assertEqual(
            out.getvalue().strip(),
            "FIRMWARE_IMAGE_SIZE target=greenhouse bytes=1559756 limit=1559756 slot=1835008 pct=85.0 PASS",
        )
        with self.assertRaisesRegex(RuntimeError, "image 1559757 B above 1559756 B"):
            MODULE.image_size_gate("greenhouse", 1559757)
        # The compile path applies it to every target's image: the fixture image passes, a lowered limit fails.
        receipt = self.invoke()
        self.assertTrue(all(0 < t["binary_bytes"] <= MODULE.IMAGE_LIMIT_BYTES for t in receipt["targets"]))
        with patch.object(MODULE, "IMAGE_LIMIT_BYTES", 4):
            with self.assertRaisesRegex(RuntimeError, "above 4 B, 85 % of the"):
                self.invoke()


class FirmwareCompilerProvenanceTest(unittest.TestCase):
    """Fixture byte identities only; these tests never earn real compile credit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.packages = Path(self.tmp.name) / "packages"
        self.package = self.packages / "toolchain-xtensa-esp-elf"
        self.bin = self.package / "bin"
        self.bin.mkdir(parents=True)
        self.manifest = self.package / "package.json"
        self.manifest.write_text('{"name":"toolchain-xtensa-esp-elf","version":"fixture-1"}')
        self.names = sorted(
            f"{prefix}-{suffix}"
            for prefix in ("xtensa-esp-elf", "xtensa-esp32-elf", "xtensa-esp32s2-elf", "xtensa-esp32s3-elf")
            for suffix in ("as", "g++", "gcc", "ld")
        )
        for name in self.names:
            (self.bin / name).write_bytes(("fixture " + name).encode())

    def capture(self):
        return MODULE.compiler_provenance(self.packages)

    def test_actual_manifest_and_each_compiler_byte_identity_are_captured(self):
        receipt = self.capture()
        self.assertEqual(receipt["schema"], "verdify-secretless-container-toolchain/v1")
        self.assertTrue(receipt["actual_host"])
        (package,) = receipt["packages"]
        self.assertEqual(package["package_manifest_sha256"], hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.assertEqual([b["name"] for b in package["compiler_binaries"]], self.names)
        for binary in package["compiler_binaries"]:
            actual = self.bin / binary["name"]
            self.assertEqual(binary["sha256"], hashlib.sha256(actual.read_bytes()).hexdigest())
            self.assertEqual(binary["bytes"], actual.stat().st_size)

    def test_changed_compiler_bytes_with_same_version_change_evidence(self):
        before = self.capture()["packages"][0]
        (self.bin / self.names[0]).write_bytes(b"changed compiler with unchanged version")
        after = self.capture()["packages"][0]
        self.assertEqual(before["version"], after["version"])
        self.assertEqual(before["package_manifest_sha256"], after["package_manifest_sha256"])
        self.assertNotEqual(before["compiler_binaries"][0]["sha256"], after["compiler_binaries"][0]["sha256"])

    def test_changed_manifest_bytes_with_same_version_change_evidence(self):
        before = self.capture()["packages"][0]
        self.manifest.write_text(self.manifest.read_text() + "\n")
        after = self.capture()["packages"][0]
        self.assertEqual(before["version"], after["version"])
        self.assertNotEqual(before["package_manifest_sha256"], after["package_manifest_sha256"])
        self.assertEqual(before["compiler_binaries"], after["compiler_binaries"])

    def test_missing_compiler_fails_closed(self):
        (self.bin / self.names[0]).unlink()
        with self.assertRaisesRegex(RuntimeError, "compiler binary provenance incomplete"):
            self.capture()

    def test_compiler_symlink_outside_private_packages_fails_before_read(self):
        compiler = self.bin / self.names[0]
        compiler.unlink()
        compiler.symlink_to("/operator-private/compiler-must-not-be-read")
        with self.assertRaisesRegex(RuntimeError, "provenance path escapes private packages"):
            self.capture()


class EsphomeCiImageTest(unittest.TestCase):
    """#1535: the job image bakes the same esp32 platform the firmware compiles with."""

    def esp32_block(self, text):
        block = text.split("\nesp32:\n", 1)[1]
        keys = {}
        for line in block.splitlines():
            if line and not line.startswith(" "):
                break
            key, _, value = line.strip().partition(":")
            if key in ("board", "type", "version", "platform_version"):
                keys.setdefault(key, value.strip().strip("'\""))
        return keys

    def test_baked_esp32_platform_matches_the_firmware(self):
        firmware = self.esp32_block((ROOT / "firmware/greenhouse.yaml").read_text())
        dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
        baked_yaml = "\n".join(
            line.strip().strip("\\").strip().strip("'")
            for line in dockerfile.splitlines()
            if line.strip().startswith("'") and line.strip().rstrip(" \\").endswith("'")
        )
        baked = self.esp32_block("\n" + baked_yaml + "\n")
        self.assertEqual(firmware, baked)
        self.assertEqual(set(firmware), {"board", "type", "version", "platform_version"})
        self.assertIn(MODULE.IMAGE.split("@", 1)[1], dockerfile)
        self.assertIn(f'BAKED_CORE = Path("{MODULE.BAKED_CORE}")', PROGRAM.read_text())
        self.assertIn(f"PLATFORMIO_CORE_DIR={MODULE.BAKED_CORE}", dockerfile)

    def test_job_image_takes_debian_security_updates_before_the_bake(self):
        # #1965: the base ships no Debian updates; the upgrade and its version
        # floor must run before the toolchain bake so a rebuild cannot regress.
        dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
        upgrade = dockerfile.index("apt-get -y upgrade;")
        self.assertLess(dockerfile.index("apt-get update;"), upgrade)
        self.assertLess(upgrade, dockerfile.index("rm -rf /var/lib/apt/lists/*"))
        floor = dockerfile.index('linux-libc-dev)" ge 6.12.122-1')
        self.assertLess(upgrade, floor)
        self.assertLess(floor, dockerfile.index("esphome --toolchain platformio compile"))
        self.assertNotIn("\nUSER ", dockerfile)
        python_fixes = dockerfile.index("floor = {'uv': '0.13.4', 'anyio': '4.14.2', 'certifi': '2026.10.18'")
        self.assertIn("'pillow': '13.0.0'", dockerfile)
        self.assertIn("esphome --toolchain platformio compile", dockerfile)
        self.assertLess(dockerfile.index("pip install --no-cache-dir uv==0.13.4"), python_fixes)
        self.assertLess(python_fixes, dockerfile.index("esphome --toolchain platformio compile"))
        # The raised cryptography survives a compile only with the platform's switch, and is proven by a second one.
        raised = dockerfile.index('--python "$idf_python" cryptography==50.0.2;')
        switch = dockerfile.index('touch "$framework/.pio_skip_pypackages";')
        self.assertLess(dockerfile.index("esphome --toolchain platformio compile"), raised)
        self.assertLess(raised, switch)
        self.assertLess(switch, dockerfile.rindex("esphome --toolchain platformio compile"))

    def test_pillow_override_is_safe_only_while_no_firmware_uses_pillow(self):
        # #1965: pillow 13.0.0 is forced over ESPHome's pin in the compile-only
        # image. That holds only while no firmware config uses a pillow-backed
        # component; adding one needs an ESPHome version that pins pillow 13.
        pillow_components = ("image", "font", "animation", "display", "online_image", "qr_code", "lvgl")
        for config in sorted((ROOT / "firmware").rglob("*.yaml")):
            for line in config.read_text().splitlines():
                key = line.split(":", 1)[0].strip()
                if line == line.lstrip() and ":" in line:
                    self.assertNotIn(key, pillow_components, f"{config}: {key} needs pillow")

    def test_recovery_firmware_inherits_the_baked_esp32_block(self):
        recovery = (ROOT / "firmware/greenhouse-recovery.yaml").read_text()
        self.assertNotIn("\nesp32:\n", recovery)
        self.assertRegex(recovery, r"\npackages:\n\s+base: !include greenhouse\.yaml\n")
        self.assertIn("greenhouse-recovery", MODULE.TARGETS)
