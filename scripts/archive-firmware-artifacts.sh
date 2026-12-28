#!/usr/bin/env bash
# Archive the exact ESPHome build outputs for a firmware version.
#
# Run after ESPHome compile. With --promote-last-good, also updates the
# rollback target used by scripts/firmware-rollback.sh.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The deployed builder probes this before assembling settings or compiling.
if [[ "${1:-}" == "--format-version" ]]; then
    echo 2
    exit 0
fi

usage() {
    echo "Usage: $0 FIRMWARE_VERSION [--promote-last-good]" >&2
}

FW_VERSION="${1:-}"
if [[ -z "$FW_VERSION" ]]; then
    usage
    exit 2
fi
if [[ ! "$FW_VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
    echo "Invalid firmware version" >&2
    exit 2
fi
shift || true

PROMOTE=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --promote-last-good) PROMOTE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown arg: $1" >&2; usage; exit 2 ;;
    esac
done

REPO_ROOT="${REPO_ROOT:-$(git rev-parse --show-toplevel)}"
REPO_ROOT="$(cd "$REPO_ROOT" && pwd)"
cd "$REPO_ROOT"
PYTHON_BIN="${PYTHON:-python3}"
if [[ -z "${PYTHON:-}" && -x "$REPO_ROOT/.venv/bin/python" ]]; then
    PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
fi
BUILD_DIR="${BUILD_DIR:-$REPO_ROOT/firmware/.esphome/build/greenhouse/build}"
GENERATED_BUILD_DIR="$(dirname "$BUILD_DIR")"
ESPHOME_DATA_ROOT="$(dirname "$(dirname "$GENERATED_BUILD_DIR")")"
ARTIFACT_ROOT="${ARTIFACT_ROOT:-$REPO_ROOT/firmware/artifacts}"
ARCHIVE_NAME="${ARTIFACT_DIRECTORY_NAME:-$FW_VERSION}"
if [[ -n "${ARTIFACT_DIRECTORY_NAME:-}" ]] && [[ ! "$ARCHIVE_NAME" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Immutable artifact directory requires a full source SHA" >&2
    exit 2
fi
DEST="$ARTIFACT_ROOT/$ARCHIVE_NAME"
if [[ -e "$DEST" || -L "$DEST" ]]; then
    echo "Refusing to overwrite an existing firmware archive; retain it for diagnosis and use a new version/source revision" >&2
    exit 1
fi
PROVENANCE_DIR="$DEST/provenance"
SOURCE_SNAPSHOT_DIR="$DEST/source-snapshot"
GENERATED_SOURCE_DIR="$DEST/generated-src"

iso8601_now() {
    date '+%Y-%m-%dT%H:%M:%S%z'
}

required=(
    firmware.ota.bin
    firmware.bin
    firmware.elf
    firmware.map
    firmware.factory.bin
)

# The local compile wrapper removes its temporary link when it exits. Resolve
# its persistent input before copying anything, without logging the path.
SETTINGS_ARGS=()
if [[ -z "${WIFI_SSID:-}" || -z "${WIFI_PASSWORD:-}" || -z "${OTA_PASSWORD:-}" ]]; then
    SECRETS_FILE="$(bash "$SCRIPT_DIR/firmware-esphome-worktree.sh" --secrets-path)"
    SETTINGS_ARGS=(--secrets-file "$SECRETS_FILE")
fi

# ESPHome names these two after the device and the other three firmware.*.
for f in bin map; do
    cp "$BUILD_DIR/greenhouse.$f" "$BUILD_DIR/firmware.$f"
done
for f in "${required[@]}"; do
    if [[ ! -f "$BUILD_DIR/$f" ]]; then
        echo "Missing build artifact: $BUILD_DIR/$f" >&2
        exit 1
    fi
done

mkdir -p "$ARTIFACT_ROOT"
mkdir "$DEST" # Every archive is immutable, including a local version-named archive.
for f in "${required[@]}"; do
    cp "$BUILD_DIR/$f" "$DEST/$f"
done

if [[ -f "$BUILD_DIR/project_description.json" ]]; then
    cp "$BUILD_DIR/project_description.json" "$DEST/project_description.json"
fi
if [[ -f "$ESPHOME_DATA_ROOT/storage/greenhouse.yaml.json" ]]; then
    cp "$ESPHOME_DATA_ROOT/storage/greenhouse.yaml.json" "$DEST/esphome-storage.json"
fi

{
    echo "firmware_version=$FW_VERSION"
    echo "archived_at=$(iso8601_now)"
    echo "source_ref=$(git rev-parse --abbrev-ref HEAD)"
    echo "source_sha=$(git rev-parse HEAD)"
    if git diff --quiet -- . && git diff --cached --quiet -- .; then
        echo "source_dirty=0"
    else
        echo "source_dirty=1"
    fi
    if [[ -n "${FIRMWARE_DEPLOYED_AT:-}" ]]; then
        echo "deployed_at=$FIRMWARE_DEPLOYED_AT"
    fi
    echo "esphome_bin=${ESPHOME_BIN:-${VENV:-.venv}/bin/esphome}"
    echo "build_dir=$BUILD_DIR"
    echo "artifact_dir=$DEST"
    echo "source_provenance_dir=$PROVENANCE_DIR"
    echo "source_snapshot_dir=$SOURCE_SNAPSHOT_DIR"
    echo "generated_source_dir=$GENERATED_SOURCE_DIR"
    echo "addr2line=xtensa-esp32-elf-addr2line -pfiaC -e firmware.elf <PC> <BT...>"
} > "$DEST/metadata.env"

mkdir -p "$PROVENANCE_DIR" "$SOURCE_SNAPSHOT_DIR" "$GENERATED_SOURCE_DIR"
git status --short --branch --untracked-files=all > "$PROVENANCE_DIR/git-status.txt"
git status --porcelain=v1 --branch --untracked-files=all -z > "$PROVENANCE_DIR/git-status.porcelain.z"
git diff --stat -- . > "$PROVENANCE_DIR/git-diff.stat"
git diff --name-status -- . > "$PROVENANCE_DIR/git-diff.name-status"
git diff --binary -- . > "$PROVENANCE_DIR/git-diff.patch"
git diff --cached --binary -- . > "$PROVENANCE_DIR/git-diff-cached.patch"
git ls-files --others --exclude-standard -z -- \
    firmware/greenhouse.yaml \
    firmware/partitions.csv \
    firmware/greenhouse \
    firmware/lib \
    firmware/components \
    > "$PROVENANCE_DIR/untracked-source-files.z"
tr '\0' '\n' < "$PROVENANCE_DIR/untracked-source-files.z" > "$PROVENANCE_DIR/untracked-source-files.txt"

for path in firmware/greenhouse.yaml firmware/partitions.csv firmware/greenhouse firmware/lib firmware/components; do
    if [[ -e "$path" ]]; then
        mkdir -p "$SOURCE_SNAPSHOT_DIR/$(dirname "$path")"
        cp -a "$path" "$SOURCE_SNAPSHOT_DIR/$path"
    fi
done
find "$SOURCE_SNAPSHOT_DIR" -type d -name __pycache__ -prune -exec rm -r {} + # written when ESPHome loads the component

while IFS= read -r -d '' path; do
    [[ -f "$path" ]] || continue
    mkdir -p "$PROVENANCE_DIR/untracked/$(dirname "$path")"
    cp -a "$path" "$PROVENANCE_DIR/untracked/$path"
done < "$PROVENANCE_DIR/untracked-source-files.z"

# Never copy the generated main, even temporarily. The helper checks the build
# before writing a fixed omission notice and the value-free binary locations.
"$PYTHON_BIN" "$SCRIPT_DIR/../deploy/k8s/components/firmware-builder/firmware_release.py" archive-source \
    --main-cpp "$GENERATED_BUILD_DIR/src/main.cpp" --binary "$BUILD_DIR/firmware.ota.bin" \
    --output "$DEST" "${SETTINGS_ARGS[@]}"

for generated_file in esphome.h esphome/core/version.h esphome/components/api/api_connection.h esphome/components/api/api_connection.cpp; do
    if [[ -f "$GENERATED_BUILD_DIR/src/$generated_file" ]]; then
        generated_path="firmware/.esphome/build/greenhouse/src/$generated_file"
        mkdir -p "$GENERATED_SOURCE_DIR/$(dirname "$generated_path")"
        cp -a "$GENERATED_BUILD_DIR/src/$generated_file" "$GENERATED_SOURCE_DIR/$generated_path"
    fi
done

(
    cd "$DEST"
    sha256sum "${required[@]}" > SHA256SUMS
    find provenance source-snapshot generated-src -type f -print0 \
        | sort -z \
        | xargs -0r sha256sum > SOURCE_SHA256SUMS
)

# Verify the archived bytes against the build before updating last-good.
(cd "$BUILD_DIR" && sha256sum "${required[@]}") > "$DEST/BUILD_SHA256SUMS"
(cd "$DEST" && sha256sum -c BUILD_SHA256SUMS)

if [[ "$PROMOTE" -eq 1 ]]; then
    cp "$DEST/firmware.ota.bin" "$ARTIFACT_ROOT/last-good.ota.bin"
    awk '$2 == "firmware.ota.bin" {print $1}' "$DEST/SHA256SUMS" > "$ARTIFACT_ROOT/last-good.sha256"
    printf '%s\n' "$FW_VERSION" > "$ARTIFACT_ROOT/last-good.version"
    cp "$DEST/metadata.env" "$ARTIFACT_ROOT/last-good.metadata.env"
fi

echo "Archived firmware artifacts: $DEST"
if [[ "$PROMOTE" -eq 1 ]]; then
    echo "Promoted rollback target: $FW_VERSION"
fi
