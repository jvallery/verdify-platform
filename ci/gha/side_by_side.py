#!/usr/bin/env python3
"""The validate part `tests`: the pure-logic tests and the part `rest` of scripts/ci-local.sh, side by side in one job.

usage: side_by_side.py              runs `rest` and SHARDS shards of the pure-logic tests at the same time
       side_by_side.py i/n FILE...  prints shard i (1-based) of n of these test files, balanced by measured time;
                                    scripts/ci-local.sh calls it when PURE_LOGIC_SHARD=i/n is set

Each process is a run of scripts/ci-local.sh with a temporary folder of its own, and its log is printed whole when it
ends. The job fails when a process fails, runs no test, is killed or hangs.

The processes compete for the processors, so no test in these lists may depend on how fast it runs; those that did
broke under pytest-xdist (#1448). A limit in a test that only ends a hang leaves a busy machine room (60 seconds or
more) and is shorter than the hang. A bound that tells a right limit of the code from a wrong one stays close to the
right one: it is measured on the clock `own_time` (tests/conftest.py) or in processor time, and both stand still while
the machine stops the process.
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from campaign_shard import partition

SHARDS = 6
PARTS = {"rest": {"VALIDATE_PART": "rest"}} | {
    f"pure-logic {i}/{SHARDS}": {"VALIDATE_PART": "pure-logic", "PURE_LOGIC_SHARD": f"{i}/{SHARDS}"}
    for i in range(1, SHARDS + 1)
}
# Seconds of the slowest pure-logic files in CI (2026-12-23), and about the mean of all others. They only balance the
# shards: a new file counts as OTHER, the entry of a deleted one does nothing, and the log ends with the time of
# every process.
SLOWEST = {
    "tests/test_k3s_smoke_g10.py": 135,
    "tests/test_prod_sync_paused.py": 125,
    "tests/test_lab_publish_k3s_guard.py": 85,
    "tests/test_db_backup_retry_classifier.py": 55,
    "tests/test_sensor_health_sweep.py": 50,
    "tests/test_runtime_role_cutover_manifests.py": 45,
    "tests/test_operator_writes.py": 35,
    "tests/test_ha_trim.py": 25,
    "tests/test_k3s_smoke_device_monitor.py": 25,
    "tests/test_operator_lights.py": 25,
    "tests/test_gha_ci_light_paths.py": 23,
    "tests/test_climate_law_year.py": 20,
}
OTHER = 2
# A test that runs for ten minutes hangs: pytest prints where, and ends. LIMIT_S stops a process that hangs anywhere
# else before the job's own limit does, which would lose its log. No pytest cache, which all would write to the checkout.
PYTEST_ADDOPTS = "-p no:cacheprovider -o faulthandler_timeout=600 -o faulthandler_exit_on_timeout=true"
LIMIT_S = 1800


def shard(name, files):
    index, count = map(int, name.split("/"))
    if not 1 <= index <= count:
        raise SystemExit(f"invalid shard {name}")
    return partition(files, count, {"seconds": SLOWEST, "default_seconds": OTHER})[index - 1]


def run(part, folder):
    """Runs one part to its end: its name, how it ended ("" when it passed), its seconds and its log."""
    folder.mkdir()
    environment = os.environ | PARTS[part] | {"TMPDIR": str(folder), "PYTEST_ADDOPTS": PYTEST_ADDOPTS}
    started = time.monotonic()
    log = Path(f"{folder}.log")
    with log.open("wb") as output:
        # Started from Python: a process that a shell script starts with `&` ignores SIGINT, which some tests send.
        process = subprocess.Popen(
            ["bash", "scripts/ci-local.sh"],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # so that a hang can be stopped with everything it started
        )
        try:
            code = process.wait(LIMIT_S)
            failure = f"killed by signal {-code}" if code < 0 else f"exit {code}" if code else ""
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            failure = f"hung, stopped after {LIMIT_S} s"
    return part, failure, time.monotonic() - started, log.read_text(errors="replace")


def main():
    print(f"at the same time: {', '.join(PARTS)}; each log follows when its process ends", flush=True)
    summary, failed = [], False
    with (
        tempfile.TemporaryDirectory(prefix="tests-", ignore_cleanup_errors=True) as directory,
        ThreadPoolExecutor(len(PARTS)) as pool,
    ):
        runs = [pool.submit(run, part, Path(directory, str(number))) for number, part in enumerate(PARTS)]
        for ended in as_completed(runs):
            part, failure, seconds, log = ended.result()
            failed = failed or bool(failure)
            summary.append(f"{part}: {f'FAILED ({failure})' if failure else 'passed'}, {seconds:.0f} s")
            print(f"\n==== {summary[-1]} ====\n{log}", flush=True)
    print("\n==== all processes ====", *summary, sep="\n")
    return int(failed)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        raise SystemExit(main())
    print(*shard(sys.argv[1], sys.argv[2:]), sep="\n")
