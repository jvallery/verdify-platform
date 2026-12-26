#!/usr/bin/env python3
"""Run verdify-campaign-ci on databases that never wait for the disk, optionally on one shard of its selection.

usage: campaign_shard.py /usr/local/bin/verdify-campaign-ci
CAMPAIGN_SHARD=i/n keeps shard i (1-based) of n: the selection is split by the
measured seconds in ci/gha/campaign-shard-weights.json, heaviest file first onto
the lightest shard (ties: file name, then the lower shard), so the n shards are
near-equal in time and together run every file exactly once (#1984). Unset or
empty runs the tool's full selection exactly as before.
With CAMPAIGN_PROCESSES=p the split has n*p shards, and i/n runs the i-th p of
them at the same time, on one PostgreSQL toolchain. Every line of their output
starts with the shard's name, for example [4/6]. Their databases share /tmp, and
a run in which it was full fails, also when every test passed.
Beside the first p shards run the tests that need node.
"""

import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WEIGHTS = Path(__file__).with_name("campaign-shard-weights.json")
# tests/test_k3s_smoke_g10.py runs in the validate job, whose image has no node: it skips the tests that need it there.
# This image has node. Those tests carry the mark skipif, and without a node this fails instead of skipping them again.
NODE_TESTS = "node --version && uv run pytest -q -m skipif tests/test_k3s_smoke_g10.py"
# With less free space than this (two WAL segments) a server may already have been refused a new file.
FULL = 32 * 2**20


def partition(files, count, weights=None):
    """The files of each of `count` shards, balanced by measured seconds (deterministic)."""
    if weights is None:
        weights = json.loads(WEIGHTS.read_text())
    seconds, default = weights["seconds"], weights["default_seconds"]
    shards = [[] for _ in range(count)]
    loads = [0] * count
    for name in sorted(files, key=lambda f: (-seconds.get(f, default), f)):
        target = min(range(count), key=lambda i: (loads[i], i))
        shards[target].append(name)
        loads[target] += seconds.get(name, default)
    # Keep the tool's order inside a shard.
    order = {name: position for position, name in enumerate(files)}
    return [sorted(shard, key=order.__getitem__) for shard in shards]


def without_flushes(binaries, directory):
    """The PostgreSQL programs of `binaries`, with an initdb whose servers never flush to disk and keep little WAL.

    Every campaign database is deleted right after its tests, and a flush only protects against a crash of the
    whole machine. On a busy node one flush takes tens of milliseconds, and creating, using and stopping the
    servers needs thousands: the shards spent most of their time waiting for them.
    The WAL has no reader either. By default a server lets it grow to 1 GiB before it deletes any; with these
    limits it stayed under 100 MiB in a load that wrote 560 MiB of it.
    """
    directory.mkdir()
    for program in binaries.iterdir():
        if program.name != "initdb":
            (directory / program.name).symlink_to(program)
    initdb = directory / "initdb"
    settings = "--set fsync=off --set max_wal_size=64MB --set min_wal_size=32MB"
    initdb.write_text(f'#!/bin/sh\nexec {shlex.quote(str(binaries / "initdb"))} --no-sync {settings} "$@"\n')
    initdb.chmod(0o755)
    return directory


def group(index, count, processes):
    """The shards that run `index` of `count` takes when it has several processes."""
    first = (index - 1) * processes + 1
    return [f"{shard}/{count * processes}" for shard in range(first, first + processes)]


def side_by_side(tool, module, shards):
    """Run every shard in a process of its own at the same time; fails when one of them fails or the space ran out."""
    commands = {shard: [sys.executable, __file__, tool] for shard in shards}
    if shards[0].startswith("1/"):
        commands["node"] = ["sh", "-c", NODE_TESTS]
    with tempfile.TemporaryDirectory(prefix="verdify-campaign-shared-") as directory:
        # postgres_bin also sets this process's LD_LIBRARY_PATH, which the shards inherit.
        binaries = module.postgres_bin(Path(directory), timescale=True)
        free, refused, done = [shutil.disk_usage(directory).free], [], threading.Event()

        def watch():
            while not done.wait(0.2):
                free.append(shutil.disk_usage(directory).free)

        def run(shard):
            environment = os.environ | {
                "CAMPAIGN_SHARD": shard,
                "CAMPAIGN_PROCESSES": "1",
                "CAMPAIGN_POSTGRES_BIN": str(binaries),
                "CI_TEST_REPORT": f"{directory}/report-{shard.replace('/', 'of')}.json",
            }
            command = commands[shard]
            with subprocess.Popen(
                command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
            ) as process:
                for line in process.stdout:
                    print(f"[{shard}] {line}", end="", flush=True)
                    if "No space left on device" in line:
                        refused.append(shard)
            return process.returncode

        with ThreadPoolExecutor(len(commands) + 1) as pool:
            pool.submit(watch)
            try:
                codes = list(pool.map(run, commands))
            finally:
                done.set()
    for shard, code in zip(commands, codes, strict=True):
        print(f"campaign shard {shard}: exit {code}", flush=True)
    # Not the free space itself: this log is public, and /tmp can be on the disk of the machine.
    print(f"campaign: the free space in /tmp fell by at most {(free[0] - min(free)) >> 20} MiB", flush=True)
    if refused or min(free) < FULL:
        # A test that expects an error of the database passes on this one too, so the exit codes do not show it.
        print("::error::campaign: there was no space left for the test databases, so no result of this run counts")
        return 1
    return 1 if any(codes) else 0


def main(tool):
    os.environ["PYTEST_ADDOPTS"] = os.environ.get("PYTEST_ADDOPTS", "") + " -rs"
    loader = importlib.machinery.SourceFileLoader("verdify_campaign_ci", tool)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    # "ci / campaign" aggregates these shards (CI audit 2026-11-16), so the tool's
    # selection must hold every dashboard-db file. A tools image that predates the
    # dashboard glob would silently run the legacy set; refuse it.
    dashboard_db = {str(path) for path in Path("tests").glob("test_dashboard_db_*.py")}
    selected_files, _missing = module.selection()
    absent = sorted(dashboard_db - set(selected_files))
    if not dashboard_db or absent:
        raise SystemExit(
            "campaign selection lacks dashboard-db files (move the agents-ci-tools digest): " + ", ".join(absent)
        )

    shard = os.environ.get("CAMPAIGN_SHARD", "")
    index, count = (int(part) for part in (shard or "1/1").split("/"))
    if not 1 <= index <= count:
        raise SystemExit(f"invalid CAMPAIGN_SHARD={shard}")
    processes = int(os.environ.get("CAMPAIGN_PROCESSES") or 1)
    if processes > 1:
        return side_by_side(tool, module, group(index, count, processes))

    # The tool passes this directory to every server it starts and to the tests that start their own.
    toolchain = module.postgres_bin
    shared = os.environ.get("CAMPAIGN_POSTGRES_BIN")
    module.postgres_bin = lambda workspace, **options: without_flushes(
        Path(shared) if shared else toolchain(workspace, **options), workspace / "postgres-without-flushes"
    )

    if shard:
        full_selection = module.selection

        def selection(select=None):
            selected, missing = full_selection(select)
            kept = partition(selected, count)[index - 1]
            print(
                f"campaign shard {index}/{count}: {len(kept)} of {len(selected)} files: " + ", ".join(kept), flush=True
            )
            if not kept:
                raise ValueError(f"campaign shard {shard} selected no files")
            return kept, missing

        module.selection = selection

    return module.main()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
