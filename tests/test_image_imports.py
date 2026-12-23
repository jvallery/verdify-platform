"""The import lines of the image Dockerfiles, run on exactly the files that their COPY lines bring.

A pull request builds an image only when its recipe changed (buildcheck() in
ci/gha/verdify_path_impact.py). This finds what the build of an unchanged recipe would stop at: a
module that no COPY line brings along, a package that the image does not install, a COPY line that
finds no file. Files, packages and import lines are read from the Dockerfiles, so there is no list
to keep. Nothing here builds an image.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("verdify_path_impact_imports", ROOT / "ci/gha/verdify_path_impact.py")
IMPACT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(IMPACT)


def required(command: str, workdir: Path) -> list[Requirement]:
    """The packages that a `pip install` names. `uv export` writes the file that a later one reads."""
    words, lines = shlex.split(command), []
    if words[0] == "uv":
        groups = tomllib.loads((workdir / "pyproject.toml").read_text())["dependency-groups"]
        group = groups[words[words.index("--only-group") + 1]]
        assert all(isinstance(need, str) for need in group), f"{command}: this test cannot follow include-group"
        (workdir / words[words.index("-o") + 1]).write_text("\n".join(group))
        return []
    for before, word in zip(words[1:], words[2:], strict=False):
        if before == "-r":
            lines += IMPACT.instructions((workdir / word).read_text())  # the same comments and continued lines
        elif not word.startswith("-"):
            lines.append(word)
    return [Requirement(re.split(r" (?:--|#)", line)[0]) for line in lines]


def link_packages(requirements: list[Requirement], folder: Path) -> Path:
    """A folder with the installed files of these packages and of all that they need, and no other package."""
    done: dict[str, set[str]] = {}
    todo = list(requirements)
    while todo:
        requirement = todo.pop()
        name, extras = canonicalize_name(requirement.name), {"", *requirement.extras}
        if extras <= done.get(name, set()):
            continue
        done[name] = done.get(name, set()) | extras
        try:
            distribution = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            continue  # the image has it, this environment does not: an import that needs it fails
        for need in map(Requirement, distribution.requires or ()):
            if need.marker is None or any(need.marker.evaluate({"extra": extra}) for extra in extras):
                todo.append(need)
        for file in distribution.files or ():
            link = folder / file
            if ".." not in file.parts and not link.is_symlink():
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(file.locate())
    return folder


def build_errors(root: Path, files: list[str], dockerfile: str, work: Path) -> list[str]:
    """Follow a Dockerfile, with a folder of work in place of each stage's root: place its files, note
    its packages, run its import lines. Returns what the build would stop at."""
    own_ignore = root / f"{dockerfile}.dockerignore"
    ignore = (own_ignore if own_ignore.is_file() else root / ".dockerignore").read_text()
    errors: list[str] = []
    prefix: list[Requirement] = []  # in a folder that the last stage copies
    own: list[Requirement] = []  # in the stage itself
    placed: dict[Path, str] = {}
    stage = workdir = work

    def write_placed_files() -> None:
        for path, name in placed.items():
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / name, path)

    for number, line in enumerate(IMPACT.instructions((root / dockerfile).read_text())):
        keyword, _, rest = line.partition(" ")
        if keyword == "FROM":
            stage = workdir = work / f"stage-{number}"
            own = []
        elif keyword == "WORKDIR":
            workdir = stage / rest.lstrip("/")
        elif keyword == "COPY" and not rest.startswith("--from="):
            sources, destination = IMPACT.copies(line), rest.split()[-1]
            target = stage / destination[1:] if destination.startswith("/") else workdir / destination
            for source in sources:
                assert not {"*", "?"} & set(source), f"{line}: this test cannot follow a wildcard"
                found = [name for name in files if IMPACT.matches(name, source) and not IMPACT.ignored(name, ignore)]
                if not found and source != ".git":
                    errors.append(f"{line}: {source} is not there")
                for name in found:
                    if (root / name).is_symlink():
                        # COPY keeps it a link, and its target may not be in the image.
                        errors.append(f"{line}: {name} is a link")
                        continue
                    # A folder is copied without its own name; a file into a folder or to a new name.
                    if name != source:
                        path = target / PurePosixPath(name).relative_to(source)
                    else:
                        path = target / Path(name).name if destination.endswith("/") or len(sources) > 1 else target
                    path.unlink(missing_ok=True)
                    placed[path] = name
        elif keyword == "RUN":
            for command in rest.split(" && "):
                if re.match(r"(\S*/)?pip install |uv export ", command):
                    write_placed_files()
                    (prefix if " --prefix=" in command else own).extend(required(command, workdir))
                elif re.match(r"(\S*/)?python -m ", command):
                    # `python -m pip` looks for its modules in the working directory first.
                    for name in sys.stdlib_module_names:
                        if {workdir / f"{name}.py", workdir / name / "__init__.py"} & placed.keys():
                            errors.append(f"{command}: {name} hides a standard module")
                elif code := re.fullmatch(r"(?:\S*/)?" + IMPACT.IMPORT_LINE, command):
                    write_placed_files()
                    packages = link_packages(prefix + own, work / f"packages-{stage.name}")
                    result = subprocess.run(
                        [sys.executable, "-S", "-c", code[1].replace("'/", f"'{stage}/")],
                        cwd=workdir,
                        env={"PYTHONPATH": str(packages)},
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode:
                        errors.append(f"{command} (here {stage} stands for /): {result.stderr}")
    return errors


@pytest.mark.parametrize("dockerfile", IMPACT.PROFILES.values(), ids=IMPACT.PROFILES)
def test_an_image_finds_all_that_it_copies_and_imports(dockerfile, tmp_path):
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
    files = [name for name in names if name and os.path.lexists(ROOT / name)]
    assert build_errors(ROOT, files, dockerfile, tmp_path) == []


def test_the_images_have_the_python_of_the_job_that_runs_this():
    """Otherwise an import line here says nothing about the build (RUN_READS in verdify_path_impact.py)."""
    assert "python:3.13-bookworm" in (ROOT / "ci/validate.Dockerfile").read_text()
    for dockerfile in IMPACT.PROFILES.values():
        lines = IMPACT.instructions((ROOT / dockerfile).read_text())
        if any(re.fullmatch("RUN " + IMPACT.IMPORT_LINE, line) for line in lines):
            assert [line for line in lines if line.startswith("FROM python:3.13-")], dockerfile


DOCKERFILE = """\
FROM python:3.13-slim AS builder
WORKDIR /app
COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt
FROM python:3.13-slim
WORKDIR /app
COPY --from=builder /install /usr/local
COPY app/main.py ./main.py
COPY shared/ ./shared/
RUN python -c "import main"
RUN python -m pip uninstall -y pip
"""
LOCKED = DOCKERFILE.replace(
    "COPY app/requirements.txt ./requirements.txt\nRUN ",
    "COPY uv.txt pyproject.toml ./\nRUN pip install -r uv.txt \\\n"
    "    && uv export -q --frozen --only-group app -o requirements.txt \\\n    && ",
)


def locked(group: str) -> dict[str, str]:
    return {
        "Dockerfile": LOCKED,
        "uv.txt": "# comment\nuv==0.13.9 \\\n    --hash=sha256:00\n",
        "pyproject.toml": f"[dependency-groups]\napp = [{group}]\ndev = ['packaging']\n",
        "app/main.py": "import packaging\n",
    }


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({}, None),
        ({"app/main.py": "import shared.new\n", "shared/new.py": ""}, None),
        ({"app/main.py": "import helper\n", "app/helper.py": ""}, "No module named 'helper'"),
        # A package that these tests need and the image does not install, or does.
        ({"app/main.py": "import packaging\n"}, "No module named 'packaging'"),
        ({"app/main.py": "import packaging\n", "app/requirements.txt": "packaging>=20  # why\n"}, None),
        (locked("'packaging>=20'"), None),
        (locked(""), "No module named 'packaging'"),
        # Installed in the first stage only, without --prefix.
        (locked("") | {"uv.txt": "packaging>=20 \\\n    --hash=sha256:00\n"}, "No module named 'packaging'"),
        ({"shared/__init__.py": None}, "shared is not there"),
        ({".dockerignore": "shared\n"}, "shared is not there"),
        ({"shared/units.py": Path("../app/main.py")}, "shared/units.py is a link"),
        (
            {"Dockerfile": DOCKERFILE.replace("COPY shared/ ./shared/", "COPY shared/ ./"), "shared/queue.py": ""}
            | {"app/main.py": ""},
            "queue hides a standard module",
        ),
    ],
)
def test_it_finds_what_the_build_would_stop_at(changes, error, tmp_path):
    files = {"Dockerfile": DOCKERFILE, ".dockerignore": "", "app/requirements.txt": "pluggy\n"}
    files |= {"app/main.py": "import shared\n", "shared/__init__.py": ""} | changes
    files = {name: text for name, text in files.items() if text is not None}
    for name, text in files.items():
        path = tmp_path / "repo" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, Path):
            path.symlink_to(text)
        else:
            path.write_text(text)
    errors = build_errors(tmp_path / "repo", list(files), "Dockerfile", tmp_path / "image")
    assert errors == [] if error is None else any(error in found for found in errors), errors
