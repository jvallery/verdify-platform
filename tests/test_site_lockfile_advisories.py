"""The lab site's lockfile must not resolve the js-yaml and katex versions with known advisories.

Both came back through the site's own limits: an exact override held js-yaml 3.x, and an unused
formula plugin asked for an old katex. A lockfile refresh alone could repair neither.
"""

import json
import re
import unittest
from pathlib import Path

LOCKFILE = Path(__file__).resolve().parents[1] / "site/package-lock.json"

# package: (first affected version, first repaired version)
AFFECTED = {
    "js-yaml": ((3, 0, 0), (3, 15, 3)),
    "katex": ((0, 11, 0), (0, 18, 2)),
}


def affected(packages: dict) -> list[str]:
    found = []
    for path, entry in packages.items():
        name = entry.get("name") or path.rpartition("node_modules/")[2]
        if name in AFFECTED:
            first, repaired = AFFECTED[name]
            version = tuple(int(part) for part in re.match(r"(\d+)\.(\d+)\.(\d+)", entry["version"]).groups())
            if first <= version < repaired:
                found.append(f"{path} {entry['version']}")
    return found


class SiteLockfileAdvisories(unittest.TestCase):
    def test_lockfile_resolves_no_affected_version(self):
        packages = json.loads(LOCKFILE.read_text())["packages"]
        self.assertIn("node_modules/gray-matter", packages)
        self.assertEqual(affected(packages), [])

    def test_ranges_are_read_at_their_edges(self):
        def lock(name, version):
            return {f"node_modules/parent/node_modules/{name}": {"version": version}}

        for name, version in (("js-yaml", "3.15.2"), ("katex", "0.11.0"), ("katex", "0.18.1")):
            self.assertTrue(affected(lock(name, version)), f"{name} {version}")
        for name, version in (("js-yaml", "3.15.3"), ("js-yaml", "4.3.3"), ("katex", "0.18.2")):
            self.assertFalse(affected(lock(name, version)), f"{name} {version}")


if __name__ == "__main__":
    unittest.main()
