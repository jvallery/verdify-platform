#!/usr/bin/env python3
"""Does this exact commit hold a FULL climate law simulation receipt? (#1984)

    python3 scripts/climate-law-sim-receipt.py <full-sha> [--repo OWNER/NAME]

The closed-loop simulation (firmware/test/climate_law_sim.py) runs its full weather year in CI only when one of its
inputs changes, on the nightly run and on a full-run dispatch; other runs use its two-week quick mode. A firmware
release must not rest on a quick run, so the release paths call this first: `scripts/firmware-release-job.py build`
and `flash` with --submit, and `make firmware-deploy`. It exits 0 only when a `ci` run's validate-containment-firmware
job succeeded and logged

    CLIMATE_LAW_SIM_RECEIPT tree=<tree> mode=full ... toolchain=<digest>

with <tree> equal to `git rev-parse <sha>^{tree}`, so the simulation ran on byte for byte the tree that is released,
and <digest> equal to the toolchain of the newest full receipt CI has produced (ci/gha/climate_law_sim_toolchain.py:
the compiler, Python and the resolved packages the harness imports), observed within the last MAX_AGE_HOURS. Those
are not paths of this repository, so path impact cannot see them change; the nightly full run (daily) observes them,
and 48 hours allow one missed night, whose failure raises the scheduled-workflow alert.
It looks at the runs of the commit itself (push, nightly, dispatch), at the pull request it merged (whose tested tree
equals the commit's only if main did not move in between), and at the latest successful nightly runs. A quick
receipt, another tree, another toolchain, a stale observation, a failed job or any API error is a refusal (exit 1).

To get a full receipt for a commit that has none, run ci with full-run on a branch whose head is that commit:

    git push origin <sha>:refs/heads/sim-receipt/<sha12>
    gh workflow run ci.yml --ref sim-receipt/<sha12> -f full-run=true

then delete the branch when the run has passed. Reads GitHub through the authenticated `gh` CLI; standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys

SHA = re.compile(r"^[0-9a-f]{40}$")
RECEIPT = re.compile(
    r"CLIMATE_LAW_SIM_RECEIPT tree=([0-9a-f]{40}) mode=(full|quick)\b[^\n]*? toolchain=([0-9a-f]{16})\b"
)
JOB_SUFFIX = "validate-containment-firmware"
MAX_AGE_HOURS = 48


class GhApi:
    """GET through the gh CLI (the operator's own login)."""

    def __init__(self, repo: str):
        self.repo = repo

    def _get(self, path: str) -> str:
        return subprocess.run(
            ["gh", "api", "-H", "Accept: application/vnd.github+json", f"repos/{self.repo}/{path}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def json(self, path: str):
        return json.loads(self._get(path))

    def text(self, path: str) -> str:
        return self._get(path)


def candidate_runs(api, sha: str) -> list[dict]:
    """ci.yml runs of the commit itself, then of the pull request it merged."""
    runs = list(api.json(f"actions/workflows/ci.yml/runs?head_sha={sha}&per_page=50")["workflow_runs"])
    for pull in api.json(f"commits/{sha}/pulls"):
        head = (pull.get("head") or {}).get("sha", "")
        if pull.get("merge_commit_sha") == sha and pull.get("merged_at") and SHA.fullmatch(head):
            runs += api.json(f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=50")[
                "workflow_runs"
            ]
    return runs


def receipts(api, runs: list[dict]) -> list[dict]:
    """Every successful containment job's receipt line in these runs, with the job's completion time."""
    found = []
    for run in runs:
        jobs = api.json(f"actions/runs/{int(run['id'])}/jobs?filter=all&per_page=100")["jobs"]
        for job in jobs:
            if not str(job.get("name", "")).endswith(JOB_SUFFIX) or job.get("conclusion") != "success":
                continue
            completed = datetime.datetime.fromisoformat(str(job["completed_at"]).replace("Z", "+00:00"))
            for tree, mode, toolchain in RECEIPT.findall(api.text(f"actions/jobs/{int(job['id'])}/logs")):
                found.append(
                    {
                        "tree": tree,
                        "mode": mode,
                        "toolchain": toolchain,
                        "completed": completed,
                        "url": job.get("html_url"),
                    }
                )
    return found


def nightly_runs(api) -> list[dict]:
    return api.json("actions/workflows/ci.yml/runs?event=schedule&status=success&per_page=3")["workflow_runs"]


def check(api, sha: str, tree: str, now: datetime.datetime | None = None) -> tuple[bool, str]:
    now = now or datetime.datetime.now(datetime.UTC)
    found = receipts(api, candidate_runs(api, sha))
    exact = [r for r in found if r["tree"] == tree and r["mode"] == "full"]
    if not exact:
        quick = [r for r in found if r["tree"] == tree and r["mode"] == "quick"]
        if quick:
            return (
                False,
                f"only a quick climate law simulation ran on tree {tree} ({quick[0]['url']}); a release needs a full one",
            )
        return False, f"no full climate law simulation receipt for tree {tree} of {sha}"
    observed = exact + [r for r in receipts(api, nightly_runs(api)) if r["mode"] == "full"]
    newest = max(observed, key=lambda r: r["completed"])
    age = (now - newest["completed"]).total_seconds() / 3600
    if age > MAX_AGE_HOURS:
        return False, (
            f"the newest full simulation receipt is {age:.0f} h old (limit {MAX_AGE_HOURS} h), so the toolchain CI uses "
            "now is unobserved; the nightly run is stale"
        )
    current = [r for r in exact if r["toolchain"] == newest["toolchain"]]
    if not current:
        return False, (
            f"tree {tree} passed the full year only on toolchain {exact[0]['toolchain']}; CI now runs "
            f"{newest['toolchain']} ({newest['url']})"
        )
    return (
        True,
        f"full climate law simulation receipt for tree {tree} on toolchain {newest['toolchain']}: {current[0]['url']}",
    )


def repo_from_remote() -> str:
    url = subprocess.run(["git", "remote", "get-url", "origin"], check=True, capture_output=True, text=True).stdout
    match = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?\s*$", url)
    if not match:
        raise ValueError("origin is not a GitHub remote; pass --repo")
    return match.group(1)


def main(argv: list[str], api=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sha")
    parser.add_argument("--repo", default="")
    args = parser.parse_args(argv)
    if not SHA.fullmatch(args.sha):
        print("climate-law-sim-receipt: a full 40-character commit SHA is required", file=sys.stderr)
        return 2
    try:
        tree = subprocess.run(
            ["git", "rev-parse", f"{args.sha}^{{tree}}"], check=True, capture_output=True, text=True
        ).stdout.strip()
        api = api or GhApi(args.repo or repo_from_remote())
        ok, message = check(api, args.sha, tree)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"climate-law-sim-receipt: refused, receipt unreadable ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    if ok:
        print(message)
        return 0
    sha12 = args.sha[:12]
    print(
        f"climate-law-sim-receipt: refused: {message}. Get one with: git push origin {args.sha}:refs/heads/"
        f"sim-receipt/{sha12} && gh workflow run ci.yml --ref sim-receipt/{sha12} -f full-run=true",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
