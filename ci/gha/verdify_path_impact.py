#!/usr/bin/env python3
"""Trusted Verdify adapter for the existing exact-checkout validate/build path.

Treat repository Dockerfiles as data, never execute/import repository code.
Unsupported COPY/ignore syntax conservatively rebuilds every registered profile.
No credential, deployment, model or device operation exists in this adapter.
"""

from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import json
import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath

PROFILES = {
    "api": "api/Dockerfile",
    "mcp": "mcp/Dockerfile",
    "ingestor": "ingestor/Dockerfile",
    "migrate": "db/Dockerfile.migrate",
    "setpoint-server": "scripts/Dockerfile.setpoint-server",
    "lab-publisher": "scripts/Dockerfile.lab-publisher",
    # The dashboard.verdify.ai web tier. Its Dockerfile copies only
    # dashboard/ paths, and no Python image copies dashboard/.
    "dashboard-web": "dashboard/Dockerfile",
    # #1113: the derived renderer (upstream image plus Debian's chromium fix). It copies
    # nothing from the repository, so only a change to its Dockerfile builds it.
    "grafana-image-renderer": "grafana/Dockerfile.image-renderer",
    # #1458: the derived TimescaleDB runtime (the pinned upstream digest without its Go
    # binaries, plus Alpine's security updates). It copies nothing from the repository.
    "timescaledb": "db/Dockerfile.timescaledb",
    # #1535: the firmware-secretless-compile job image (the ESPHome mirror plus the
    # PlatformIO platform and toolchain baked in). It copies nothing from the repository.
    "esphome-ci": "ci/esphome-ci.Dockerfile",
    # The verdify-platform-ci job image (python:3.13-bookworm, upgraded, plus PostgreSQL 16
    # and kustomize). It copies only .git/HEAD and the vendored PGDG key.
    "ci-validate": "ci/validate.Dockerfile",
}
# The dashboard tests (vitest and the browser shards) render e2e/fixtures/settings.json at
# test time with scripts/gen-dashboard-settings-fixture.py, so every repository file that
# script imports is a dashboard input (#1722 changed setting_help text and broke a
# browser test the dashboard job never ran). verdify_schemas/__init__.py imports most
# of the package, so this is most of verdify_schemas/*.py; it reads no data files.
# tests/test_gha_ci_light_paths.py recomputes this import closure and fails on drift.
DASHBOARD_FIXTURE_INPUTS = (
    "scripts/gen-dashboard-settings-fixture.py",
    "verdify_schemas/__init__.py",
    "verdify_schemas/activity.py",
    "verdify_schemas/alerts.py",
    "verdify_schemas/band_rows.py",
    "verdify_schemas/catalog.py",
    "verdify_schemas/climate_intent.py",
    "verdify_schemas/climate_law_constants.py",
    "verdify_schemas/crop_profiles.py",
    "verdify_schemas/crops.py",
    "verdify_schemas/daily.py",
    "verdify_schemas/external.py",
    "verdify_schemas/fixed_panel_native_route.py",
    "verdify_schemas/irrigation.py",
    "verdify_schemas/mcp_responses.py",
    "verdify_schemas/media.py",
    "verdify_schemas/operations.py",
    "verdify_schemas/physical_crop_band.py",
    "verdify_schemas/plan.py",
    "verdify_schemas/realized_dryout.py",
    "verdify_schemas/setpoint.py",
    "verdify_schemas/setting_help/__init__.py",
    "verdify_schemas/setting_help/_entry.py",
    "verdify_schemas/setting_help/_planner.py",
    "verdify_schemas/setting_help/_reference.py",
    "verdify_schemas/setting_help/_safety.py",
    "verdify_schemas/setting_help/_scheduled.py",
    "verdify_schemas/setting_values.py",
    "verdify_schemas/solar.py",
    "verdify_schemas/system_infra.py",
    "verdify_schemas/telemetry.py",
    "verdify_schemas/topology.py",
    "verdify_schemas/tunable_registry.py",
    "verdify_schemas/tunables.py",
    "verdify_schemas/views.py",
)
# Check flags beside the profile flags. They select the PR
# checks that run on the exact checkout, not image builds; every fallback sets them all.
CHECKS = {
    # The dashboard package, its contract, the sources its words table reads, and the
    # Python packages that render its settings fixture (group dashboard-fixture), and
    # the scripts the jobs run, so that a change of those is tried before it merges.
    "dashboard-check": (
        "dashboard/**",
        "docs/design/dashboard/openapi/**",
        "firmware/lib/greenhouse_types.h",
        *DASHBOARD_FIXTURE_INPUTS,
        "pyproject.toml",
        "uv.lock",
        "ci/gha/dashboard*.sh",
        "ci/gha/lib.sh",
    ),
    # The ESPHome secretless compile: the firmware tree, the compile program and
    # its job image, and the CI plumbing that runs it. (The firmware logic suites
    # run in every full validate run since #1716 C2.)
    "firmware-check": (
        "firmware/**",
        "ci/esphome-ci.Dockerfile",
        "ci/gha/**",
        ".github/workflows/**",
    ),
    # The climate law simulation's full weather year in validate-containment-firmware
    # (#2216): any path, unless climate_law_year() finds that all of them lie outside it.
    "climate-law-year": ("**",),
}
# Paths outside the climate law simulation (firmware/test/climate_law_sim.py): it neither
# reads nor compiles them, and nothing in them starts it. A pull request that changes
# nothing else runs two weeks of each season instead of the weather year. The list names
# what is outside, so a path nobody thought of runs the year. Left out on purpose:
# firmware/, verdify_schemas/ (the law's constants), ci/, .github/, pyproject.toml, uv.lock, Makefile.
# scripts/ holds the generator of the constants; the files the law reads are in the first two.
# tests/test_climate_law_year.py runs the simulation, records every file it uses and
# fails when one of them is listed here. The job image is not a path of this repository:
# the nightly run, always the full year, covers it.
OUTSIDE_SIMULATION = (
    "*.md",
    "api/**",
    "config/**",
    "dashboard/**",
    "db/**",
    "deploy/**",
    "docs/**",
    "grafana/**",
    "ingestor/**",
    "mcp/**",
    "scripts/**",
    "site/**",
    "templates/**",
    "tests/**",
    "verdify_public/**",
    "verdify_services/**",
    "version-register.json",
)
# The reference simulator with its published figures, the gate that starts the simulation, and
# git's attributes, which can change how the files of every folder below are checked out.
GATE_PATH = "scripts/ci-local.sh"
OUTSIDE_SIMULATION_EXCEPT = ("docs/reviews/control-review-2026-11-15/**", GATE_PATH, "**/.gitattributes")
# The gate also names every test file, one on a line, so each new test changes it. Such a
# line does not touch the simulation; any other changed line of the gate runs the year.
TEST_FILE_LINE = re.compile(r"\s+tests/test_\w+\.py(?: \\)?")
# Carried inputs: files an image copies but never runs. A main push whose only
# changes to an image are carried inputs does not build it, so a documentation
# or test merge moves no pin pull request; the next build of that
# image for any other cause ships them, because every build copies the whole
# checkout. A manual dispatch of build.yml publishes them (--include-carried).
#   docs/**                  the ingestor's site-content corpus, indexed as text.
#   verdify_schemas/tests/** the schema package's tests; no image has pytest.
# tests/test_gha_build_carried_inputs.py checks both directions on the real
# Dockerfiles: these changes select nothing, a source change still selects.
CARRIED_INPUTS = ("docs/**", "verdify_schemas/tests/**")
# The pull request build check ("ci / buildcheck") builds an image when its recipe changed: what
# decides whether the build works (buildcheck()). A RUN line counts as reading every file that its
# stage has copied, except for the commands listed here. Each has a glob for the copied files whose
# content matters to it, "" for none. On main, build.yml builds an image for every changed input that
# is not carried.
IMPORT_LINE = r'python -c "([^"]*)"'
RUN_READS = (
    # These need a file to be there, whatever is in it. A copied file that is gone always builds.
    (r"(chmod|chown -R|cp -a|install -m 0755|mkdir -p|rm -r?f|useradd)( [\w./:*+-]+)+", ""),
    (r"find( [\w./-]+)+ -exec chmod 0644 \{\} \+", ""),
    (r"(! command -v|test ! -e) [\w./-]+", ""),
    # tests/test_image_imports.py runs the import lines on exactly the copied files, with the
    # Python 3.13 that the images have, and finds a module that would get in the way of pip. The lab
    # publisher has Python 3.11, so the package that it imports also builds it.
    (IMPORT_LINE, ""),
    (r"python -m pip uninstall -y pip", ""),
    (r'python3 -c "[^"]*; import verdify_public\.output_policy"', "verdify_public/**"),
    # The dashboard job builds the application on every change below dashboard/. The files directly
    # in that folder configure pnpm and the build.
    (r"pnpm (build|prune --prod --ignore-scripts)", "dashboard/*"),
    # The lab publisher tests its copy of site/.
    (r"(npm test --|node --test)( quartz/[\w./-]+)+", "site/**"),
    (r'node --input-type=module -e "[^"/]*"', "site/**"),
)
# A change of the build check itself, or of the test that stands in for it, builds every image. Of
# ci.yml and of this file only its part counts (buildcheck_lines(), buildcheck_code()).
# .gitattributes can change any file of a checkout.
THIS_FILE = "ci/gha/verdify_path_impact.py"
BUILDCHECK_FILES = (
    "ci/gha/buildcheck*",
    "ci/gha/lib.sh",
    THIS_FILE,
    "tests/test_image_imports.py",
    ".github/workflows/estate-checks.yml",
    ".github/workflows/estate-image-build.yml",
    "**/.gitattributes",
)
CI_WORKFLOW = ".github/workflows/ci.yml"
PIN_PATH = "deploy/k8s/overlays/prod/kustomization.yaml"
# Light paths (CI audit 2026-11-16): a PR or push whose every changed path is in
# one of these classes runs only the checks that prove that class; every other
# required context passes as "not impacted". Any other path selects the full run.
# pins: digest lines of the image pin files (and comment lines, which do not render).
LIGHT_PIN_PATHS = (
    PIN_PATH,
    "deploy/k8s/dashboard/kustomization.yaml",
)
# docs: plain Markdown files (mode 100644, never a symlink) under the documentation
# roots, or top-level *.md, whose basename no test, script, CI file or generator
# names. Markdown anywhere else (cortex_planner prompts, firmware/, dashboard/,
# deploy/, site/, any code tree) is runtime or test input and selects the full run.
# The dashboard OpenAPI folder is read by code (schema tests, the dashboard build).
# docs/ as a whole is copied into the ingestor image as the site-content corpus:
# content, not code, so neither the pull request build check nor a main push builds
# the ingestor for it (RUN_READS, CARRIED_INPUTS).
LIGHT_DOC_ROOTS = ("docs/", "research/")
LIGHT_DOC_EXCLUDED = ("docs/design/dashboard/openapi/",)
REGULAR_FILE = "100644"
LIGHT_DOC_REFERENCE_ROOTS = ("tests", "verdify_schemas/tests", "scripts", "ci", ".github", "Makefile")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
FULL_VALIDATE_PARTS = ["containment-firmware", "tests"]
# One authentic next-main event repairs builds missed before the accepted pin
# checkpoint. These Git object IDs are trusted owner source, never caller inputs.
RECOVERY_EVENT_BASE = "daaa05f366017e38206f6b59e7c7bfa79ed9db94"
RECOVERY_BUILD_BASE = "67f08ccfd2dab0d3ae1c3962057ddc7832d2593a"
RECOVERY_PIN_COMMIT = "43d7cdf7ba338c153c76acfa57cecadd2fa9adf9"
RECOVERY_EVENT_HEAD = "c386f834de7a1acbd1ad74300218ab7922cf6d4b"
SHA = re.compile(r"^[0-9a-f]{40}$")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def blob(root, revision, path):
    return git(root, "show", revision + ":" + path).decode()


def changed_paths(root, base, head, *options):
    names = git(root, "diff", "--name-only", "-z", "--no-renames", *options, base, head).decode()
    return sorted(set(names.split("\0")) - {""})


def copies(text):
    result = []
    for line in text.replace("\\\n", " ").splitlines():
        line = line.strip()
        if not re.match(r"(?i)^(COPY|ADD)\s", line):
            continue
        command, arguments = line.split(None, 1)
        if command.upper() == "ADD":
            raise ValueError("ADD requires conservative rebuild")
        if arguments.startswith("--from="):
            continue
        if arguments.startswith("--") or "$" in arguments or "\\" in arguments:
            raise ValueError("unresolved COPY syntax")
        parts = json.loads(arguments) if arguments.startswith("[") else shlex.split(arguments)
        if len(parts) < 2:
            raise ValueError("COPY has no source/destination")
        for source in parts[:-1]:
            if source.startswith("/") or ".." in PurePosixPath(source).parts:
                raise ValueError("COPY escapes root context")
            result.append(source.removeprefix("./").rstrip("/"))
    return result


@functools.cache
def glob_pattern(pattern):
    # Docker/Go glob '*' cannot cross a directory separator. '**' is the
    # explicit recursive form; '**/' also matches zero directories.
    if any(c in pattern for c in "\\[]"):
        raise ValueError("unsupported glob syntax")
    parts = []
    i = 0
    while i < len(pattern):
        if pattern[i : i + 3] == "**/":
            parts.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            parts.append(".*")
            i += 2
        elif pattern[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(parts))


def glob_match(path, pattern):
    return bool(glob_pattern(pattern).fullmatch(path))


def ignored(path, text):
    """Ordered root-relative Moby patterns including ancestor exclusions.

    Never prune traversal before later negations. Unsupported syntax causes a
    conservative full build at the caller instead of guessed exclusion credit.
    """
    excluded = False
    candidates = [path] + [str(p) for p in PurePosixPath(path).parents if str(p) != "."]
    for raw in text.splitlines():
        rule = raw.strip()
        if not rule or rule.startswith("#") or rule == ".":
            continue
        include = rule.startswith("!")
        rule = rule.lstrip("!").strip("/")
        if any(glob_match(candidate, rule) for candidate in candidates):
            excluded = not include
    return excluded


def matches(path, source):
    if source == ".":
        return True
    # Directory COPY/glob inputs include descendants of each selected directory.
    candidates = [path] + [str(p) for p in PurePosixPath(path).parents if str(p) != "."]
    return any(glob_match(candidate, source) for candidate in candidates)


def publisher_ignore_changed(root, base, head, inputs):
    """An ignore edit matters if it hides or reveals a publisher COPY input."""
    before, after = (blob(root, revision, ".dockerignore") for revision in (base, head))
    # Check both trees, including directory entries. A changed recipe already
    # selects the publisher; keep future wildcard sources conservative.
    if any(source == "." or re.search(r"[*?\[]", source) for source in inputs):
        return True
    for revision in (base, head):
        paths = git(root, "ls-tree", "-rtz", "--name-only", revision, "--", *inputs).decode().split("\0")
        if any(ignored(path, before) != ignored(path, after) for path in paths if path):
            return True
    return False


def carried(path):
    """True for an input an image copies but never runs (CARRIED_INPUTS)."""
    return any(glob_match(path, pattern) for pattern in CARRIED_INPUTS)


def checks_for(paths):
    """Check flags for an exact changed-path list; patterns are trusted constants."""
    return {
        name: any(glob_match(path, pattern) for path in paths for pattern in patterns)
        for name, patterns in CHECKS.items()
    }


def outside_simulation(path):
    """True for a path that cannot change what the climate law simulation computes (OUTSIDE_SIMULATION)."""
    return any(glob_match(path, pattern) for pattern in OUTSIDE_SIMULATION) and not any(
        glob_match(path, pattern) for pattern in OUTSIDE_SIMULATION_EXCEPT
    )


def _gate_without_test_files(root, revision):
    return [line for line in blob(root, revision, GATE_PATH).splitlines() if not TEST_FILE_LINE.fullmatch(line)]


def climate_law_year(root, base, head, paths):
    """False only when every changed path is known to lie outside the climate law simulation."""
    if not paths or not all(path == GATE_PATH or outside_simulation(path) for path in paths):
        return True
    return GATE_PATH in paths and _gate_without_test_files(root, base) != _gate_without_test_files(root, head)


def pin_only(root, base, head, paths):
    if paths != [PIN_PATH]:
        return False
    old, new = blob(root, base, PIN_PATH), blob(root, head, PIN_PATH)

    # Only the digest values of the images that build.yml pins there may differ. Keep
    # every other byte fixed; a spoofed message never suppresses source checks.
    def normalize(text):
        selected = False
        in_images = False
        lines = []
        for line in text.splitlines(keepends=True):
            if line and not line[0].isspace() and not line.startswith("#"):
                in_images = line.rstrip() == "images:"
                selected = False
            if in_images and line.startswith("  - name:"):
                selected = line.strip().removeprefix("- name: ") in {
                    "ghcr.io/verdifyconsultancy/verdify-" + name
                    for name in (
                        "api",
                        "mcp",
                        "ingestor",
                        "migrate",
                        "setpoint-server",
                        "lab-publisher-k3s",
                    )
                }
            if selected:
                line = re.sub(
                    r"^    digest: sha256:[0-9a-f]{64}(?=\n?$)",
                    "    digest: <immutable>",
                    line,
                )
            lines.append(line)
        return "".join(lines)

    return old != new and normalize(old) == normalize(new)


def _mode(root, revision, path):
    """Tree mode of path at revision ("100644" for a plain file), or None if absent."""
    line = git(root, "ls-tree", revision, "--", path).decode().strip()
    return line.split(None, 1)[0] if line else None


def _without_digests(text):
    """Drop comment-only lines and blank every sha256 digest (pin-only comparison)."""
    return [DIGEST.sub("sha256:<digest>", line) for line in text.splitlines() if not line.lstrip().startswith("#")]


def light_pins(root, base, head, paths):
    """Every path is a pin file whose only change is digest values or comments."""
    if not paths or any(path not in LIGHT_PIN_PATHS for path in paths):
        return False
    for path in paths:
        # Added, deleted, a symlink or a mode change: not a digest-only change.
        if _mode(root, base, path) != REGULAR_FILE or _mode(root, head, path) != REGULAR_FILE:
            return False
        old, new = blob(root, base, path), blob(root, head, path)
        if _without_digests(old) != _without_digests(new):
            return False
    return True


def _doc_references(root, head):
    """Text of every file under LIGHT_DOC_REFERENCE_ROOTS at head (read as data)."""
    listing = git(root, "ls-tree", "-r", "-z", "--name-only", head, "--", *LIGHT_DOC_REFERENCE_ROOTS)
    texts = []
    for name in listing.decode().split("\0"):
        if not name or name.endswith((".gz", ".png", ".jpg", ".bin", ".csv")):
            continue
        try:
            texts.append(blob(root, head, name))
        except (subprocess.CalledProcessError, UnicodeDecodeError):
            continue
    return "\n".join(texts)


def _doc_path(path):
    if not path.endswith(".md"):
        return False
    if "/" not in path:
        return True  # top-level Markdown (README.md, AGENTS.md, ...)
    return path.startswith(LIGHT_DOC_ROOTS) and not path.startswith(LIGHT_DOC_EXCLUDED)


def light_docs(root, base, head, paths):
    """Every path is plain documentation Markdown that no test, script or CI file names."""
    if not paths or any(not _doc_path(path) for path in paths):
        return False
    for path in paths:
        # Present at head: a plain file. Deleted: it was a plain file at base.
        mode = _mode(root, head, path) or _mode(root, base, path)
        if mode != REGULAR_FILE:
            return False
    references = _doc_references(root, head)
    return not any(PurePosixPath(path).name in references for path in paths)


def light_class(root, base, head, paths):
    if light_pins(root, base, head, paths):
        return "pins"
    if light_docs(root, base, head, paths):
        return "docs"
    return "none"


def classify(root, base, head, publish=False):
    """Classify base..head. publish=True (a main push that publishes candidates)
    selects an image only when a changed input is more than a carried input."""
    if not SHA.fullmatch(head):
        raise ValueError("source must be exact lowercase SHA")
    if git(root, "rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("checkout differs from requested source")
    result = {
        "schema": "verdify.path-impact/v1",
        "source_revision": head,
        "base_revision": base,
        "mode": "build",
        "profiles": list(PROFILES),
        "reasons": {},
        "checks": dict.fromkeys(CHECKS, True),
        "light": "none",
        "paths_sha256": None,
    }
    if not SHA.fullmatch(base or "") or set(base) == {"0"}:
        result["fallback"] = "missing usable exact base; build all profiles"
        return result
    try:
        paths = changed_paths(root, base, head)
        result["paths_sha256"] = hashlib.sha256(json.dumps(paths, separators=(",", ":")).encode()).hexdigest()
        checks = checks_for(paths)
        checks["climate-law-year"] = climate_law_year(root, base, head, paths)
        result["light"] = light_class(root, base, head, paths)
        if pin_only(root, base, head, paths):
            result.update(
                mode="skip",
                profiles=[],
                reasons={"skip": "digest-only pin diff; no source/runtime input change"},
                checks=checks,
            )
            return result
        selected = {}
        held = {}
        for name, dockerfile in PROFILES.items():
            causes = set()
            for revision in (base, head):
                # A profile added (or removed) between base and head has no
                # Dockerfile on one side; its Dockerfile path is then in paths.
                if subprocess.run(
                    ["git", "-C", str(root), "cat-file", "-e", revision + ":" + dockerfile],
                    capture_output=True,
                ).returncode:
                    continue
                inputs = copies(blob(root, revision, dockerfile))
                ignore = blob(root, revision, ".dockerignore")
                # The ignore file decides which files a COPY line finds: nothing for an image without one.
                recipe = (dockerfile, ".dockerignore") if inputs else (dockerfile,)
                for path in paths:
                    if path in recipe or (
                        not ignored(path, ignore) and any(matches(path, source) for source in inputs)
                    ):
                        causes.add(path)
            if publish and causes and all(carried(path) for path in causes):
                held[name] = len(causes)
                continue
            if causes:
                selected[name] = sorted(causes)
        if selected.get("lab-publisher") == [".dockerignore"]:
            inputs = copies(blob(root, head, PROFILES["lab-publisher"]))
            if not publisher_ignore_changed(root, base, head, inputs):
                del selected["lab-publisher"]
        if held:
            result["carried"] = held
        result.update(
            mode="build" if selected else "validate",
            profiles=list(selected),
            reasons=selected,
            checks=checks,
        )
    except (
        ValueError,
        subprocess.CalledProcessError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        result["fallback"] = "unavailable base/input or unsupported syntax; build all profiles"
        result["checks"] = dict.fromkeys(CHECKS, True)
        result["light"] = "none"
    return result


def instructions(text):
    """The instructions of a Dockerfile, one line each: comments dropped, continued lines joined."""
    kept = [line.rstrip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    return [" ".join(line.split()) for line in "\n".join(kept).replace("\\\n", " ").splitlines()]


def read_by_run(lines, paths):
    """Those of paths, changed files that the image copies, that a RUN line depends on (RUN_READS)."""
    read, stages, copied = set(), {}, []
    for line in lines:
        keyword, _, rest = line.partition(" ")
        if keyword.upper() == "FROM":
            # A stage that continues an earlier one starts with the files of that one.
            words = [word for word in rest.lower().split() if not word.startswith("--")]
            copied = stages[words[-1]] = list(stages.get(words[0], ()))
        elif keyword.upper() == "COPY":
            stage = re.match(r"--from=(\S+)", rest)
            # A stage named by its number, or another image: count every stage so far.
            copied += stages.get(stage[1].lower(), sum(stages.values(), [])) if stage else copies(line)
        elif keyword.upper() == "RUN":
            for command in rest.split(" && "):
                glob = next((glob for pattern, glob in RUN_READS if re.fullmatch(pattern, command)), "**")
                read |= {path for path in paths if glob_match(path, glob) and any(matches(path, s) for s in copied)}
    return read


def buildcheck_lines(workflow):
    """The lines of ci.yml that the build check depends on: all but comments and the other jobs."""
    kept, in_jobs, job = [], False, ""
    for line in workflow.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            in_jobs, job = line.startswith("jobs:"), ""
        elif in_jobs and re.match(r"  \S", line):
            job = line.strip()
        if not job or job.startswith("buildcheck"):
            kept.append(line)
    return kept


def buildcheck_code(source):
    """This file without the functions and constants that have no say in the build check. Most changes
    of this file are about those: the tables of the other checks. What stays is buildcheck() with all
    that it needs, main(), which calls it, and every statement that is not a function or a constant."""
    statements = ast.parse(source).body
    names = [{node.id for node in ast.walk(statement) if isinstance(node, ast.Name)} for statement in statements]
    defined = []
    for statement in statements:
        if isinstance(statement, ast.FunctionDef):
            defined.append({statement.name})
        elif isinstance(statement, ast.Assign) and all(isinstance(target, ast.Name) for target in statement.targets):
            defined.append({target.id for target in statement.targets})
        else:
            defined.append(set())
    # What else main() needs is not followed.
    kept = {number for number, own in enumerate(defined) if own <= {"main"}}
    needed = {"buildcheck"}.union(*(names[number] for number in kept if not defined[number]))
    while more := {number for number, own in enumerate(defined) if own & needed} - kept:
        kept |= more
        needed.update(*(names[number] for number in more))
    return "\n".join(ast.unparse(statements[number]) for number in sorted(kept))


def buildcheck(root, base, head):
    """The images that a pull request builds, each with the changed paths that call for it: its
    Dockerfile, an ignore file if it copies from the repository, a copied file that a RUN line depends
    on, and a copied file that is gone (deleted, renamed, or no plain file any more). An unknown change
    and a change of the check itself build every image."""
    everything = dict.fromkeys(PROFILES, ["unknown change"])
    if not SHA.fullmatch(base or ""):
        return everything
    try:
        paths = changed_paths(root, base, head)
        gone = set(changed_paths(root, base, head, "--diff-filter=DT"))
        check = [path for path in paths if any(glob_match(path, pattern) for pattern in BUILDCHECK_FILES)]
        if CI_WORKFLOW in paths and buildcheck_lines(blob(root, base, CI_WORKFLOW)) != buildcheck_lines(
            blob(root, head, CI_WORKFLOW)
        ):
            check.append(CI_WORKFLOW)
        if THIS_FILE in check and buildcheck_code(blob(root, base, THIS_FILE)) == buildcheck_code(
            blob(root, head, THIS_FILE)
        ):
            check.remove(THIS_FILE)
        if check:
            return dict.fromkeys(PROFILES, check)
        selected = {}
        for name, dockerfile in PROFILES.items():
            lines = instructions(blob(root, head, dockerfile))
            # Kaniko reads <Dockerfile>.dockerignore in place of the root file.
            own_ignore = dockerfile + ".dockerignore"
            ignore = blob(root, head, own_ignore if _mode(root, head, own_ignore) else ".dockerignore")
            sources = copies("\n".join(lines))
            copied = [path for path in paths if any(matches(path, s) for s in sources) and not ignored(path, ignore)]
            causes = ({dockerfile, own_ignore, ".dockerignore"} if sources else {dockerfile}).intersection(paths)
            causes |= gone.intersection(copied) | read_by_run(lines, copied)
            if causes:
                selected[name] = sorted(causes)
        return selected
    except (ValueError, SyntaxError, subprocess.CalledProcessError):
        return everything


def classify_push(root, base, head, include_carried=False):
    original = classify(root, base, head, publish=not include_carried)
    # A genuine candidate publication must never recurse into recovery builds.
    if original["mode"] == "skip" or base != RECOVERY_EVENT_BASE:
        return original
    if head != RECOVERY_EVENT_HEAD:
        raise ValueError("recovery requires the exact accepted next-main source")
    parents = git(root, "rev-list", "--parents", "-n", "1", head).decode().split()
    if parents != [head, RECOVERY_EVENT_BASE]:
        raise ValueError("recovery requires the authentic sole-parent next-main event")
    published = git(root, "rev-list", "--parents", "-n", "1", RECOVERY_PIN_COMMIT).decode().split()
    if len(published) != 2:
        raise ValueError("accepted candidate publication must have one parent")
    paths = git(root, "diff", "--name-only", published[1], RECOVERY_PIN_COMMIT).decode().splitlines()
    if not pin_only(root, published[1], RECOVERY_PIN_COMMIT, paths):
        raise ValueError("accepted candidate publication shape changed")
    # The accepted43d7 publication changed only ingestor. Preserve every other
    # candidate/release byte; this is a trusted exact checkpoint, not caller input.
    accepted_before = (
        "  - name: ghcr.io/verdifyconsultancy/verdify-ingestor\n"
        "    newName: registry.vallery.net/verdifyconsultancy/verdify-ingestor\n"
        "    digest: sha256:6e087f9a170f5feae962129bbc1f51d6fb3852e4e91b03ea294941c0910058c5\n"
    )
    accepted_after = accepted_before.replace(
        "6e087f9a170f5feae962129bbc1f51d6fb3852e4e91b03ea294941c0910058c5",
        "249c7647f3e09a80866d95975372535f68465a0e2f6a12faca3b8c0b17fe2ba2",
    )
    before, after = blob(root, published[1], PIN_PATH), blob(root, RECOVERY_PIN_COMMIT, PIN_PATH)
    if (
        published[1] != RECOVERY_BUILD_BASE
        or before.count(accepted_before) != 1
        or before.replace(accepted_before, accepted_after, 1) != after
    ):
        raise ValueError("accepted publication differs from the exact ingestor checkpoint")
    for ancestor, descendant in (
        (RECOVERY_BUILD_BASE, RECOVERY_PIN_COMMIT),
        (RECOVERY_PIN_COMMIT, base),
    ):
        subprocess.check_call(
            [
                "git",
                "-C",
                str(root),
                "merge-base",
                "--is-ancestor",
                ancestor,
                descendant,
            ]
        )
    result = classify(root, RECOVERY_BUILD_BASE, head)
    if "fallback" in result:
        raise ValueError("recovery source inputs unavailable; refusing ambiguous publication")
    result.update(
        event_base_revision=base,
        recovery_reason="single-event repair of unpublished source since accepted candidate checkpoint",
        accepted_candidate_publication=RECOVERY_PIN_COMMIT,
    )
    return result


def workflow_receipt(workflow):
    """Redacted reducer of existing Argo outputs; missing evidence never passes.

    ROOT/native archival publishes this JSON durably with deployment/rollback
    receipts. This adapter neither creates a second journal nor promotes code.
    """
    parameters = {
        x["name"]: x.get("value", "") for x in workflow.get("spec", {}).get("arguments", {}).get("parameters", [])
    }
    head = parameters.get("revision", parameters.get("head-revision", ""))
    if not SHA.fullmatch(head):
        raise ValueError("workflow does not bind exact source")
    metadata, status = workflow.get("metadata", {}), workflow.get("status", {})
    phase = status.get("phase", "Unknown")
    receipt = {
        "schema": "verdify.delivery-workflow/v1",
        "source_revision": head,
        "workflow_name": metadata.get("name"),
        "workflow_uid": metadata.get("uid"),
        "phase": phase,
        "started_at": status.get("startedAt"),
        "finished_at": status.get("finishedAt"),
        "verdict": "not_accepted",
        "builds": {},
        "evidence_errors": [],
    }
    if not metadata.get("uid"):
        receipt["evidence_errors"].append("workflow UID missing")
    nodes = status.get("nodes", {})
    raw = None
    for node in nodes.values():
        for item in node.get("outputs", {}).get("parameters", []):
            if item["name"] == "path-impact-receipt":
                raw = item.get("value")
    try:
        plan = json.loads(raw) if raw else None
        if (
            not isinstance(plan, dict)
            or plan.get("schema") != "verdify.path-impact/v1"
            or plan.get("source_revision") != head
        ):
            raise ValueError("missing or wrong exact-source classification receipt")
        if plan.get("mode") not in ("build", "validate", "skip") or not isinstance(plan.get("profiles"), list):
            raise ValueError("malformed classification receipt")
        receipt["path_impact"] = plan
        for profile in plan["profiles"]:
            if profile not in PROFILES:
                raise ValueError("unregistered build profile in receipt")
            candidates = [n for n in nodes.values() if n.get("displayName") == "build-" + profile]
            if len(candidates) != 1:
                receipt["evidence_errors"].append(profile + ": unique build node missing")
                continue
            node = candidates[0]
            outputs = {x["name"]: x.get("value") for x in node.get("outputs", {}).get("parameters", [])}
            image = "verdify-lab-publisher-k3s" if profile == "lab-publisher" else "verdify-" + profile
            reference = outputs.get("image-ref", "")
            source = outputs.get("source-revision", outputs.get("resolved-revision"))
            valid = (
                node.get("phase") == "Succeeded"
                and source == head
                and bool(
                    re.fullmatch(
                        re.escape("registry.vallery.net/verdifyconsultancy/" + image) + r"@sha256:[0-9a-f]{64}",
                        reference,
                    )
                )
            )
            receipt["builds"][profile] = {
                "phase": node.get("phase"),
                "source_revision": source if isinstance(source, str) and SHA.fullmatch(source) else None,
                "image_ref": reference if valid else None,
                "accepted": valid,
            }
            if not valid:
                receipt["evidence_errors"].append(profile + ": complete immutable exact-source build receipt missing")
    except (ValueError, TypeError, KeyError) as exc:
        receipt["evidence_errors"].append(str(exc))
    if workflow.get("spec", {}).get("shutdown") in ("Terminate", "Stop"):
        receipt["outcome"] = "cancelled"
    elif phase == "Error":
        receipt["outcome"] = "infrastructure_or_execution_error"
    elif phase == "Failed":
        receipt["outcome"] = "failed; inspect exact stage in retained native receipt"
    elif phase in ("Running", "Pending", "Unknown"):
        receipt["outcome"] = "pending_or_unknown; never restart solely on observation timeout"
    elif phase == "Succeeded" and not receipt["evidence_errors"]:
        receipt.update(verdict="accepted", outcome="succeeded")
    else:
        receipt["outcome"] = "missing_or_invalid_receipt"
    # Failure messages/logs/env are deliberately omitted from the public receipt.
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    p.add_argument(
        "--workflow",
        type=Path,
        help="reduce existing Argo JSON into redacted durable evidence",
    )
    p.add_argument("--base", default="")
    p.add_argument("--head")
    p.add_argument("--output", type=Path)
    p.add_argument("--push", action="store_true")
    p.add_argument(
        "--include-carried",
        action="store_true",
        help="with --push: also publish images whose only changes are carried inputs",
    )
    args = p.parse_args()
    if args.workflow:
        print(
            json.dumps(
                workflow_receipt(json.loads(args.workflow.read_text())),
                sort_keys=True,
                indent=2,
            )
        )
        return
    if not args.root or not args.head or not args.output:
        p.error("classification requires --root, --head and --output")
    if args.push:
        receipt = classify_push(args.root, args.base, args.head, include_carried=args.include_carried)
    else:
        receipt = classify(args.root, args.base, args.head)
        receipt["buildcheck"] = buildcheck(args.root, args.base, args.head)
    # PR validation always runs its gates, including pin-only changes.
    if not args.push and receipt["mode"] == "skip":
        receipt["mode"] = "validate"
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "receipt.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
    (args.output / "mode").write_text(receipt["mode"])
    for name in PROFILES:
        (args.output / name).write_text("true" if name in receipt["profiles"] else "false")
    for name in CHECKS:
        (args.output / name).write_text("true" if receipt["checks"][name] is True else "false")
    # Light path outputs (CI audit 2026-11-16): ci.yml skips or narrows its checks
    # from these; "none" (the fallback) runs everything.
    light = receipt.get("light", "none")
    (args.output / "light").write_text(light)
    # A pins change runs ci.yml's validate-pins job in place of the parts, a docs change runs neither.
    parts = [] if light in ("pins", "docs") else FULL_VALIDATE_PARTS
    (args.output / "validate-parts").write_text(json.dumps(parts, separators=(",", ":")))
    (args.output / "full").write_text("true" if light == "none" else "false")
    print("VERDIFY_PATH_IMPACT=" + json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
