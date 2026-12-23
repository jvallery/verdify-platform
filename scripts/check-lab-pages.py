#!/usr/bin/env python3
"""The page texts of lab.verdify.ai are sound.

A merge publishes deploy/k8s/lab-content/pages, so a mistake has to stop here. The check refuses:

- a page that kustomization.yaml does not list;
- anything else that kustomization.yaml would render;
- a missing title or description, or a description of 160 characters or more;
- a comment that is not `<!-- block: NAME -->` on its own line, with a name that scripts/lab-numbers.py knows;
- an inner link to a page, a heading or a file that does not exist;
- a photo that photos.yaml does not list for this page, or that has other words than listed there;
- a chart that is not shared with the public, or that is in NOT_EMBEDDED;
- an address of the old site (old-addresses.txt) that no page takes over in its `aliases`, or that two pages do;
- a number in the rule table of /climate that differs from verdify_schemas/climate_law.yaml;
- a spelling of REFUSED;
- a text that the output guard refuses (scripts/check-public-output.py);
- more text than fits into one ConfigMap.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "deploy/k8s/lab-content"
SHARES = ROOT / "site/quartz/plugins/transformers/grafana-public-shares.json"
LAW = ROOT / "verdify_schemas/climate_law.yaml"

SITE = "https://lab.verdify.ai"
PHOTOS = "/static/photos/"
MAX_DESCRIPTION = 159
MAX_BYTES = 900_000

# Shared with the public, but broken, empty, misleading or not for these pages.
NOT_EMBEDDED = {
    "site-climate": {19},
    "site-climate-lighting": {9, 14},
    "site-home": {36, 40, 41},
    "site-irrigation": {8, 9, 11},
}

# Spellings that the site build reads in another way, or that would pass by this check.
REFUSED = {
    "[[": "write a link as [words](/address)",
    "![": "write a photo as <figure>, as climate.md does",
    "<script": "write a component in site/quartz, a script in a page does not run after a click on a link",
}

# What the On and the Off cell of each rule say, by the names in climate_law.yaml.
RULES = {
    1: ("heat1_on_above_low_f", "heat1_off_above_low_f"),
    2: ("heat2_on_above_low_f", "heat2_off_above_low_f"),
    3: ("cool_on_above_high_f", "cool_off_below_high_f"),
    4: ("fan2_on_above_high_f", "fan2_off_above_high_f"),
    5: ("fog_on_above_vpd_high_kpa", "fog_off_below_vpd_high_kpa"),
    6: ("mist_on_above_vpd_high_kpa", "mist_off_above_vpd_high_kpa"),
    7: ("dry_on_above_vpd_low_kpa", "dry_off_above_vpd_low_kpa"),
    8: ("safety_max_f", "safety_max_f"),
    9: ("safety_min_f", "safety_min_f"),
}

MARKDOWN_LINK = re.compile(r"\]\(\s*<?([^\s)>]+)")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)
BLOCK = re.compile(r"<!-- block: (\S+) -->")


def script(name: str):
    """Another script of this folder, as a module."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "scripts"))  # lab-numbers.py imports from there
BLOCKS = script("lab-numbers").BLOCKS


class Page(HTMLParser):
    """One page: its front matter, its text, and the links, headings and HTML tags in it."""

    def __init__(self, file: Path):
        super().__init__()
        self.name = file.name
        self.address = "/" if file.stem == "index" else "/" + file.stem.replace("__", "/")
        self.front, self.body = {}, file.read_text(encoding="utf-8")
        if self.body.startswith("---\n") and "\n---\n" in self.body:
            head, self.body = self.body[4:].split("\n---\n", 1)
            self.front = yaml.safe_load(head) or {}
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.feed(self.body)
        self.close()
        self.links = MARKDOWN_LINK.findall(self.body)
        self.links += [a[key] for tag, a in self.tags if tag != "iframe" for key in ("href", "src") if key in a]
        self.anchors = {a["id"] for _, a in self.tags if "id" in a} | self._heading_ids()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, {key: value or "" for key, value in attrs}))

    def _heading_ids(self) -> set[str]:
        """The ids the site build gives the headings: lower case, no punctuation, - for a space, -1 for a second one."""
        slugs = [re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-") for text in HEADING.findall(self.body)]
        return {f"{slug}-{n}" if (n := slugs[:i].count(slug)) else slug for i, slug in enumerate(slugs)}


def front_matter_errors(page: Page) -> list[str]:
    errors = [f"no {key}" for key in ("title", "description") if not str(page.front.get(key) or "").strip()]
    length = len(str(page.front.get("description") or ""))
    if length > MAX_DESCRIPTION:
        errors.append(f"the description has {length} characters, at most {MAX_DESCRIPTION} are allowed")
    return errors


def block_errors(page: Page) -> list[str]:
    errors = []
    for line in page.body.splitlines():
        block = BLOCK.fullmatch(line)
        if "<!--" in line and not (block and block[1] in BLOCKS):
            errors.append(f"unknown block: {line.strip()}")
    return errors


def link_errors(page: Page, pages: dict[str, Page], photos: dict[str, dict]) -> list[str]:
    errors = []
    for link in page.links:
        url = urlsplit(link.removeprefix(SITE) or "/")
        if url.scheme or url.netloc:
            continue
        if url.path.startswith(PHOTOS):
            photo = photos.get(url.path.removeprefix(PHOTOS), {})
            if page.address not in photo.get("pages", []):
                errors.append(f"photos.yaml does not list this photo for {page.address}: {link}")
            continue
        target = pages.get(url.path) if url.path else page
        if target is None:
            errors.append(f"dead link, no such page: {link}")
        elif url.fragment and url.fragment not in target.anchors:
            errors.append(f"dead link, no such heading on {target.address}: {link}")
    return errors


def photo_text_errors(page: Page, photos: dict[str, dict]) -> list[str]:
    errors = []
    for tag, attrs in page.tags:
        name = attrs.get("src", "").removeprefix(SITE).removeprefix(PHOTOS)
        if tag == "img" and name in photos and attrs.get("alt") != photos[name]["alt"]:
            errors.append(f"the alt text of {name} differs from photos.yaml")
    return errors


def chart_errors(page: Page, shares: dict[str, dict]) -> list[str]:
    errors = []
    for src in [attrs.get("src", "") for tag, attrs in page.tags if tag == "iframe"]:
        url = urlsplit(src)
        board = url.path.removeprefix("/d-solo/").split("/")[0]
        panel = parse_qs(url.query).get("panelId", [""])[0]
        shared = url.netloc == "graphs.verdify.ai" and panel in map(str, shares.get(board, {}).get("panels", []))
        if not shared:
            errors.append(f"not a chart that is shared with the public: {src}")
        elif int(panel) in NOT_EMBEDDED.get(board, ()):
            errors.append(f"chart {board} {panel} is on the list of charts that are not embedded")
    return errors


def old_address_errors(pages: dict[str, Page], old: list[str]) -> list[str]:
    taken = Counter(alias for page in pages.values() for alias in page.front.get("aliases") or [])
    taken.update(address.removeprefix("/") for address in pages)
    errors = [
        f"no page takes over the old address {address}: add it to its aliases" for address in old if not taken[address]
    ]
    return errors + [f"the address {address} is taken more than once" for address, n in taken.items() if n > 1]


def rule_errors(page: Page, law: dict[str, dict]) -> list[str]:
    rows = {int(m[1]): line.split("|") for line in page.body.splitlines() if (m := re.match(r"\|\s*([1-9])\b", line))}
    errors = []
    for rule, names in RULES.items():
        if rule not in rows:
            errors.append(f"the rule table has no row for rule {rule}")
            continue
        for column, cell, name in zip(("On", "Off"), rows[rule][2:4], names, strict=True):
            value = law[name]["value"]
            # An edge without an offset (a constant of 0) is written without a number.
            if [float(n) for n in re.findall(r"\d+(?:\.\d+)?", cell)] != ([value] if value else []):
                errors.append(f"rule {rule}, {column}: the page says '{cell.strip()}', the code has {name} = {value}")
    return errors


def guard_errors(folder: Path) -> list[str]:
    return [
        f"{finding.path}: the output guard refuses this text ({finding.reason})"
        for finding in script("check-public-output").scan_root(folder)
    ]


def folder_errors(kustomization: dict) -> list[str]:
    """A merge puts this folder live at once, so it renders one ConfigMap and nothing else."""
    allowed = {"apiVersion", "kind", "namespace", "configMapGenerator", "generatorOptions"}
    names = [generator["name"] for generator in kustomization["configMapGenerator"]]
    if set(kustomization) <= allowed and names == ["verdify-lab-pages"]:
        return []
    return ["kustomization.yaml: this folder renders the ConfigMap verdify-lab-pages and nothing else"]


def check(content: Path = CONTENT) -> list[str]:
    files = sorted((content / "pages").glob("*.md"))
    kustomization = yaml.safe_load((content / "kustomization.yaml").read_text())
    listed = kustomization["configMapGenerator"][0]["files"]
    photos = yaml.safe_load((content / "photos.yaml").read_text())
    old = (content / "old-addresses.txt").read_text().split()
    shares = json.loads(SHARES.read_text())
    law = yaml.safe_load(LAW.read_text())["constants"]

    errors = folder_errors(kustomization) + [
        f"{name}: in the folder or in kustomization.yaml, but not in both"
        for name in sorted({f"pages/{file.name}" for file in files} ^ set(listed))
    ]
    pages: dict[str, Page] = {}
    for file in files:
        try:
            page = Page(file)
        except yaml.YAMLError as error:
            errors.append(
                f"{file.name}: the front matter is not valid YAML, a text with a colon needs quotes ({error})"
            )
            continue
        pages[page.address] = page
    for page in pages.values():
        found = front_matter_errors(page) + block_errors(page) + link_errors(page, pages, photos)
        found += photo_text_errors(page, photos) + chart_errors(page, shares)
        found += [reason for spelling, reason in REFUSED.items() if spelling in page.body]
        if page.address == "/climate":
            found += rule_errors(page, law)
        errors += [f"{page.name}: {text}" for text in found]
    errors += old_address_errors(pages, old) + guard_errors(content / "pages")
    size = sum(len(file.name) + file.stat().st_size for file in files)
    if size > MAX_BYTES:
        errors.append(f"the pages have {size:,} bytes, one ConfigMap takes {MAX_BYTES:,}")
    return errors


def main() -> int:
    errors = check()
    for error in errors:
        print(f"FAIL: {error}", file=sys.stderr)
    if not errors:
        print("lab pages: every page is sound")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
