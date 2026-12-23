#!/usr/bin/env python3
"""Removes candidate directories of the site build: one by its path, or all that a killed run left behind."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from verdify_public.atomic_directory import cleanup_stale_candidates, discard_candidate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--cleanup-stale", type=Path)
    action.add_argument("--discard-candidate", type=Path)
    parser.add_argument("--min-age-seconds", type=int, default=3600)
    args = parser.parse_args()
    try:
        if args.cleanup_stale is not None:
            if args.min_age_seconds < 0:
                raise ValueError("invalid cleanup arguments")
            cleanup_stale_candidates(args.cleanup_stale, min_age_seconds=args.min_age_seconds)
        else:
            discard_candidate(args.discard_candidate)
    except (OSError, ValueError):
        print("candidate directory cleanup failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
