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
# type, version, platform_version): tests/test_gha_firmware_secretless_compile.py
# fails when it drifts. Only the PlatformIO core (platform, framework and
# toolchain packages, the github.com release assets) is baked: PlatformIO
# libraries and ESP-IDF managed components resolve per build directory from
# registry.platformio.org and components.espressif.com, as before. After a
# change, build.yml builds verdifyconsultancy/verdify-esphome-ci (path impact,
# profile esphome-ci); repin the ci-esphome job_image in estate-ci runners.yaml.
#
# #2223: the image also holds ESPHome's native ESP-IDF toolchain, in
# /opt/verdify-esp-idf. ESPHome 2027.2.0 drops PlatformIO; the firmware moves to
# the native toolchain first, and then the PlatformIO part of this recipe goes.
#
# Base: ESPHome 2026.11.1 (#1989), the zot mirror of the upstream index digest
# (estate-ci mirrors.txt). Copies nothing from the repository.
# ============================================================================
FROM registry.vallery.net/jvallery/estate-ci/mirror/ghcr.io/esphome/esphome@sha256:eb1a5383cb1ce62df8683d7d728deaa5d8d78f0de0c6dccc9e3215cda53a1c6f

ENV PLATFORMIO_CORE_DIR=/opt/verdify-platformio

# #1965: take the Debian security updates the base image lacks (it ships none
# of its own), and fail the build if linux-libc-dev or passwd is older than the
# release that fixes its findings, so a rebuild cannot regress.
RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get -y upgrade; \
    rm -rf /var/lib/apt/lists/*; \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' linux-libc-dev)" ge 6.12.122-1; \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' passwd)" ge 1:4.17.5-0+deb13u1

# #1965: the fixed releases of the ESPHome environment's packages. The 2026.11.1
# base already ships them or later (its build read anyio 4.16.0, certifi
# 2026.11.20, aiohttp 3.14.5), so forcing the #1965 versions would downgrade them:
# the image now checks them as floors and installs only uv, which the base pins
# at 0.10.1. pillow 13.0.0, cryptography 50.0.2 and py7zr 1.1.4 are ESPHome
# 2026.11.1's own pins. tornado is no longer part of ESPHome (the dashboard moved
# out), so it is not installed. No firmware config uses a pillow-backed component
# (image, font, animation, display, online_image, qr_code, lvgl).
# PlatformIO stays at 6.1.19 (ESPHome 2026.6.5's pin) over 2026.11.1's 6.2.0: the
# SCons in 6.2.0 no longer has SCons.Tool.FortranCommon, which the builder of
# platform 55.3.39 (ESP-IDF 5.5.4, the firmware's pinned pair) imports, so the
# bake failed there (#1989). Keeping the firmware's ESP-IDF unchanged through the
# transition; drop this when the firmware moves to a platform that supports 6.2.
RUN set -eux; \
    pip install --no-cache-dir uv==0.13.4; \
    uv pip install --no-cache-dir platformio==6.1.19; \
    python3 -c "import importlib.metadata as m; assert m.version('platformio') == '6.1.19', m.version('platformio')"; \
    python3 -c "import importlib.metadata as m; v = lambda s: tuple(int(x) for x in s.split('.')[:3]); floor = {'uv': '0.13.4', 'anyio': '4.14.2', 'certifi': '2026.10.18', 'brotli': '1.2.1', 'pillow': '13.0.0', 'aiohttp': '3.14.4', 'cryptography': '50.0.2', 'urllib3': '2.8.0', 'py7zr': '1.1.4'}; low = {p: m.version(p) for p in floor if v(m.version(p)) < v(floor[p])}; assert not low, low"; \
    python3 -c "import esphome.components.wifi.wpa2_eap; from cryptography import x509; from cryptography.hazmat.backends import default_backend; from cryptography.hazmat.primitives.serialization import load_pem_private_key; from cryptography.hazmat.primitives.asymmetric import ec, rsa, ed448, ed25519"

# A minimal config with the firmware's esp32 block installs the same platform,
# framework and toolchain packages; retried because the downloads are flaky.
# It uses the PlatformIO toolchain, as the compile job does: ESPHome 2026.11.1
# defaults ESP32 to its native ESP-IDF toolchain, which uses neither this core
# nor the API patch's PlatformIO extra_script.
# The ESP-IDF environment it creates (penv/.espidf-<version>) gets the
# platform's cryptography pin (~=44.0.0 in platform 55.3.39), which has fixable
# findings. The bake raises it to the version ESPHome itself uses and sets the
# platform's own switch, .pio_skip_pypackages in the framework package:
# without it, the platform reinstalls its pin on every compile. A second
# compile from an empty build directory then runs in the raised environment.
# Drop the raise when the firmware moves to a platform whose pin is fixed.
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
      esphome --toolchain platformio compile /tmp/toolchain-bake/bake.yaml && break; \
      [ "$attempt" -lt 3 ]; \
      sleep 30; \
    done; \
    test -d /opt/verdify-platformio/platforms; \
    test -d /opt/verdify-platformio/packages; \
    idf_python="$(echo /opt/verdify-platformio/penv/.espidf-*/bin/python)"; \
    framework="$(find /opt/verdify-platformio/packages -mindepth 1 -maxdepth 1 -type d -name 'framework-espidf*')"; \
    test -x "$idf_python"; \
    test -d "$framework"; \
    uv pip install --no-cache-dir --python "$idf_python" cryptography==50.0.2; \
    touch "$framework/.pio_skip_pypackages"; \
    rm -rf /tmp/toolchain-bake/.esphome; \
    esphome --toolchain platformio compile /tmp/toolchain-bake/bake.yaml; \
    "$idf_python" -c "import importlib.metadata as m; assert m.version('cryptography') == '50.0.2', m.version('cryptography')"; \
    rm -rf /tmp/toolchain-bake /root/.cache; \
    chmod -R a+rwX /opt/verdify-platformio

# #2223: ESPHome's native ESP-IDF toolchain. It installs everything below this
# folder: the framework and the compiler from github.com, CMake, the framework's
# own Python environment and a copy of the managed components. The job uses the
# folder in place, because the Python environment holds absolute paths.
ENV ESPHOME_ESP_IDF_PREFIX=/opt/verdify-esp-idf

# wifi, the encrypted api and json are in this configuration for the managed
# components they need: they are the firmware's four (mdns, noise-c, libsodium and
# arduinojson), so the image has those copies too.
# Two Python packages are raised. The framework keeps urllib3 below 2, which has
# fixable findings; 2.8.0 is the first release that fixes them all.
# The framework keeps cryptography below 45, which has fixable findings; it is
# raised as above. The second compile starts from an empty build directory, uses
# the raised version and stands behind a dead proxy: it fails when a compile in
# this image still needs a download.
RUN set -eux; \
    mkdir -p /tmp/esp-idf-bake; \
    printf '%s\n' \
      'esphome:' \
      '  name: esp-idf-bake' \
      'esp32:' \
      '  board: esp32dev' \
      '  framework:' \
      '    type: esp-idf' \
      '    version: 5.5.4' \
      'wifi:' \
      '  ssid: esp-idf-bake' \
      'api:' \
      '  encryption:' \
      'json:' \
      > /tmp/esp-idf-bake/bake.yaml; \
    for attempt in 1 2 3; do \
      esphome --toolchain esp-idf compile /tmp/esp-idf-bake/bake.yaml && break; \
      [ "$attempt" -lt 3 ]; \
      sleep 30; \
    done; \
    idf_python=/opt/verdify-esp-idf/penvs/5.5.4/bin/python; \
    uv pip install --no-cache-dir --python "$idf_python" cryptography==50.0.2 urllib3==2.8.0; \
    rm -rf /tmp/esp-idf-bake/.esphome; \
    http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 \
      esphome --toolchain esp-idf compile /tmp/esp-idf-bake/bake.yaml; \
    "$idf_python" -c "import importlib.metadata as m; assert m.version('cryptography') == '50.0.2', m.version('cryptography')"; \
    "$idf_python" -c "import importlib.metadata as m; assert m.version('urllib3') == '2.8.0', m.version('urllib3')"; \
    rm -rf /tmp/esp-idf-bake /opt/verdify-esp-idf/ccache /root/.cache; \
    chmod -R a+rwX /opt/verdify-esp-idf
