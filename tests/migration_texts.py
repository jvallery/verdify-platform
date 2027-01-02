"""The two applied migrations that only the migrate image has (``image_only`` in db/ledger/baseline-manifest.json).

Their SHA-256 here is the one of the applied file. Their text is NOT the applied file: it is the same SQL with an
invented meter name and without its comments, so that the tests can run and read it. It never has that SHA-256. The
exact bytes are checked where they are, in the build of the image (db/Dockerfile.migrate).
"""

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "db/migrations"
MANIFEST = json.loads((ROOT / "db/ledger/baseline-manifest.json").read_text())
IMAGE_ONLY = {item["file"]: item["sha256"] for item in MANIFEST["files"] if item["file"] in MANIFEST["image_only"]}


def public_text(number: int) -> Path:
    return ROOT / f"tests/fixtures/migration-{number}-public-text.sql"


def text(name: str) -> str:
    """The SQL of a migration; of one that only the image has, its public text."""
    return (public_text(int(name[:3])) if name in IMAGE_ONLY else MIGRATIONS / name).read_text()


def image_tree(root: Path, *names: str) -> Path:
    """A copy of what the delivery runs from, with the public text of each of ``names`` in the place of the applied file.

    The delivery takes a file only when its own tree has the same one, and a checkout lacks these. Returns the runner.
    """
    shutil.copytree(ROOT / "db/ledger", root / "db/ledger")
    shutil.copytree(MIGRATIONS, root / "db/migrations")
    shutil.copy(ROOT / "db/apply-migrations.sh", root / "db/apply-migrations.sh")  # with its execute bit
    (root / "scripts").mkdir()
    for path in (*(ROOT / "scripts").glob("*.py"), ROOT / "scripts/migration-register.json"):
        shutil.copyfile(path, root / "scripts" / path.name)
    for name in names:
        shutil.copyfile(public_text(int(name[:3])), root / "db/migrations" / name)
    return root / "db/apply-migrations.sh"
