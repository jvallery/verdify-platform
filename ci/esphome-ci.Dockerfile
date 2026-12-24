# ============================================================================
# verdify-esphome-ci: the job image of the verdify-platform-ci-esphome ARC set
# (jvallery/estate-ci runners.yaml), which runs ci/gha/firmware_secretless_compile.py.
#
# Why (#1535): the plain ESPHome image downloads ESP-IDF and the compiler from
# github.com release assets on every run, and those downloads (HTTP 504) failed
# half of the failing main runs. This image installs them once, at build time,
# into /opt/verdify-esp-idf, which the compile job and the release builder then
# use in place. Each ARC job gets a fresh container, so the directory is still
# private to one run.
#
# The esp32 block below must match firmware/greenhouse.yaml (board, framework
# type, version): tests/test_gha_firmware_secretless_compile.py fails when it
# drifts. After a change, build.yml builds verdifyconsultancy/verdify-esphome-ci
# (path impact, profile esphome-ci); repin the ci-esphome job_image in estate-ci
# runners.yaml.
#
# Base: ESPHome 2026.11.1 (#1989), the zot mirror of the upstream index digest
# (estate-ci mirrors.txt). Copies nothing from the repository.
# ============================================================================
FROM registry.vallery.net/jvallery/estate-ci/mirror/ghcr.io/esphome/esphome@sha256:eb1a5383cb1ce62df8683d7d728deaa5d8d78f0de0c6dccc9e3215cda53a1c6f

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
RUN set -eux; \
    pip install --no-cache-dir uv==0.13.4; \
    python3 -c "import importlib.metadata as m; v = lambda s: tuple(int(x) for x in s.split('.')[:3]); floor = {'uv': '0.13.4', 'anyio': '4.14.2', 'certifi': '2026.10.18', 'brotli': '1.2.1', 'pillow': '13.0.0', 'aiohttp': '3.14.4', 'cryptography': '50.0.2', 'urllib3': '2.8.0', 'py7zr': '1.1.4'}; low = {p: m.version(p) for p in floor if v(m.version(p)) < v(floor[p])}; assert not low, low"; \
    python3 -c "import esphome.components.wifi.wpa2_eap; from cryptography import x509; from cryptography.hazmat.backends import default_backend; from cryptography.hazmat.primitives.serialization import load_pem_private_key; from cryptography.hazmat.primitives.asymmetric import ec, rsa, ed448, ed25519"

# ESPHome's native ESP-IDF toolchain (#2223) installs everything below this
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
# raised to ESPHome's own version. The second compile starts from an empty build
# directory, uses the raised version and stands behind a dead proxy: it fails when
# a compile in this image still needs a download. The first one is retried because
# the downloads are flaky.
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
      esphome compile /tmp/esp-idf-bake/bake.yaml && break; \
      [ "$attempt" -lt 3 ]; \
      sleep 30; \
    done; \
    idf_python=/opt/verdify-esp-idf/penvs/5.5.4/bin/python; \
    uv pip install --no-cache-dir --python "$idf_python" cryptography==50.0.2 urllib3==2.8.0; \
    rm -rf /tmp/esp-idf-bake/.esphome; \
    http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 \
      esphome compile /tmp/esp-idf-bake/bake.yaml; \
    "$idf_python" -c "import importlib.metadata as m; assert m.version('cryptography') == '50.0.2', m.version('cryptography')"; \
    "$idf_python" -c "import importlib.metadata as m; assert m.version('urllib3') == '2.8.0', m.version('urllib3')"; \
    rm -rf /tmp/esp-idf-bake /opt/verdify-esp-idf/ccache /root/.cache; \
    chmod -R a+rwX /opt/verdify-esp-idf
