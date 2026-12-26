#!/usr/bin/env python3
"""This repository is public: no file names the exact site, a device, a machine or a private repository.

Reads every tracked file and refuses:

  address     a host on the site's own network. Write a documentation address (RFC 5737: 192.0.2.0/24,
              198.51.100.0/24, 203.0.113.0/24), and put a real endpoint in the ConfigMaps of
              deploy/k8s/SECRETS.md, "Device endpoints".
  position    a latitude or longitude with more than two decimals. Two are enough for the sun.
  device      a hardware (MAC) address, also inside an entity name.
  host        a cluster node or an internal host. Name its role. A host of the maintainer's own domains must be in
              `own_hosts` of deploy/external-hosts.yaml, and a document names only those with the scope `published`.
  repository  a link to a private repository of the maintainer, and in a document also a reference to its issue.

A finding is printed as file, line and kind, never with the text that was found. Standard library only: the required
check `ci / secret-scan` (ci/gha/gitleaks.sh) runs this on every pull request, also on one that changes documents only.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOSTS_FILE = "deploy/external-hosts.yaml"

# What stays, by file. No document and no example file may be here. A row without a finding is an error, so the list
# only gets shorter.
APPLIED = "applied migration: the runner refuses a changed file"
CONSTANT = "site constant in code: changes with the next firmware and database release"
PLACEMENT = "places a workload by node, or says why"
EXCEPTIONS: dict[str, tuple[set[str], str]] = {
    "db/migrations/075-greenhouses-registry.sql": ({"address", "position"}, APPLIED),
    "db/migrations/159-band-season-resolver-guard.sql": ({"address"}, APPLIED),
    "db/migrations/160-orchid-vpd-band-realign-PROPOSAL.sql": ({"address"}, APPLIED),
    "db/migrations/164-zone-vpd-targets-solar-repoint.sql": ({"position"}, APPLIED),
    "db/migrations/165-band-solar-noon-repoint.sql": ({"position"}, APPLIED),
    "db/migrations/186-noaa-solar-phase-parity.sql": ({"position"}, APPLIED),
    "db/migrations/248-shelly-source-interval-accounting.sql": ({"device"}, APPLIED),
    "db/migrations/291-energy-daily-load-magnitude.sql": ({"device"}, APPLIED),
    "db/schema.sql": ({"position"}, CONSTANT),
    "firmware/lib/greenhouse_solar.h": ({"position"}, CONSTANT),
    "ingestor/config.py": ({"position"}, CONSTANT),
    "ingestor/shelly_energy.py": ({"device"}, CONSTANT),
    "ingestor/shelly_modbus.py": ({"device"}, CONSTANT),
    "ingestor/tasks/_common.py": ({"position", "device"}, CONSTANT),
    "scripts/check-solar-constants.py": ({"position"}, CONSTANT),
    "tests/test_dashboard_db_daily_numbers.py": ({"device"}, CONSTANT),
    "tests/test_dashboard_db_energy_daily_291.py": ({"device"}, CONSTANT),
    "tests/test_dashboard_db_water_power_335.py": ({"device"}, CONSTANT),
    "tests/test_shelly_modbus_source.py": ({"device"}, CONSTANT),
    "tests/test_solar_constants_check.py": ({"position"}, CONSTANT),
    "verdify_schemas/solar.py": ({"position"}, CONSTANT),
    "verdify_schemas/tests/test_irrigation_compiler.py": ({"position"}, CONSTANT),
    "verdify_schemas/tests/test_topology.py": ({"position"}, CONSTANT),
    "deploy/k8s/base/ingestor-deployment.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/components/grafana/grafana-render-cache.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/components/greenhouse-brief/cronjob.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/components/setpoint-server/setpoint-server.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/descheduler/policy-configmap.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/overlays/prod/ha-stateless-spread.patch.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/overlays/prod/ingestor-resilience.patch.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/overlays/prod/kustomization.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/overlays/prod/portable-stateful-placement.patch.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/overlays/prod/traefik/verdify-traefik-deployment.yaml": ({"host"}, PLACEMENT),
    "deploy/k8s/overlays/prod/verdify-outbound.yaml": ({"host"}, PLACEMENT),
    "tests/test_ingestor_setpoint_placement.py": ({"host"}, PLACEMENT),
    "tests/test_verdify_traefik_placement.py": ({"host"}, PLACEMENT),
}

PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
# The default pod and service ranges of k3s, the same on every cluster.
K3S = [ipaddress.ip_network(n) for n in ("10.42.0.0/16", "10.43.0.0/16")]
# An address of PRIVATE. The 1 stands before the lookbehind: with a fixed first character `re` jumps from 1 to 1, and the
# scan of all files takes a thirtieth of the time.
ADDRESS = re.compile(r"(1(?<![\d.]1)(?:0|72|92)(?:\.\d{1,3}){3})(/\d{1,2})?(?![\d.]*\d)")

# The other patterns read the text in lower case. Each names the plain words without which it cannot match, because most
# files hold none of them and a search for a word is much faster than one for a pattern.
FINE = r"[1-9]\d{0,2}\.\d{3,}"  # a number with more than two decimals
HEX = "[0-9a-f]"
MAINTAINER = r"(?:jvallery|verdifyconsultancy)"
PUBLIC = r"(?:verdify-platform|weather|\.github)(?:\.git)?(?![\w-])"
PATTERNS: tuple[tuple[str, tuple[str, ...], re.Pattern[str]], ...] = (
    # latitude = N, lat_rad := RADIANS(N), "lon", "-N", with a fine number N; the zenith angle beside them is no place
    (
        "position",
        ("lat", "lon", "lng"),
        re.compile(
            rf"(?:lat|lon|lng)(?<![a-z]...)(?:itude|gitude)?(?![a-z])(?:(?!zenith)[^\n;]){{0,60}}?(?<![\d.]){FINE}"
        ),
    ),
    # N, -N and N/-N, on one line or two
    ("position", ("-", "−"), re.compile(r"(?<![\d.])\d{1,2}\.\d{3,}f?\s*[,/]\s*[-−]\d{2,3}\.\d{3,}")),
    ("position", ("°",), re.compile(rf"(?<![\d.]){FINE}\s*°\s*[nsew]\b")),
    ("device", (":",), re.compile(rf"(?<![0-9a-f:-]){HEX}{{2}}(?::{HEX}{{2}}){{5}}(?![0-9a-f:-])")),
    ("device", ("-",), re.compile(rf"(?<![0-9a-f:-]){HEX}{{2}}(?:-{HEX}{{2}}){{5}}(?![0-9a-f:-])")),
    # sensor.meter_<12 hex digits>_power; not a time such as _202601021530
    ("device", ("_",), re.compile(rf"_(?<=[a-z0-9]_)(?!20\d{{10}}){HEX}{{12}}(?![0-9a-z-])")),
    ("device", ("mac",), re.compile(rf"mac(?<![a-z]mac)(?![a-z])[^\n]{{0,40}}?(?<![0-9a-z-]){HEX}{{12}}(?![0-9a-z-])")),
    ("host", ("vm-", "k3s-"), re.compile(r"(?<![\w.-])(?:vm|k3s)-(?:[a-z0-9]+-)*(?:[a-z]+\d+|\d{3,})(?![\w-])")),
    ("host", ("pve", "proxmox"), re.compile(r"(?<![\w.-])(?:pve|proxmox)-?(?:[a-z]+-?)?\d+(?![\w-])")),
    ("host", ("node",), re.compile(r"node(?<![a-z0-9_]node)-?\d{1,2}(?!\w|\.\w)")),
    ("host", (".lan", ".home", ".internal"), re.compile(r"(?<=//)[\w.-]+\.(?:lan|home|internal|home\.arpa)(?![\w.-])")),
    ("host", (".lan", ".home.arpa"), re.compile(r"(?<![\w.-])[a-z][\w-]*\.(?:lan|home\.arpa)(?![\w-]|\.\w|\()")),
    (
        "repository",
        ("github",),
        re.compile(rf"github(?:usercontent)?\.com[/:](?:repos/)?{MAINTAINER}/(?!{PUBLIC})[\w.-]+"),
    ),
)
ISSUE = re.compile(rf"(?<![\w/]){MAINTAINER}/(?!{PUBLIC})[\w.-]+#\d+")


def is_document(name: str) -> bool:
    path = Path(name)
    return (
        path.parts[0] == "docs"
        or path.suffix.lower() in {".md", ".mdx", ".rst", ".txt"}
        or "example" in path.name.lower()
        or name == "version-register.json"
    )


def own_hosts(text: str) -> dict[str, str]:
    """host -> scope, from the `own_hosts` block of HOSTS_FILE (read without a YAML library)."""
    block = text.partition("\nown_hosts:\n")[2]
    return dict(re.findall(r"^  ([\w.-]+): \{scope: (published|system)\b", block, re.M))


def named_hosts(text: str, hosts: dict[str, str]) -> Iterator[re.Match[str]]:
    """Every host in `text` below a domain of `hosts`."""
    for domain in sorted({".".join(host.split(".")[-2:]) for host in hosts}):
        if domain in text:
            yield from re.finditer(rf"(?<![\w.-])(?:[\w-]+\.)+{re.escape(domain)}(?![\w-]|\.\w)", text)


def addresses(text: str) -> Iterator[re.Match[str]]:
    for match in ADDRESS.finditer(text):
        try:
            address = ipaddress.ip_address(match[1])
        except ValueError:
            continue  # a version number
        if any(match[1] + (match[2] or "") == str(network) for network in PRIVATE):
            continue  # a whole private range names no host
        if any(address in n for n in PRIVATE) and not any(address in n for n in K3S):
            yield match


def scan(name: str, text: str, hosts: dict[str, str]) -> set[tuple[int, str]]:
    """(line, kind) of everything in `text` that the file `name` may not hold, its exceptions included."""
    text = text.lower()
    at = [("address", match) for match in addresses(text)]
    for kind, words, pattern in PATTERNS:
        if any(word in text for word in words):
            at += [(kind, match) for match in pattern.finditer(text)]
    if document := is_document(name):
        at += [("repository", match) for match in ISSUE.finditer(text)]
    allowed = {host for host, scope in hosts.items() if scope == "published" or not document}
    at += [("host", match) for match in named_hosts(text, hosts) if match[0] not in allowed]
    return {(text.count("\n", 0, match.end()) + 1, kind) for kind, match in at}


def tracked(root: Path) -> list[str]:
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    return [name for name in names if name]


def check(root: Path, names: list[str], exceptions: dict[str, tuple[set[str], str]] = EXCEPTIONS) -> list[str]:
    hosts = own_hosts((root / HOSTS_FILE).read_text(encoding="utf-8"))
    if not hosts:
        return [f"{HOSTS_FILE}: own_hosts is missing or cannot be read"]

    def one(name: str) -> tuple[str, set[tuple[int, str]]]:
        path = root / name
        if path.is_symlink() or not path.is_file():
            return name, set()
        try:
            return name, scan(name, path.read_bytes().decode("utf-8"), hosts)
        except UnicodeDecodeError:
            return name, set()  # an image or an archive

    # Opening thousands of small files is mostly waiting for the disk, so read them side by side.
    with ThreadPoolExecutor(max_workers=16) as pool:
        found = dict(pool.map(one, names))
    errors = []
    for name, findings in sorted(found.items()):
        kept = exceptions.get(name, (set(), ""))[0]
        errors += [f"{name}:{line}: {kind}" for line, kind in sorted(findings) if kind not in kept]
    for name, (kinds, _) in exceptions.items():
        gone = kinds - {kind for _, kind in found.get(name, set())}
        errors += [f"{name}: holds no {kind} any more; take it off EXCEPTIONS" for kind in sorted(gone)]
    return errors


def main() -> int:
    names = tracked(ROOT)
    errors = check(ROOT, names)
    if errors:
        sys.stderr.write(
            "Private names in a public repository (scripts/check-private-names.py says what to write):\n  "
        )
        sys.stderr.write("\n  ".join(errors) + "\n")
        return 1
    print(f"private names OK ({len(names)} files, {len(EXCEPTIONS)} with an exception)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
