"""A mistake in a page of lab.verdify.ai fails CI (scripts/check-lab-pages.py)."""

import importlib.util
import re
import shutil
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-lab-pages.py"


def load():
    spec = importlib.util.spec_from_file_location("check_lab_pages", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


clp = load()


def chart(board: str, panel: int) -> str:
    return f'<iframe src="https://graphs.verdify.ai/d-solo/{board}/?orgId=1&panelId={panel}&theme=light"></iframe>'


def photo(name: str, words: str) -> str:
    return f'<img src="/static/photos/{name}" alt="{words}">'


# A mistake is a line added to climate.md, or a pattern that is replaced in it. Each one gives exactly one error.
ADDED = {
    "unknown block": ("<!-- block: weather -->", "unknown block"),
    "block inside a sentence": ("Look: <!-- block: walls -->", "unknown block"),
    "dead link": ("[x](/nowhere)", "no such page"),
    "dead link in HTML": ('<a href="https://lab.verdify.ai/nowhere">x</a>', "no such page"),
    "link to an old address": ("[x](/start/climate)", "no such page"),
    "dead heading": ("[x](/climate#nowhere)", "no such heading"),
    "photo that is not listed": (photo("house.jpg", ""), "photos.yaml does not list"),
    "photo of another page": ("[x](/static/photos/hydro-nft-channels.jpg)", "photos.yaml does not list"),
    "photo with other words": (photo("kincony-relay-closeup.jpg", "A box"), "alt text"),
    "photo in Markdown": ("![A box](/static/photos/kincony-relay-closeup.jpg)", "as <figure>"),
    "chart that is not shared": (chart("site-home", 999), "not a chart that is shared"),
    "frame from elsewhere": ('<iframe src="https://example.com/"></iframe>', "not a chart that is shared"),
    "chart that is not embedded": (chart("site-home", 40), "not embedded"),
    "text the output guard refuses": ("It costs USD None a day.", "output guard"),
    "script in a page": ("<script>start()</script>", "write a component"),
    "too much text": ("word " * 180_000, "one ConfigMap takes"),
}
REPLACED = {
    "no title": (r"(?m)^title: .*\n", "", "no title"),
    "no description": (r"(?m)^description: .*\n", "", "no description"),
    "description too long": (r"(?m)^description: ", "description: " + "word " * 32, "at most 159"),
    "old address without a page": (r"(?m)^  - climate/heating\n", "", "old address climate/heating"),
    "old address with two pages": (r"(?m)^  - climate/heating\n", r"\g<0>  - greenhouse/zones\n", "more than once"),
    "wrong number for On": (r"(?m)^(\| 1\. .*?)3\.5", r"\g<1>3.6", "heat1_on_above_low_f = 3.5"),
    "wrong number for Off": (r"(?m)^(\| 9\. .*? 40 F.*?) 40 F", r"\1 45 F", "safety_min_f = 40.0"),
    "missing rule": (r"(?m)^\| 7\. .*\n", "", "no row for rule 7"),
}


@pytest.fixture
def content(tmp_path):
    return shutil.copytree(clp.CONTENT, tmp_path / "lab-content")


def test_the_pages_are_sound(content):
    assert clp.check(content) == []


def test_links_in_every_allowed_form(content):
    page = content / "pages/climate.md"
    page.write_text(
        page.read_text()
        + "\n## Again\n\n## Again\n\n[a](/) [b](#again-1) [c](/climate#drying-power) [d](https://lab.verdify.ai/water)"
        + ' <a href="https://verdify.ai">e</a>\n'
    )
    assert clp.check(content) == []


def test_the_menu_shows_every_page():
    menu = (clp.ROOT / "site/quartz/components/SiteNav.tsx").read_text(encoding="utf-8")
    pages = [file.stem.replace("__", "/") for file in (clp.CONTENT / "pages").glob("*.md")]
    assert sorted(re.findall(r'^  "([\w/]+)",$', menu, re.MULTILINE)) == sorted(pages)


@pytest.mark.parametrize(("line", "reason"), ADDED.values(), ids=ADDED)
def test_an_added_mistake_is_refused(content, line, reason):
    page = content / "pages/climate.md"
    page.write_text(f"{page.read_text()}\n{line}\n")
    [error] = clp.check(content)
    assert error.startswith("climate.md: ") or line.startswith("word"), error
    assert reason in error


@pytest.mark.parametrize(("pattern", "new", "reason"), REPLACED.values(), ids=REPLACED)
def test_a_replaced_part_is_refused(content, pattern, new, reason):
    page = content / "pages/climate.md"
    text, replaced = re.subn(pattern, new, page.read_text(), count=1)
    assert replaced == 1
    page.write_text(text)
    [error] = clp.check(content)
    assert reason in error


def test_a_page_that_the_kustomization_does_not_list_is_refused(content):
    (content / "pages/new.md").write_text("---\ntitle: New\ndescription: A new page.\n---\n\nText.\n")
    [error] = clp.check(content)
    assert error.startswith("pages/new.md: ")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("\nconfigMapGenerator:", "\nresources: []\nconfigMapGenerator:"),
        ("- name: verdify-lab-pages", "- name: verdify-other"),
    ],
    ids=["another resource", "another name"],
)
def test_the_folder_renders_one_config_map_and_nothing_else(content, old, new):
    kustomization = content / "kustomization.yaml"
    text = kustomization.read_text()
    assert text.count(old) == 1
    kustomization.write_text(text.replace(old, new))
    [error] = clp.check(content)
    assert "renders the ConfigMap verdify-lab-pages and nothing else" in error


def test_a_colon_without_quotes_is_explained(content):
    page = content / "pages/climate.md"
    page.write_text(page.read_text().replace("title: ", "title: Climate: ", 1))
    assert "a text with a colon needs quotes" in clp.check(content)[0]
