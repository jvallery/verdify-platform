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
import shutil
import struct
import subprocess
import sys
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

# The controller's partitions, as it logs them every 15 minutes (tag flash_profile, read on 2026-12-23).
CONTROLLER_PARTITIONS = (
    "otadata@0x9000+0x2000,phy_init@0xb000+0x1000,app0@0x10000+0x1c0000,app1@0x1d0000+0x1c0000,nvs@0x390000+0x6d000"
)
KINDS = {("data", "ota"): (1, 0), ("data", "phy"): (1, 1), ("data", "nvs"): (1, 2)}
KINDS |= {("app", "ota_0"): (0, 0x10), ("app", "ota_1"): (0, 0x11)}


def partition_rows(csv):
    """(name, type, subtype, offset, size) of each row of a partition table file."""
    lines = [line for line in csv.splitlines() if line and not line.startswith("#")]
    rows = [[cell.strip() for cell in line.split(",")] for line in lines]
    return [(name, *KINDS[kind, subtype], int(offset, 16), int(size, 16)) for name, kind, subtype, offset, size in rows]


def partition_table(rows):
    """The bytes that ESP-IDF's gen_esp32part.py makes of these rows: 32 for each, their MD5, 0xFF up to 0xC00."""
    body = b"".join(
        struct.pack("<2sBBLL16sL", b"\xaa\x50", kind, subtype, offset, size, name.encode(), 0)
        for name, kind, subtype, offset, size in rows
    )
    return (body + b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(body, usedforsecurity=False).digest()).ljust(0xC00, b"\xff")


ROWS = partition_rows((ROOT / "firmware/partitions.csv").read_text())
SDKCONFIG = "\n".join(f"{k}={v}" if v else f"# {k} is not set" for k, v in MODULE.BOOT_SETTINGS.items()) + "\n"


class FirmwareProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = Path.cwd()
        os.chdir(self.root)
        # What the job image holds in /opt/verdify-esp-idf.
        baked = tempfile.TemporaryDirectory()
        self.addCleanup(baked.cleanup)
        self.esp_idf = Path(baked.name)
        for folder in ("frameworks/5.5.4", "tools/cmake/3.30.2", "tools/xtensa-esp-elf/esp-14.2.0_20260121"):
            (self.esp_idf / folder).mkdir(parents=True)
        prefix = patch.object(MODULE, "ESP_IDF_PREFIX", self.esp_idf)
        prefix.start()
        self.addCleanup(prefix.stop)
        subprocess.run(["git", "init", "-q"], check=True)
        f = self.root / "firmware"
        f.mkdir()
        (f / "greenhouse.yaml").write_text("api:\n  services:\n    - service: example\n      then: []\n")
        self.correction = self.root / MODULE.CORRECTION
        self.correction.parent.mkdir(parents=True)
        self.correction.write_text("RELEASES=('2026.11.1', '2026.12.3')\n")
        self.commit()
        self.source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        self.commands = []
        self.ram_used = 113000
        self.partition_table = partition_table(ROWS)
        self.sdkconfig = SDKCONFIG
        self.main_cpp = (
            'ap.set_ssid(ESPHOME_F("{WIFI_SSID}"));\nap.set_password(ESPHOME_F("{WIFI_PASSWORD}"));\n'
            'ota->set_auth_password("{OTA_PASSWORD}");\n'
        ).format(**MODULE.DUMMY_CREDENTIALS)
        self.main_cpp += (
            f"static constexpr uint8_t noise_psk[] PROGMEM = {{{', '.join(map(str, MODULE.DUMMY_API_KEY_TEXT))}}};\n"
            "esphome_esphomeotacomponent_id->set_noise_psk(noise_psk);\nha_api->set_noise_psk(noise_psk);\n"
        )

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
                "ESPHOME_ESP_IDF_PREFIX",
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
            (out / "build/partition_table").mkdir(parents=True, exist_ok=True)
            (out / "src").mkdir(exist_ok=True)
            (out / "build/firmware.ota.bin").write_bytes(
                b"NONDEPLOYABLE\0"
                + b"\0".join(v.encode() for v in MODULE.DUMMY_CREDENTIALS.values())
                + b"\0"
                + MODULE.DUMMY_API_KEY_TEXT
            )
            (out / "src/main.cpp").write_text(self.main_cpp)
            (out / "build/partition_table/partition-table.bin").write_bytes(self.partition_table)
            (out / "sdkconfig.greenhouse").write_text(self.sdkconfig)
            storage = config.parent / ".esphome/storage/greenhouse.yaml.json"
            storage.parent.mkdir(exist_ok=True)
            storage.write_text(
                json.dumps({"esphome_version": self.version, "toolchain": "esp-idf", "framework_version": "5.5.4"})
            )
            return subprocess.CompletedProcess(
                cmd, 0, f"RAM:   [=         ]  34.5% (used {self.ram_used} bytes from 180736 bytes)\n".encode()
            )
        return subprocess.CompletedProcess(cmd, 0)

    version = "2026.12.3"

    def invoke(self, runner=None, version="2026.12.3", bound=None):
        self.version = version
        env = {
            "FLEET_CI_HEAD_REVISION": bound or self.source,
            "OTA_PASSWORD": "not-forwarded",
            "KUBECONFIG": "/not-forwarded",
        }
        out = io.StringIO()
        selected = runner or self.fake_compile

        def dispatch(cmd, **kw):
            # Only ESPHome is faked.
            return REAL_RUN(cmd, **kw) if cmd[0] in ("git", sys.executable) else selected(cmd, **kw)

        with (
            patch.dict(os.environ, env),
            patch.object(importlib.metadata, "version", return_value=version),
            patch.object(subprocess, "run", side_effect=dispatch),
            contextlib.redirect_stdout(out),
        ):
            MODULE.main()
        self.printed = out.getvalue()
        return json.loads(self.printed.split("FIRMWARE_SECRETLESS_RECEIPT=")[1])

    def test_the_firmware_compiles_and_real_generated_cpp_negative_is_required(self):
        # An ignored operator secret and symlink are not read/exported.
        (self.root / "firmware/secrets.yaml").symlink_to("/definitely-not-readable-live-secret")
        receipt = self.invoke()
        self.assertEqual([x["target"] for x in receipt["targets"]], ["greenhouse"])
        self.assertFalse(receipt["deployable"])
        self.assertFalse(receipt["physical_qualification"])
        self.assertEqual(receipt["generated_cpp_negative"]["result"], "expected_compile_failure")
        self.assertEqual(sum(c[-2] == "compile" for c, _ in self.commands), 2)
        self.assertEqual(
            (self.root / "firmware/greenhouse.yaml").read_text(),
            "api:\n  services:\n    - service: example\n      then: []\n",
        )

    def test_only_the_toolchain_of_the_job_image_is_used(self):
        # #1535: a check never downloads the framework or the compiler.
        receipt = self.invoke()
        self.assertEqual({kw["env"]["ESPHOME_ESP_IDF_PREFIX"] for _, kw in self.commands}, {str(self.esp_idf)})
        self.assertEqual(receipt["tools"], {"cmake": "3.30.2", "xtensa-esp-elf": "esp-14.2.0_20260121"})
        self.commands.clear()
        shutil.rmtree(self.esp_idf / "frameworks")
        with self.assertRaisesRegex(RuntimeError, "no ESP-IDF in .*: this check needs the image of ci/esphome-ci"):
            self.invoke()
        self.assertFalse(self.commands)

    def test_normal_compiler_failure_is_not_a_pass(self):
        def failing(cmd, **kw):
            if cmd[-2] == "compile":
                raise subprocess.CalledProcessError(1, cmd)
            return self.fake_compile(cmd, **kw)

        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke(failing)

    def test_both_toolchains_of_the_move_compile_and_are_recorded(self):
        # The job image moves after this merges, so both compile; the receipt names the installed one and its index.
        self.assertEqual(MODULE.VERSION, "2026.12.3")
        expected = {
            "2026.11.1": "ghcr.io/esphome/esphome@sha256:eb1a5383cb1ce62df8683d7d728deaa5d8d78f0de0c6dccc9e3215cda53a1c6f",
            "2026.12.3": "ghcr.io/esphome/esphome@sha256:0031eae10309bf8c5afaac5648098f10462d6641ac79c2b3af9fd17cf0232cad",
        }
        self.assertEqual(MODULE.ACCEPTED_TOOLCHAINS, expected)
        self.assertEqual(MODULE.IMAGE, expected[MODULE.VERSION])
        for version, image in expected.items():
            self.commands.clear()
            receipt = self.invoke(version=version)
            self.assertEqual(receipt["esphome_version"], version)
            self.assertEqual(receipt["toolchain_image"], image)
            # The toolchain is ESPHome's default, so nothing selects one.
            self.assertEqual({tuple(c[:3]) for c, _ in self.commands}, {("esphome", "-s", "fw_version")})

    def test_2026_6_5_is_refused_before_compilation(self):
        with self.assertRaisesRegex(RuntimeError, "wrong ESPHome"):
            self.invoke(version="2026.6.5")
        self.assertFalse(self.commands)

    def test_a_build_without_the_api_correction_is_refused(self):
        # patch.py ends like this when the compiled sources are not the corrected ones (tests/test_api_deferred_batch_patch.py).
        self.correction.write_text(
            "import sys\nassert sys.argv[1].endswith('/build/greenhouse')\nsys.exit('2026.11.1 2026.12.3')\n"
        )
        self.commit()
        self.source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        with self.assertRaisesRegex(subprocess.CalledProcessError, "api_batch_patch/patch.py"):
            self.invoke()

    def test_a_build_whose_credentials_the_release_builder_would_not_find_is_refused(self):
        # 2026.12 wrapped the Wi-Fi literals: only the release builder noticed, after the image had moved.
        self.invoke()
        self.assertIn("FIRMWARE_CREDENTIAL_CHECK target=greenhouse PASS", self.printed)
        self.main_cpp = self.main_cpp.replace("ESPHOME_F(", "ANOTHER_FORM(")
        with self.assertRaisesRegex(ValueError, "compile-time credential check failed"):
            self.invoke()

    def test_dummy_api_key_is_a_labelled_32_byte_non_zero_key(self):
        # ESPHome rejects the all-zeros key; the dummy must decode to 32 bytes and say what it is.
        line = [x for x in MODULE.DUMMY.splitlines() if x.startswith("api_encryption_key: ")]
        self.assertEqual(len(line), 1)
        raw = base64.b64decode(line[0].split(": ", 1)[1], validate=True)
        self.assertEqual(len(raw), 32)
        self.assertNotEqual(raw, bytes(32))
        self.assertEqual(raw, MODULE.DUMMY_API_KEY_TEXT)
        self.assertIn(b"CI-NONDEPLOYABLE", raw)

    def test_the_correction_must_cover_every_accepted_toolchain(self):
        self.correction.write_text("VERSION='2026.11.1'\n")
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
        # Review F3-UR-4 (RULINGS W9a): one FIRMWARE_STATIC_DRAM line, the limit 114,128 B.
        self.ram_used = 114128
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            MODULE.static_dram_gate(b"RAM:   [======    ]  63.1% (used 114128 bytes from 180736 bytes)\n")
        self.assertEqual(
            out.getvalue().strip(), "FIRMWARE_STATIC_DRAM target=greenhouse used=114128 limit=114128 of=180736 PASS"
        )
        receipt = self.invoke()
        self.assertEqual([t["static_dram_bytes"] for t in receipt["targets"]], [114128])
        self.ram_used = 114129
        with self.assertRaisesRegex(RuntimeError, "static DRAM 114129 B above the 114128 B limit"):
            self.invoke()
        with self.assertRaisesRegex(RuntimeError, "no RAM line"):
            MODULE.static_dram_gate(b"[1200/1203] Linking CXX executable greenhouse.elf\n")

    def test_image_size_gate_fails_above_85_percent_of_the_ota_slot(self):
        # #1719: the image may fill at most 85 % of the 0x1C0000 B app slot (1,559,756 B).
        self.assertEqual(MODULE.IMAGE_LIMIT_BYTES, 1559756)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            MODULE.image_size_gate(1559756)
        self.assertEqual(
            out.getvalue().strip(),
            "FIRMWARE_IMAGE_SIZE target=greenhouse bytes=1559756 limit=1559756 slot=1835008 pct=85.0 PASS",
        )
        with self.assertRaisesRegex(RuntimeError, "image 1559757 B above 1559756 B"):
            MODULE.image_size_gate(1559757)
        # The compile path applies it to the image: the fixture image passes, a lowered limit fails.
        receipt = self.invoke()
        self.assertTrue(all(0 < t["binary_bytes"] <= MODULE.IMAGE_LIMIT_BYTES for t in receipt["targets"]))
        with patch.object(MODULE, "IMAGE_LIMIT_BYTES", 4):
            with self.assertRaisesRegex(RuntimeError, "above 4 B, 85 % of the"):
                self.invoke()

    def test_the_check_prints_what_was_built(self):
        (target,) = self.invoke()["targets"]
        for line in (
            "FIRMWARE_BUILD target=greenhouse esphome=2026.12.3 toolchain=esp-idf esp_idf=5.5.4",
            f"FIRMWARE_PARTITION_TABLE target=greenhouse sha256={MODULE.PARTITION_TABLE_SHA256} PASS",
            f"FIRMWARE_SDKCONFIG target=greenhouse sha256={hashlib.sha256(SDKCONFIG.encode()).hexdigest()} PASS",
            f"::group::sdkconfig.greenhouse\n{SDKCONFIG}\n::endgroup::",
        ):
            self.assertIn(line + "\n", self.printed)
        self.assertEqual(target["toolchain"], "esp-idf")
        self.assertEqual(target["partition_table_sha256"], MODULE.PARTITION_TABLE_SHA256)
        self.assertEqual(target["sdkconfig_sha256"], hashlib.sha256(SDKCONFIG.encode()).hexdigest())

    def test_only_the_controllers_partition_table_is_accepted(self):
        # An update over the air cannot change the table, so firmware/partitions.csv has the controller's rows (#2223).
        rows = [f"{name}@{offset:#x}+{size:#x}" for name, _, _, offset, size in ROWS]
        self.assertEqual(",".join(rows), CONTROLLER_PARTITIONS)
        self.assertEqual(hashlib.sha256(partition_table(ROWS)).hexdigest(), MODULE.PARTITION_TABLE_SHA256)
        # What ESPHome writes on its own: 12 KB more for the stored settings.
        self.partition_table = partition_table([*ROWS[:-1], (*ROWS[-1][:-1], 0x70000)])
        with self.assertRaisesRegex(RuntimeError, "not the controller's partition table"):
            self.invoke()

    def test_a_boot_setting_must_not_change(self):
        changes = [
            ("CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y", "# CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE is not set"),
            ("# CONFIG_SECURE_BOOT is not set", "CONFIG_SECURE_BOOT=y"),
            # What ESP-IDF 5.5.4 writes for QIO: the option without a suffix stays at "dio".
            (
                "CONFIG_ESPTOOLPY_FLASHMODE_DIO=y",
                "CONFIG_ESPTOOLPY_FLASHMODE_QIO=y\n# CONFIG_ESPTOOLPY_FLASHMODE_DIO is not set\n"
                'CONFIG_ESPTOOLPY_FLASHMODE="dio"',
            ),
        ]
        for old, new in changes:
            self.assertEqual(SDKCONFIG.count(old + "\n"), 1)
            self.sdkconfig = SDKCONFIG.replace(old, new)
            name = old.removeprefix("# ").split("=")[0].split(" ")[0]
            with self.assertRaisesRegex(RuntimeError, f"must not change with an update over the air: .'{name}'"):
                self.invoke()


class EsphomeCiImageTest(unittest.TestCase):
    """#1535: the job image holds the toolchain the firmware compiles with."""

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

    def baked_yaml(self):
        """The configuration that the recipe writes with printf and compiles."""
        dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
        lines = dockerfile.split("> /tmp/esp-idf-bake/bake.yaml;", 1)[0].rsplit("printf '%s\\n' \\\n", 1)[1]
        return "\n" + "\n".join(line.strip().strip("\\").strip().strip("'") for line in lines.splitlines())

    def test_the_toolchain_is_baked_for_the_same_board_and_esp_idf(self):
        firmware = self.esp32_block((ROOT / "firmware/greenhouse.yaml").read_text())
        self.assertEqual(set(firmware), {"board", "type", "version"})
        baked = self.baked_yaml()
        self.assertEqual(self.esp32_block(baked), firmware)
        # Their managed components are the firmware's four, so the image has the copies.
        for component in ("wifi", "api", "json"):
            self.assertIn(f"\n{component}:", baked)
        dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
        self.assertIn(MODULE.IMAGE.split("@", 1)[1], dockerfile)
        self.assertIn(f"ENV ESPHOME_ESP_IDF_PREFIX={MODULE.ESP_IDF_PREFIX}\n", dockerfile)
        steps = [
            "esphome compile /tmp/esp-idf-bake/bake.yaml && break",
            '--python "$idf_python" cryptography==50.0.2',
            "urllib3==2.8.0;",
            "rm -rf /tmp/esp-idf-bake/.esphome",
            # The compile that proves the image: nothing can be downloaded any more.
            "http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9",
            "esphome compile /tmp/esp-idf-bake/bake.yaml;",
            "chmod -R a+rwX /opt/verdify-esp-idf",
        ]
        recipe = dockerfile.split("ENV ESPHOME_ESP_IDF_PREFIX", 1)[1]
        places = [recipe.index(step) for step in steps]
        self.assertEqual(places, sorted(places))

    def test_job_image_takes_debian_security_updates_before_the_bake(self):
        # #1965: the base ships no Debian updates; the upgrade and its version
        # floor must run before the toolchain bake so a rebuild cannot regress.
        dockerfile = (ROOT / "ci/esphome-ci.Dockerfile").read_text()
        upgrade = dockerfile.index("apt-get -y upgrade;")
        self.assertLess(dockerfile.index("apt-get update;"), upgrade)
        self.assertLess(upgrade, dockerfile.index("rm -rf /var/lib/apt/lists/*"))
        floor = dockerfile.index('linux-libc-dev)" ge 6.12.122-1')
        self.assertLess(upgrade, floor)
        bake = dockerfile.index("esphome compile")
        self.assertLess(floor, bake)
        self.assertNotIn("\nUSER ", dockerfile)
        python_fixes = dockerfile.index("floor = {'uv': '0.13.4', 'anyio': '4.14.2', 'certifi': '2026.10.18'")
        self.assertIn("'pillow': '13.0.0'", dockerfile)
        self.assertLess(dockerfile.index("pip install --no-cache-dir uv==0.13.4"), python_fixes)
        self.assertLess(python_fixes, bake)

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
