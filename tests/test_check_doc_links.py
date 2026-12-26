"""scripts/check-doc-links.py: the tree has no dead link, and each kind of dead link or path is found."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check-doc-links.py"
spec = importlib.util.spec_from_file_location("check_doc_links", SCRIPT)
links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(links)


def problems(tmp_path, page, name="docs/runbooks/page.md"):
    files = {
        name: page,
        "docs/other.md": "# Other page\n\n## The `way` back: 2\n\n## Twice\n\n## Twice\n",
        f"{links.LAB_PAGES}water.md": "# Water\n",
        f"{links.LAB_PAGES}start__contact.md": "# Contact\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    return links.check(tmp_path, list(files))


def test_the_tree_has_no_dead_link(capsys):
    assert links.main() == 0, capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        "[a](../gone.md)",
        "[a](../other.md#no-such-heading)",
        "[a](#not-here)",
        "[a][x]\n\n[x]: ../gone.md",
        "[a](/water)",
        "see `docs/gone.md`",
    ],
)
def test_a_dead_link_or_path_is_found(tmp_path, text):
    assert len(problems(tmp_path, text)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "# Here\n[a](../other.md#the-way-back-2) [b](../other.md#twice-1) [c](#here) [d](https://example.com/x) [e](..)",
        "```\n[a](../gone.md)\n```\nand `[a](../gone.md)`",
        "see `docs/other.md:3`, `docs/<name>.md` and `firmware/artifacts/last-good.version`",
    ],
)
def test_a_good_link_passes(tmp_path, text):
    assert problems(tmp_path, text) == []


def test_a_lab_page_links_by_site_path(tmp_path):
    name = f"{links.LAB_PAGES}index.md"
    assert problems(tmp_path, "[a](/water) [b](/start/contact) [c](/)", name) == []
    assert len(problems(tmp_path, "[a](/wine)", name)) == 1


def test_history_keeps_the_paths_of_its_day(tmp_path):
    assert problems(tmp_path, "see `docs/gone.md`", "docs/research/old.md") == []


def test_the_required_secret_scan_runs_it():
    assert "python3 scripts/check-doc-links.py || failed=1" in (ROOT / "ci/gha/gitleaks.sh").read_text()
