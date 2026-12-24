"""Which images a pull request builds ("ci / buildcheck"): those whose recipe it changes.

buildcheck() in ci/gha/verdify_path_impact.py runs on a throwaway git repository that holds this
repository's real Dockerfiles, ignore files and ci.yml. Nothing here builds an image.
"""

from __future__ import annotations

import importlib.util
import json
import re
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GHA = ROOT / "ci" / "gha"
sys.path.insert(0, str(GHA))
spec = importlib.util.spec_from_file_location("buildcheck_matrix_recipe", GHA / "buildcheck_matrix.py")
MATRIX = importlib.util.module_from_spec(spec)
spec.loader.exec_module(MATRIX)
IMPACT = sys.modules["verdify_path_impact"]

CI = ".github/workflows/ci.yml"
WORKFLOW = (ROOT / CI).read_text()
API = "api/Dockerfile"
SELECTION = (ROOT / IMPACT.THIS_FILE).read_text()
REAL = (".dockerignore", CI, IMPACT.THIS_FILE, *IMPACT.PROFILES.values(), "ci/validate.Dockerfile.dockerignore")
# Files that images copy and that no RUN line depends on.
COPIED = (
    "api/main.py",
    "api/product_metrics.py",
    "api/operator_routes/reads.py",
    "config/ai.yaml",
    "dashboard/app/root.tsx",
    "dashboard/bff/proxy.mjs",
    "db/migrations/330-example.sql",
    "docs/notes/guide.md",
    "firmware/greenhouse/controls.yaml",
    "ingestor/ingestor.py",
    "mcp/server.py",
    "scripts/lab-publish-k3s.sh",
    "scripts/setpoint-server.py",
    "verdify_schemas/__init__.py",
    "verdify_schemas/tests/test_schema.py",
    "verdify_services/activity.py",
)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


class Repo:
    def __init__(self, root: Path):
        self.root = root
        for setting in (("init", "-q"), ("config", "user.email", "ci"), ("config", "user.name", "ci")):
            git(root, *setting)
        self.base = ""
        self.base = self.commit({name: (ROOT / name).read_text() for name in REAL} | dict.fromkeys(COPIED, "x = 1\n"))

    def commit(self, edits: dict[str, str | Path | None]) -> str:
        """On top of the base, write each file (a link for a Path, None deletes it); returns the new commit."""
        if self.base:
            git(self.root, "checkout", "-q", self.base)
        for name, content in edits.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            if isinstance(content, Path):
                path.symlink_to(content)
            elif content is not None:
                path.write_text(content)
        git(self.root, "add", "-A", "-f")
        git(self.root, "commit", "-qm", "change", "--allow-empty")
        return git(self.root, "rev-parse", "HEAD")

    def builds(self, edits: dict[str, str | Path | None]) -> dict[str, list[str]]:
        return IMPACT.buildcheck(self.root, self.base, self.commit(edits))


@pytest.fixture(scope="module")
def repo(tmp_path_factory) -> Repo:
    return Repo(tmp_path_factory.mktemp("repo"))


def test_code_and_text_that_an_image_only_copies_build_nothing(repo):
    new = {"db/migrations/331-new.sql": "", "verdify_services/new.py": "", "scripts/new.py": "", "docs/new.md": ""}
    assert repo.builds(dict.fromkeys(COPIED, "x = 2\n") | new) == {}
    assert repo.builds({}) == {}


def test_a_change_of_the_recipe_builds_the_image(repo):
    recipe = {
        "api": [API],
        # The build checks the checksum of the key.
        "ci-validate": ["ci/validate.Dockerfile.dockerignore", "db/qualification/pgdg-ACCC4CF8.asc"],
        "dashboard-web": [
            "dashboard/.npmrc",
            "dashboard/package.json",
            "dashboard/pnpm-lock.yaml",
            "dashboard/vite.config.ts",
        ],
        "esphome-ci": ["ci/esphome-ci.Dockerfile"],
        # The build runs Quartz's tests, and imports the package with a Python of its own.
        "lab-publisher": [
            "site/package-lock.json",
            "site/quartz/publisher.test.mjs",
            "site/quartz/util/path.ts",
            "verdify_public/output_policy.py",
        ],
    }
    changed = {name: (ROOT / name).read_text() if name in REAL else "" for names in recipe.values() for name in names}
    assert repo.builds({name: text + "# changed\n" for name, text in changed.items()}) == recipe
    copying = set(IMPACT.PROFILES) - {"esphome-ci", "grafana-image-renderer", "timescaledb"}
    assert repo.builds({".dockerignore": "docs\n"}) == dict.fromkeys(copying, [".dockerignore"])


def test_each_file_that_the_packages_are_installed_from_builds_the_image(repo):
    files = {}
    for image in ("api", "mcp", "ingestor"):
        lines = IMPACT.instructions((ROOT / IMPACT.PROFILES[image]).read_text())
        install = next(number for number, line in enumerate(lines) if line.startswith("RUN pip install"))
        files[image] = sorted(IMPACT.copies("\n".join(lines[:install])))
        assert files[image], image
    builds = repo.builds({name: "changed\n" for names in files.values() for name in names})
    assert {image: builds.get(image) for image in files} == files


def test_a_copied_file_that_is_gone_builds_the_image(repo):
    edits = {
        "api/product_metrics.py": None,
        "dashboard/bff/proxy.mjs": Path("../app/root.tsx"),
        # Renamed, in a folder that the image copies: a RUN line installs it by its name.
        "scripts/lab-publish-k3s.sh": None,
        "scripts/lab-publish.sh": "x = 1\n",
    }
    assert repo.builds(edits) == {
        "api": ["api/product_metrics.py"],
        "dashboard-web": ["dashboard/bff/proxy.mjs"],
        "lab-publisher": ["scripts/lab-publish-k3s.sh"],
    }


@pytest.mark.parametrize(
    "line",
    [
        "RUN python main.py --check",
        "RUN python -c 'import main'",
        "RUN chmod 0644 main.py; python main.py",
        "RUN chmod 0644 main.py && python main.py",
        "FROM final AS more\nRUN python main.py",
        "FROM python:3.13-slim\nCOPY --from=final /app /app\nRUN python /app/main.py",
        "FROM python:3.13-slim\nCOPY --from=3 /app /app\nRUN python /app/main.py",
    ],
)
def test_a_run_line_that_is_not_listed_depends_on_all_that_its_stage_has_copied(line):
    dockerfile, changed = (ROOT / API).read_text(), ["api/main.py", "docs/notes/guide.md"]
    assert IMPACT.read_by_run(IMPACT.instructions(dockerfile), changed) == set()
    assert IMPACT.read_by_run(IMPACT.instructions(f"{dockerfile}\n{line}\n"), changed) == {"api/main.py"}


def test_a_change_of_the_check_itself_builds_every_image(repo):
    called = re.findall(r"(?:\.github/workflows|ci/gha)/[\w.-]+", "\n".join(IMPACT.buildcheck_lines(WORKFLOW)))
    assert "ci/gha/buildcheck-impact.sh" in called
    used = {"ci/gha/buildcheck_matrix.py", "ci/gha/lib.sh", IMPACT.THIS_FILE}
    files = sorted({".gitattributes", "site/.gitattributes", "tests/test_image_imports.py", *used, *called})
    assert repo.builds(dict.fromkeys(files, "changed\n")) == dict.fromkeys(IMPACT.PROFILES, files)


def edited(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


def test_only_its_own_part_of_the_workflow_belongs_to_the_check(repo):
    own = edited(WORKFLOW, "run: ci/gha/buildcheck-impact.sh", "run: true")
    other = edited(WORKFLOW, "run: ci/gha/gitleaks.sh", "run: true")
    assert repo.builds({CI: own}) == dict.fromkeys(IMPACT.PROFILES, [CI])
    assert repo.builds({CI: other}) == {}
    lines = IMPACT.buildcheck_lines(WORKFLOW)
    assert IMPACT.buildcheck_lines(edited(WORKFLOW, "      name: buildcheck\n", "      name: builds\n")) != lines
    assert IMPACT.buildcheck_lines(edited(WORKFLOW, "  pull_request:\n", "  pull_request_target:\n")) != lines
    assert IMPACT.buildcheck_lines(edited(WORKFLOW, "  # PR image build-check (#1534):", "  # Image builds:")) == lines


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"api": "api/Dockerfile",', '"api": "mcp/Dockerfile",'),
        # A constant of a constant, and the decorator of a function that a function uses.
        ("IMPORT_LINE = r'", "IMPORT_LINE = r' *"),
        ("@functools.cache\ndef glob_pattern", "def glob_pattern"),
        ("import shlex\n", ""),
        # The whole line, so that a helper around the call fails here: its later changes would not count.
        ('receipt["buildcheck"] = buildcheck(args.root, args.base, args.head)\n', 'receipt["buildcheck"] = {}\n'),
        ("def buildcheck(root, base, head):", "PROFILES = {}\n\n\ndef buildcheck(root, base, head):"),
        # Neither a function nor a constant, but it changes one.
        ("def buildcheck(root, base, head):", 'PROFILES["api"] = ""\n\n\ndef buildcheck(root, base, head):'),
    ],
)
def test_a_change_of_the_code_that_selects_builds_every_image(repo, old, new):
    changed = edited(SELECTION, old, new)
    assert repo.builds({IMPACT.THIS_FILE: changed}) == dict.fromkeys(IMPACT.PROFILES, [IMPACT.THIS_FILE])


def test_the_other_tables_beside_the_code_that_selects_build_nothing(repo, tmp_path):
    changed = edited(SELECTION, '    "climate-law-year": ("**",),\n', "")
    changed = edited(changed, "def checks_for(paths):", "def checks_for(paths, more=()):")
    changed = edited(changed, "# A change of the build check itself,", "# An edit of the build check itself,")
    assert repo.builds({IMPACT.THIS_FILE: changed}) == {}
    lib = "ci/gha/lib.sh"
    assert repo.builds({IMPACT.THIS_FILE: changed, lib: "changed\n"}) == dict.fromkeys(IMPACT.PROFILES, [lib])
    # A table counts when a statement outside the functions uses it.
    assert "MORE = {}" in IMPACT.buildcheck_code(SELECTION + "MORE = {}\nPROFILES.update(MORE)\n")
    # The code that counts is complete: it selects the same images without the rest of the file.
    (tmp_path / "selection.py").write_text(IMPACT.buildcheck_code(SELECTION))
    alone = runpy.run_path(str(tmp_path / "selection.py"))
    other_job = edited(WORKFLOW, "run: ci/gha/gitleaks.sh", "run: true")
    edits = {IMPACT.THIS_FILE: changed, CI: other_job, "dashboard/package.json": "{}\n", "api/product_metrics.py": None}
    builds = repo.builds(edits)
    assert builds == {"api": ["api/product_metrics.py"], "dashboard-web": ["dashboard/package.json"]}
    assert alone["buildcheck"](repo.root, repo.base, git(repo.root, "rev-parse", "HEAD")) == builds


def test_an_unknown_change_builds_every_image(repo):
    everything = dict.fromkeys(IMPACT.PROFILES, ["unknown change"])
    head = repo.commit({"api/main.py": "x = 2\n"})
    for base in ("", "0" * 40, "f" * 40, "origin/main"):
        assert IMPACT.buildcheck(repo.root, base, head) == everything
    # The repair of a classifier that does not parse.
    assert IMPACT.buildcheck(repo.root, repo.commit({IMPACT.THIS_FILE: "(\n"}), repo.base) == everything
    # A COPY that the classifier cannot read.
    assert repo.builds({API: (ROOT / API).read_text() + "COPY --chown=1:1 api/main.py ./main.py\n"}) == everything


def test_the_receipt_of_a_pull_request_leads_to_the_matrix(repo, tmp_path, monkeypatch):
    head = repo.commit({"site/package-lock.json": "{}\n", "api/main.py": "x = 2\n"})
    command = f"impact --root {repo.root} --base {repo.base} --head {head} --output {tmp_path}/out"
    monkeypatch.setattr(sys, "argv", command.split())
    IMPACT.main()
    receipt = json.loads((tmp_path / "out/receipt.json").read_text())
    assert receipt["profiles"] == ["api", "lab-publisher"]  # what a push to main would build
    assert [entry["profile"] for entry in MATRIX.matrix(receipt, head)] == ["lab-publisher"]
