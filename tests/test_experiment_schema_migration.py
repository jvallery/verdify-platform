"""The migration ledger, its audited baseline and what the migrate image holds."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from migration_texts import IMAGE_ONLY, text

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO_ROOT / "db" / "migrations"
LEDGER_SQL = REPO_ROOT / "db" / "ledger" / "schema_migrations.sql"
BACKFILL_SQL = REPO_ROOT / "db" / "ledger" / "backfill_ledger.sql"
DOCKERFILE = REPO_ROOT / "db" / "Dockerfile.migrate"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
MIGRATE_SH = REPO_ROOT / "db" / "migrate.sh"


def test_ledger_ddl_has_runner_audit_columns_and_seven_arg_stamp():
    sql = LEDGER_SQL.read_text()
    assert "duration_ms" in sql
    assert "applied_by" in sql
    assert "DROP FUNCTION IF EXISTS stamp_migration(TEXT, TEXT, INTEGER, TEXT, TEXT);" in sql
    assert "p_duration_ms INTEGER DEFAULT NULL" in sql


def test_the_baseline_stamps_each_file_up_to_206_and_no_later_one():
    """A stamped file is one that the runner skips. So a later migration in the baseline would never run."""
    stamps = re.findall(
        r"stamp_migration\('db/migrations/([^']+)', 'db/migrations', \d+, '([0-9a-f]{64})'", BACKFILL_SQL.read_text()
    )
    assert sorted(stamps) == [(name, sha) for name, seq, sha in true_rows() if int(seq) <= 206]


def test_the_baseline_file_is_what_its_generator_writes():
    made = subprocess.run(
        ["bash", REPO_ROOT / "scripts/gen-ledger-backfill.sh", "--stdout"], capture_output=True, text=True, check=True
    )
    assert made.stdout == BACKFILL_SQL.read_text()


def test_migrate_image_carries_migrations_and_runner():
    docker = DOCKERFILE.read_text()
    assert "COPY db/migrations/ /db/migrations/" in docker
    assert "COPY db/ledger/ /db/ledger/" in docker
    assert "COPY db/apply-migrations.sh /usr/local/bin/apply-migrations.sh" in docker
    assert "check_migration_rollback_safety.py" in docker

    ignore_lines = DOCKERIGNORE.read_text().splitlines()
    ordered_reincludes = [
        "!db",
        "db/*",
        "!db/schema.sql",
        "!db/migrate.sh",
        "!db/apply-migrations.sh",
        "!db/migrations",
        "db/migrations/*",
        "!db/migrations/*.sql",
        "!db/ledger",
        "db/ledger/*",
        "!db/ledger/*.sql",
        "!db/ledger/baseline-manifest.json",
    ]
    indexes = [ignore_lines.index(line) for line in ordered_reincludes]
    assert indexes == sorted(indexes), "Kaniko re-include rules must stay ordered"
    assert not [line for line in ignore_lines if "migrations/tests" in line]


def test_migrate_sh_ledger_branch_is_opt_in():
    sh = MIGRATE_SH.read_text()
    assert "VERDIFY_MIGRATE_LEDGER:-0" in sh, "ledger branch must default OFF"
    assert "apply-migrations.sh" in sh


# ── The complete inventory behind both ledgers (scripts/migration-baseline.py) ──────────────────────────────────────

SPEC = importlib.util.spec_from_file_location("migration_baseline", REPO_ROOT / "scripts/migration-baseline.py")
baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(baseline)
MANIFEST = "db/ledger/baseline-manifest.json"
REGISTER = "scripts/migration-register.json"
BASELINE = json.loads((REPO_ROOT / MANIFEST).read_text())
OMITTED = {item["file"]: item["sha256"] for item in BASELINE["files"] if item["file"] in BASELINE["not_carried"]}
ALL = sorted(path.name for path in MIGRATIONS.glob("*.sql"))
FIRST_SUCCESSOR = next(n for n in ALL if n.startswith("254-"))
AUDITED = [name for name in ALL if int(name[:3]) <= 206]
SAMPLE = AUDITED[20::35]  # files of the baseline, from all over it


@pytest.fixture
def checkout(tmp_path):
    """What the two programs read, as in a checkout, and a psql that says the database is empty and keeps its input."""
    root = tmp_path / "root"
    shutil.copytree(MIGRATIONS, root / "db/migrations")
    shutil.copytree(REPO_ROOT / "db/ledger", root / "db/ledger")
    (root / "scripts").mkdir()
    for name in ("db/schema.sql", "db/migrate.sh", "scripts/gen-ledger-backfill.sh", REGISTER):
        shutil.copyfile(REPO_ROOT / name, root / name)
    shutil.copyfile(REPO_ROOT / "scripts/migration-baseline.py", root / "scripts/migration-baseline.py")
    (tmp_path / "bin").mkdir()
    psql = tmp_path / "bin/psql"
    psql.write_text(f"""#!/bin/sh
case "$*" in
  *"select to_regclass('public.climate') is not null"*) echo f ;;
  *"--single-transaction -f -"*) cat > '{tmp_path}/built.sql' ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
""")
    psql.chmod(0o755)
    return root


def build(root, script="db/migrate.sh"):
    """Run the snapshot build: its result and the SQL it sent, or None."""
    sent = root.parent / "built.sql"
    sent.unlink(missing_ok=True)
    env = {"PATH": f"{root.parent}/bin:{os.environ['PATH']}", "DB_HOST": "none.invalid", "DB_NAME": "x"}
    env |= {"DB_USER": "x", "DB_PASS": "synthetic"}
    result = subprocess.run(["sh", root / script], env=env, text=True, capture_output=True)
    return result, sent.read_text() if sent.exists() else None


def generate(root):
    return subprocess.run(["bash", root / "scripts/gen-ledger-backfill.sh"], text=True, capture_output=True)


def snapshot_rows(sql):
    return re.findall(r"\('db/migrations/([^']+)', (\d+), '([0-9a-f]{64})', 'snapshot', current_user\)", sql)


def true_rows():
    hashes = {name: hashlib.sha256((MIGRATIONS / name).read_bytes()).hexdigest() for name in ALL}
    return [(name, str(int(name[:3])), sha) for name, sha in sorted((hashes | OMITTED | IMAGE_ONLY).items())]


def change_json(root, name, change):
    data = json.loads((root / name).read_text())
    change(data)
    (root / name).write_text(json.dumps(data))


def assert_both_give_the_full_ledger(root):
    result, sql = build(root)
    assert result.returncode == 0, result.stderr
    assert snapshot_rows(sql) == true_rows()
    (root / "db/ledger/backfill_ledger.sql").unlink()
    assert generate(root).returncode == 0
    assert (root / "db/ledger/backfill_ledger.sql").read_bytes() == BACKFILL_SQL.read_bytes()


def assert_both_refuse(root, reason):
    before = (root / "db/ledger/backfill_ledger.sql").read_bytes()
    result, sql = build(root)
    assert result.returncode != 0 and sql is None, "the build sent SQL"
    assert f"migration inventory refused: {reason}" in result.stderr
    result = generate(root)
    assert result.returncode != 0 and f"migration inventory refused: {reason}" in result.stderr
    assert (root / "db/ledger/backfill_ledger.sql").read_bytes() == before


def test_the_manifest_has_the_ledger_that_the_release_contract_pins():
    """Independent of the manifest's own pin: production's ledger before 240, as the reviewed C0 contract has it."""
    manifest = json.loads((REPO_ROOT / MANIFEST).read_text())
    assert [name[:3] for name in manifest["not_carried"]] == ["075", "159", "160", "164", "165", "186"]
    assert [name[:3] for name in manifest["image_only"]] == ["248", "291"]
    assert not (OMITTED | IMAGE_ONLY).keys() & set(ALL)
    hashes = {item["file"]: item["sha256"] for item in manifest["files"]}
    assert list(hashes) == sorted([name for name in ALL if int(name[:3]) <= 361] + [*OMITTED, *IMAGE_ONLY])
    stamps = re.findall(r"stamp_migration\('([^']+)', '([^']+)', (\d+), '(\w+)', '(\w+)'\)", BACKFILL_SQL.read_text())
    planner = [
        [source, name, int(seq), sha, how] for name, source, seq, sha, how in stamps if source != "db/migrations"
    ]
    rows = [
        ["db/migrations", f"db/migrations/{name}", int(name[:3]), sha, "baseline" if int(name[:3]) <= 206 else "runner"]
        for name, sha in hashes.items()
        if int(name[:3]) < 240
    ]
    contract = json.loads((REPO_ROOT / "deploy/k8s/overlays/prod/c0-boundary-contract-240-248.json").read_text())
    digest = hashlib.sha256(json.dumps(sorted(rows + planner)).encode()).hexdigest()
    assert digest == contract["predecessor_ledger_sha256"]


def test_a_checkout_gives_the_full_ledger(checkout):
    assert_both_give_the_full_ledger(checkout)


@pytest.mark.parametrize(
    ("field", "name"), [(field, name) for field in ("not_carried", "image_only") for name in BASELINE[field]]
)
def test_each_omission_requires_an_explicit_entry(checkout, field, name):
    change_json(checkout, MANIFEST, lambda data: data[field].remove(name))
    assert_both_refuse(checkout, f"{name} is missing")


@pytest.mark.parametrize("name", IMAGE_ONLY)
def test_an_image_only_file_that_is_in_the_checkout_is_checked(checkout, name):
    (checkout / "db/migrations" / name).write_text(text(name))
    assert_both_refuse(checkout, f"{name} differs from its hash")


def check(root, *options):
    return subprocess.run(
        [sys.executable, root / "scripts/migration-baseline.py", *options], text=True, capture_output=True
    )


def test_only_a_checkout_that_says_so_may_lack_the_image_only_files(checkout):
    assert check(checkout, "--checkout").stdout.count("\n") == len(true_rows())
    for options in ((), ("--audited",)):
        result = check(checkout, *options)
        assert result.returncode == 1 and not result.stdout
        assert f"migration inventory refused: {next(iter(IMAGE_ONLY))} is missing" in result.stderr
    assert check(checkout, "--checkout", "--checkout").returncode and check(checkout, "--image").returncode


def test_the_image_build_takes_the_image_only_files_by_digest_and_checks_them():
    lines = [line for line in DOCKERFILE.read_text().splitlines() if line and not line.startswith("#")]
    taken = [line for line in lines if line.startswith("COPY --from=")]
    sources = {line.split()[1] for line in taken}
    assert len(sources) == 1 and re.fullmatch(
        r"--from=registry\.vallery\.net/verdifyconsultancy/verdify-migrate@sha256:[0-9a-f]{64}", sources.pop()
    )
    assert [line.split()[2:] for line in taken] == [[f"/db/migrations/{name}"] * 2 for name in IMAGE_ONLY]
    checked = lines.index("RUN python3 /scripts/migration-baseline.py > /dev/null")
    assert checked > max(number for number, line in enumerate(lines) if line.startswith("COPY "))


def with_public_texts(image):
    """The image with the public text of the two files, and lists and a pin that have the hashes of those texts.

    The checkout cannot have the applied bytes. This runs the same checks on the same files; the build runs them on the
    applied bytes with the lists as they are. Returns the hashes of the texts.
    """
    hashes = {}
    for name in IMAGE_ONLY:
        (image / "db/migrations" / name).write_text(text(name))
        hashes[name] = hashlib.sha256(text(name).encode()).hexdigest()

    def use_them(items):
        for item in items:
            item["sha256"] = hashes.get(item["file"], item["sha256"])

    change_json(image, MANIFEST, lambda data: use_them(data["files"]))
    change_json(image, REGISTER, use_them)
    files = json.loads((image / MANIFEST).read_text())["files"]
    pin = hashlib.sha256("".join(f"{item['sha256']}  {item['file']}\n" for item in files).encode()).hexdigest()
    checker = image / "scripts/migration-baseline.py"
    source = checker.read_text()
    assert source.count(baseline.MANIFEST_SHA256) == 1
    checker.write_text(source.replace(baseline.MANIFEST_SHA256, pin))
    return hashes


def test_the_image_gives_the_full_ledger(checkout, tmp_path):
    """The files where db/Dockerfile.migrate puts them. Only the image's absolute /db is changed."""
    image = tmp_path / "image"
    for line in DOCKERFILE.read_text().splitlines():
        if not line.startswith("COPY ") or line.startswith("COPY --from="):
            continue
        *sources, target = line.split()[1:]
        for source in sources:
            place = image / target.lstrip("/")
            if (REPO_ROOT / source).is_dir():
                shutil.copytree(REPO_ROOT / source, place, dirs_exist_ok=True)
                continue
            place = place / Path(source).name if target.endswith("/") else place
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO_ROOT / source, place)
    script = image / "usr/local/bin/migrate.sh"
    source = script.read_text()
    assert source.count("|| { db_dir=/db; ") == 1
    script.write_text(source.replace("|| { db_dir=/db; ", f"|| {{ db_dir={image}/db; "))
    # Unlike a checkout, the image may lack nothing.
    result, sql = build(image, "usr/local/bin/migrate.sh")
    assert result.returncode != 0 and sql is None and f"{next(iter(IMAGE_ONLY))} is missing" in result.stderr
    hashes = with_public_texts(image)
    result, sql = build(image, "usr/local/bin/migrate.sh")
    assert result.returncode == 0, result.stderr
    assert snapshot_rows(sql) == [(name, seq, hashes.get(name, sha)) for name, seq, sha in true_rows()]
    for name in (*IMAGE_ONLY, SAMPLE[0]):
        path = image / "db/migrations" / name
        held = path.read_bytes()
        path.write_bytes(held + b"\n")
        result, sql = build(image, "usr/local/bin/migrate.sh")
        assert result.returncode != 0 and sql is None and f"{name} differs from its hash" in result.stderr
        path.unlink()
        result, sql = build(image, "usr/local/bin/migrate.sh")
        assert result.returncode != 0 and sql is None and f"{name} is missing" in result.stderr
        path.write_bytes(held)


def test_named_baseline_files_may_be_absent_and_keep_their_rows(checkout):
    change_json(checkout, MANIFEST, lambda data: data["not_carried"].extend(SAMPLE))
    for name in SAMPLE:
        (checkout / "db/migrations" / name).unlink()
    assert_both_give_the_full_ledger(checkout)
    # A file that is there is checked, also when it may be absent.
    (checkout / "db/migrations" / SAMPLE[0]).write_text("SELECT 1;\n")
    assert_both_refuse(checkout, f"{SAMPLE[0]} differs from its hash")


@pytest.mark.parametrize(
    "name", [AUDITED[0], *SAMPLE, *(n for n in ALL if n[:3] in ("207", "240", "253", "254", "310")), ALL[-1]]
)
def test_a_missing_file_is_refused(checkout, name):
    (checkout / "db/migrations" / name).unlink()
    assert_both_refuse(checkout, f"{name} is missing")


def change_entry(index, **values):
    return lambda data: data["files"][index].update(values)


def swap_hashes(data):
    a, b = data["files"][20], data["files"][55]
    a["sha256"], b["sha256"] = b["sha256"], a["sha256"]


@pytest.mark.parametrize(
    ("file", "change", "reason"),
    [
        (MANIFEST, change_entry(20, sha256="0" * 64), "the manifest differs from its pin"),
        (MANIFEST, change_entry(20, sha256="0"), "the manifest has an invalid entry"),
        (MANIFEST, change_entry(20, file="../x.sql"), "the manifest has an invalid entry"),
        (MANIFEST, swap_hashes, "the manifest differs from its pin"),
        (MANIFEST, lambda data: data["files"].pop(20), "the manifest differs from its pin"),
        (MANIFEST, lambda data: data["files"].insert(20, data["files"][20]), "the manifest is out of order or repeats"),
        (MANIFEST, lambda data: data["files"].reverse(), "the manifest is out of order or repeats"),
        (MANIFEST, lambda data: data["files"].clear(), "the manifest has no list of files"),
        (MANIFEST, lambda data: data.update(note=""), "the manifest has unexpected fields"),
        (MANIFEST, lambda data: data.pop("not_carried"), "the manifest has unexpected fields"),
        (MANIFEST, lambda data: data.pop("image_only"), "the manifest has unexpected fields"),
        (MANIFEST, lambda data: data.update(image_only=ALL[-1]), "image_only is not a list"),
        (MANIFEST, lambda data: data["image_only"].extend(ALL[-1:] * 2), "image_only repeats a file"),
        (MANIFEST, lambda data: data["image_only"].append(SAMPLE[0]), "image_only names no file after"),
        (MANIFEST, lambda data: data["image_only"].append("400-none.sql"), "image_only names no file after"),
        (MANIFEST, lambda data: data.update(not_carried=SAMPLE[0]), "not_carried is not a list"),
        (MANIFEST, lambda data: data["not_carried"].extend(SAMPLE[:1] * 2), "not_carried repeats a file"),
        (MANIFEST, lambda data: data["not_carried"].append("001-none.sql"), "not_carried names a file outside"),
        *(
            (MANIFEST, lambda data, n=n: data["not_carried"].append(n), "not_carried names a file outside")
            for n in ALL
            if n[:3] in ("207", "253", "310")
        ),
        (REGISTER, lambda data: data.pop(0), "249-observed-minute-runtime-write-grant.sql is not registered"),
        (REGISTER, lambda data: data.pop(1), f"{FIRST_SUCCESSOR} is not registered"),
        (REGISTER, lambda data: data[1].update(sha256="0" * 64), f"{FIRST_SUCCESSOR} has two"),
        (
            REGISTER,
            lambda data: data.insert(1, {"file": "250-extra.sql", "sha256": "0" * 64}),
            "250-extra.sql is outside",
        ),
        (REGISTER, lambda data: data.append(data[-1]), "the register is out of order or repeats"),
        (REGISTER, lambda data: data[0].update(sha256="0" * 64), "249-observed-minute-runtime-write-grant.sql has two"),
        (REGISTER, lambda data: data[0].update(file="249-other.sql"), "249-other.sql is registered but not"),
    ],
)
def test_an_inconsistent_list_is_refused(checkout, file, change, reason):
    change_json(checkout, file, change)
    assert_both_refuse(checkout, reason)


def test_a_migration_that_left_both_the_folder_and_the_register_is_refused(checkout):
    name = next(name for name in ALL if name.startswith("310-"))
    (checkout / "db/migrations" / name).unlink()
    change_json(checkout, REGISTER, lambda data: data.remove(next(item for item in data if item["file"] == name)))
    assert_both_refuse(checkout, f"{name} is not registered")


def test_a_gap_after_the_manifest_is_refused_even_if_both_copies_are_missing(checkout):
    later = checkout / f"db/migrations/{int(ALL[-1][:3]) + 2}-later.sql"
    later.write_text("SELECT 1;\n")
    sha = hashlib.sha256(later.read_bytes()).hexdigest()
    change_json(checkout, REGISTER, lambda data: data.append({"file": later.name, "sha256": sha}))
    schema = checkout / "db/schema.sql"
    schema.write_text(f"-- Campaign schema: db/migrations/{later.name} {sha}\n" + schema.read_text())
    assert_both_refuse(checkout, "expected migration")


def test_a_new_migration_needs_only_the_register(checkout):
    new = checkout / f"db/migrations/{int(ALL[-1][:3]) + 1}-new.sql"
    new.write_text("SELECT 1;\n")
    assert_both_refuse(checkout, f"{new.name} is in no list")
    sha = hashlib.sha256(new.read_bytes()).hexdigest()
    change_json(checkout, REGISTER, lambda data: data.append({"file": new.name, "sha256": sha}))
    assert_both_refuse(checkout, "renew the campaign schema")
    schema = checkout / "db/schema.sql"
    schema.write_text(f"-- Campaign schema: db/migrations/{new.name} {sha}\n" + schema.read_text())
    result, sql = build(checkout)
    assert result.returncode == 0 and snapshot_rows(sql) == [*true_rows(), (new.name, new.name[:3], sha)]
    assert generate(checkout).returncode == 0
    assert (checkout / "db/ledger/backfill_ledger.sql").read_bytes() == BACKFILL_SQL.read_bytes()
    new.write_text("SELECT 2;\n")
    assert_both_refuse(checkout, f"{new.name} differs from its hash")
    new.unlink()
    change_json(checkout, REGISTER, lambda data: data.pop())
    assert_both_refuse(checkout, "renew the campaign schema")


@pytest.mark.parametrize("name", [MANIFEST, REGISTER])
@pytest.mark.parametrize("text", [None, "", "{", "[]"])
def test_a_list_that_cannot_be_read_is_refused(checkout, name, text):
    (checkout / name).unlink()
    if text is not None:
        (checkout / name).write_text(text)
    assert_both_refuse(checkout, "")


def test_a_key_that_is_there_twice_is_refused(checkout):
    path = checkout / MANIFEST
    path.write_text(path.read_text().replace("{", '{"not_carried": ["x"], ', 1))
    assert_both_refuse(checkout, "a key is there twice")


def test_other_files_than_the_listed_ones_are_refused(checkout):
    folder = checkout / "db/migrations"
    first, second = (folder / name for name in SAMPLE[:2])
    texts = first.read_bytes(), second.read_bytes()
    second.write_bytes(texts[0])
    first.write_bytes(texts[1])
    assert_both_refuse(checkout, f"{first.name} differs from its hash")
    second.write_bytes(texts[1])
    first.write_bytes(texts[0] + b"\n")
    assert_both_refuse(checkout, f"{first.name} differs from its hash")
    first.unlink()
    first.symlink_to(MIGRATIONS / first.name)
    assert_both_refuse(checkout, f"{first.name} is not a regular file")
    first.unlink()
    first.write_bytes(texts[0])
    for extra in ("050-extra.sql", "999-extra.sql", "extra.sql"):
        (folder / extra).write_text("SELECT 1;\n")
        assert_both_refuse(checkout, f"{extra} is in no list")
        (folder / extra).unlink()
    assert_both_give_the_full_ledger(checkout)
