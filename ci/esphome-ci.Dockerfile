# ============================================================================
# verdify-esphome-ci: the job image of the verdify-platform-ci-esphome ARC set
# (jvallery/estate-ci runners.yaml), which runs ci/gha/firmware_secretless_compile.py.
#
# Why (#1535): the plain ESPHome image installs the pioarduino platform and its
# toolchain packages from github.com release assets on every run, and those
# downloads (HTTP 504) failed half of the failing main runs. This image installs
# them once, at build time, into /opt/verdify-platformio, which the compile job
# then uses in place (the path matters: pioarduino installs its tools and the
# ESP-IDF Python environment by absolute path). Each ARC job gets a fresh
# container, so the directory is still private to one run.
#
# The esp32 block below must match firmware/greenhouse.yaml (board, framework
# type, version, platform_version); firmware/greenhouse-recovery.yaml has no
# esp32 block of its own and inherits it through `packages: base: !include
# greenhouse.yaml`. tests/test_gha_firmware_secretless_compile.py fails when
# either drifts. Only the PlatformIO core (platform, framework and toolchain
# packages, the github.com release assets) is baked: PlatformIO libraries and
# ESP-IDF managed components resolve per build directory from
# registry.platformio.org and components.espressif.com, as before. After a
# change, build.yml builds verdifyconsultancy/verdify-esphome-ci (path impact,
# profile esphome-ci); repin the ci-esphome job_image in estate-ci runners.yaml.
#
# Base: ESPHome 2026.6.5, the zot mirror of the same index digest the set ran
# (estate-ci mirrors.txt). Copies nothing from the repository.
# ============================================================================
FROM registry.vallery.net/jvallery/estate-ci/mirror/ghcr.io/esphome/esphome@sha256:ffe23402d169fc9b8ff29fc3c9fc13b3c47e8a53726fce4569e2280bd534c84c

ENV PLATFORMIO_CORE_DIR=/opt/verdify-platformio

# #1965: take the Debian security updates the base image lacks (it ships none
# of its own), and fail the build if linux-libc-dev is older than the first
# release that fixes its Critical findings, so a rebuild cannot regress.
RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get -y upgrade; \
    rm -rf /var/lib/apt/lists/*; \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' linux-libc-dev)" ge 6.12.117-1

# #1965: the fixed releases of the ESPHome environment's packages (anyio,
# certifi, brotli, aiohttp and urllib3 are unpinned transitive dependencies; uv is
# pinned only by the base image's build). Installed the way the base installs them.
# tornado and py7zr are forced to their patch fixes (6.5.9, 1.1.3) over ESPHome
# 2026.6.5's ==6.5.7 and ==1.1.0 pins; drop both overrides when the ESPHome bump
# brings those versions or later. starlette stays at 0.52.1: platformio 6.1.19
# (ESPHome's pin) requires starlette<0.53.
# cryptography is forced to 50.0.2 (the pin of ESPHome 2026.11.1) over 2026.6.5's
# ==48.0.1: in ESPHome only the wpa2_eap validator imports it (x509 and
# serialization loaders, present in 50) and no firmware config uses eap;
# aioesphomeapi declares cryptography>=48.0.0 and esptool >=43.0.0. pillow is
# forced to 13.0.0 over ESPHome 2026.6.5's ==12.2.0 pin: this image only
# compiles, and no firmware config uses a pillow-backed component (image, font,
# animation, display, online_image, qr_code, lvgl). Drop the pillow override
# when the ESPHome bump brings a pin of 13 or later.
RUN set -eux; \
    pip install --no-cache-dir uv==0.13.4; \
    uv pip install --no-cache-dir anyio==4.14.2 certifi==2026.10.18 brotli==1.2.1 pillow==13.0.0 aiohttp==3.14.4 urllib3==2.8.0 tornado==6.5.9 py7zr==1.1.3 cryptography==50.0.2; \
    python3 -c "import importlib.metadata as m; want = {'uv': '0.13.4', 'anyio': '4.14.2', 'certifi': '2026.10.18', 'brotli': '1.2.1', 'pillow': '13.0.0', 'aiohttp': '3.14.4', 'cryptography': '50.0.2', 'urllib3': '2.8.0', 'tornado': '6.5.9', 'py7zr': '1.1.3'}; got = {p: m.version(p) for p in want}; assert got == want, got"; \
    python3 -c "import esphome.components.wifi.wpa2_eap; from cryptography import x509; from cryptography.hazmat.backends import default_backend; from cryptography.hazmat.primitives.serialization import load_pem_private_key; from cryptography.hazmat.primitives.asymmetric import ec, rsa, ed448, ed25519"

# A minimal config with the firmware's esp32 block installs the same platform,
# framework and toolchain packages; retried because the downloads are flaky.
# The ESP-IDF environment it creates (penv/.espidf-<version>) keeps the
# platform's own cryptography pin (~=44.0.0 in platform 55.3.39): the platform
# reinstalls any other version on every compile, so it is not overridden here.
RUN set -eux; \
    mkdir -p /tmp/toolchain-bake; \
    printf '%s\n' \
      'esphome:' \
      '  name: toolchain-bake' \
      'esp32:' \
      '  board: esp32dev' \
      '  framework:' \
      '    type: esp-idf' \
      '    version: 5.5.4' \
      '    platform_version: 55.3.39' \
      > /tmp/toolchain-bake/bake.yaml; \
    for attempt in 1 2 3; do \
      esphome compile /tmp/toolchain-bake/bake.yaml && break; \
      [ "$attempt" -lt 3 ]; \
      sleep 30; \
    done; \
    test -d /opt/verdify-platformio/platforms; \
    test -d /opt/verdify-platformio/packages; \
    rm -rf /tmp/toolchain-bake /root/.cache; \
    chmod -R a+rwX /opt/verdify-platformio
