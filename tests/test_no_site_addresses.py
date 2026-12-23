"""This repository is public: no file names a host on the site's own network.

Write a documentation address (RFC 5737: 192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24) as an example,
compute one from a range where a test needs "some private host", and put a real endpoint in the
ConfigMaps of deploy/k8s/SECRETS.md, "Device endpoints".
"""

import ipaddress
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
# The default pod and service ranges of k3s, the same on every cluster.
K3S = [ipaddress.ip_network(n) for n in ("10.42.0.0/16", "10.43.0.0/16")]
# An address of PRIVATE. The 1 stands before the lookbehind: with a fixed first character `re` jumps from 1 to 1, and the
# scan of all files takes a thirtieth of the time.
ADDRESS = re.compile(r"(1(?<![\d.]1)(?:0|72|92)(?:\.\d{1,3}){3})(/\d{1,2})?(?![\d.]*\d)")
# Applied migrations: the runner refuses a changed file, so these three keep their text.
APPLIED = {
    "db/migrations/075-greenhouses-registry.sql",
    "db/migrations/159-band-season-resolver-guard.sql",
    "db/migrations/160-orchid-vpd-band-realign-PROPOSAL.sql",
}


def site_addresses(text):
    for match in ADDRESS.finditer(text):
        try:
            address = ipaddress.ip_address(match[1])
        except ValueError:
            continue  # a version number
        if any(match[1] + (match[2] or "") == str(network) for network in PRIVATE):
            continue  # a whole private range names no host
        if any(address in n for n in PRIVATE) and not any(address in n for n in K3S):
            yield match[0]


def test_the_scan_sees_a_host_and_passes_ranges_defaults_and_examples():
    for host in (str(network[-2]) for network in PRIVATE):
        assert list(site_addresses(f"a {host}:8123 b {host}/32")) == [host, f"{host}/32"]
    assert list(site_addresses("10.0.0.0/8 192.168.0.0/16 10.43.0.10 10.42.0.0/16 192.0.2.10 1.10.0.0.1")) == []


def count_in(name):
    path = ROOT / name
    if name in APPLIED or path.is_symlink() or not path.is_file():
        return name, 0
    try:
        return name, len(set(site_addresses(path.read_bytes().decode("utf-8"))))
    except UnicodeDecodeError:
        return name, 0  # an image or an archive


def test_no_tracked_file_names_a_site_host():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    # Opening thousands of small files is mostly waiting for the disk, so read them side by side.
    with ThreadPoolExecutor(max_workers=32) as pool:
        counts = dict(pool.map(count_in, filter(None, names)))
    assert len(counts) > 1000, "expected the whole repository"
    found = {name: count for name, count in counts.items() if count}
    assert not found, found  # counts only: a failure must not print the address
