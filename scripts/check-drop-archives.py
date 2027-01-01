#!/usr/bin/env python3
"""A drop migration needs its archive record (#1700).

A dropped table comes back only from the archive written before the drop, so a migration under db/migrations/
that drops a table, view, materialized view, function or role fails this check unless
docs/runbooks/drop-archives.md has a row for its number with the SHA-256 of the archive's MANIFEST.sha256, and the
Objects column of that number's rows names every object it drops (each in backticks).
The archive itself is written by scripts/archive-drop-group.sh (the procedure is in the record).

What counts as a drop:

- ``DROP TABLE``, ``DROP VIEW``, ``DROP MATERIALIZED VIEW``, ``DROP FUNCTION`` and ``DROP ROLE`` anywhere in the
  file outside comments, including inside dollar-quoted bodies and string literals (316 runs its drops from
  ``$ddl$`` blocks).
- ``DROP SCHEMA ... CASCADE`` needs the schema listed. Without CASCADE it drops only an empty schema.
- ``DELETE FROM`` and ``drop_chunks()`` need the table listed, because its rows are gone. A DELETE in the body of a
  function that the file creates counts only when the file also calls that function, directly or through other
  functions that it creates.
- TRUNCATE needs each table listed, and ALTER TABLE ... DROP COLUMN needs each column listed as ``table.column``.
- Not an object the same file created before dropping it (a scratch object).
- Not a view, materialized view or function the same file creates again: its definition is in Git and it holds
  no data. A table the file drops and creates again does count: its rows are gone.

Migrations numbered below FIRST_CHECKED predate the rule; 316, the one archived drop among them, has its row.
Stdlib only; it reads files and never touches a database.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "db" / "migrations"
RECORD = ROOT / "docs" / "runbooks" / "drop-archives.md"
# The first migration number after the rule landed; every later migration is checked.
FIRST_CHECKED = 323
# The sealed 345 and 346 predate column checks. Their records do not cover every removed column.
FIRST_COLUMN_CHECKED = 347
# 340 took two empty harvest rows out before deleted rows were checked, and has no archive.
FIRST_ROWS_CHECKED = 341

NAME = r'"?[A-Za-z_][\w$]*"?(?:\s*\.\s*"?[A-Za-z_][\w$]*"?)?'
DROP = re.compile(
    r"\bDROP\s+(?P<kind>TABLE|VIEW|MATERIALIZED\s+VIEW|FUNCTION|ROLE)\b(?:\s+IF\s+EXISTS\b)?\s*"
    r"(?P<names>.*?)(?=;|\$[A-Za-z_]*\$|'|\bCASCADE\b|\bRESTRICT\b|\Z)",
    re.IGNORECASE | re.DOTALL,
)
ALTER_TABLE = re.compile(
    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?({NAME})\s*\*?\s*([^;]*)",
    re.IGNORECASE,
)
DROP_COLUMN = re.compile(
    r'\bDROP\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?("?[A-Za-z_][\w$]*"?)',
    re.IGNORECASE,
)
TRUNCATE = re.compile(r"\bTRUNCATE(?!\s+(?:ON\b|TO\b|FROM\b))\s+(?:TABLE\s+)?", re.IGNORECASE)
TRUNCATE_TARGET = re.compile(rf"\s*(?:ONLY\s+)?({NAME})\s*\*?\s*(,?)", re.IGNORECASE)
DROP_SCHEMA = re.compile(
    r"\bDROP\s+SCHEMA\s+(?:IF\s+EXISTS\s+)?(?P<names>[^;$']*?)\s*\bCASCADE\b", re.IGNORECASE | re.DOTALL
)
# Without a plain name (built by format() or ||) it counts as <unnamed>. A dollar tag may follow the name directly.
PLAIN = r'"?[A-Za-z_]\w*"?(?:\s*\.\s*"?[A-Za-z_]\w*"?)?'
DELETE_FROM = re.compile(rf"\bDELETE\s+FROM\b(?:\s+(?:ONLY\s+)?({PLAIN}))?", re.IGNORECASE)
# The table is the first argument, or the one named relation; in a string literal the quotes are doubled.
DROP_CHUNKS = re.compile(rf"\bdrop_chunks\s*\(\s*(?:relation\s*(?:=>|:=)\s*)?(?:'+({NAME})'+)?", re.IGNORECASE)
FUNCTION_BODY = re.compile(
    rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\s+(?P<name>{NAME})[^;$]*?\bAS\s+(?P<tag>\$(?:[A-Za-z_]\w*)?\$)(?P<body>.*?)(?P=tag)",
    re.IGNORECASE | re.DOTALL,
)
# Any name before a parenthesis, so `n := f()` and `SELECT 1, f()` count. A quote before it makes it a name in a
# string literal, as in 'public.f(date)'::regprocedure.
CALL = re.compile(rf"""(?<![\w$.'"])({NAME})\s*\(""", re.IGNORECASE)
# These name a function with its arguments and do not call it.
FUNCTION_DDL = re.compile(
    r"\b(?:(?:GRANT|REVOKE|ALTER|DROP|COMMENT\s+ON)\b[^;']*?|EXECUTE\s+)\b(?:FUNCTION|PROCEDURE)\b[^;']*", re.IGNORECASE
)
CREATES = (
    (
        "table",
        re.compile(
            rf"\bCREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?TABLE\s+(?!IF\s+NOT\s+EXISTS\s+)({NAME})",
            re.IGNORECASE,
        ),
    ),
    (
        "view",
        re.compile(
            rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:TEMP|TEMPORARY)\s+)?(?:RECURSIVE\s+)?VIEW\s+({NAME})", re.IGNORECASE
        ),
    ),
    ("view", re.compile(rf"\bCREATE\s+MATERIALIZED\s+VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?({NAME})", re.IGNORECASE)),
    ("function", re.compile(rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+({NAME})\s*\(", re.IGNORECASE)),
    ("role", re.compile(rf"\bCREATE\s+ROLE\s+({NAME})", re.IGNORECASE)),
)
KIND = {"table": "table", "view": "view", "materialized view": "view", "function": "function", "role": "role"}
# Definitions only: created again in the same file, they lose nothing.
REDEFINABLE = {"view", "function"}
ROW = re.compile(r"^\|\s*(\d+)\s*\|.*\b[0-9a-f]{64}\b")
# Object names in a row's Objects column, written as `name` or `schema.name` (argument lists are ignored).
OBJECT_TOKEN = re.compile(r"`([^`]+)`")
NUMBER = re.compile(r"^(\d+)-.*\.sql$")


def strip_comments(sql: str) -> str:
    """Blank out -- and /* */ comments; keep string literals and dollar-quoted bodies as they are."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        two = sql[i : i + 2]
        if two == "--":
            j = sql.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i))
            i = j
        elif two == "/*":
            depth, j = 1, i + 2
            while j < n and depth:
                if sql[j : j + 2] == "/*":
                    depth, j = depth + 1, j + 2
                elif sql[j : j + 2] == "*/":
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            out.append("".join(c if c == "\n" else " " for c in sql[i:j]))
            i = j
        elif sql[i] == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'" and sql[j + 1 : j + 2] == "'":
                    j += 2
                elif sql[j] == "'":
                    j += 1
                    break
                else:
                    j += 1
            out.append(sql[i:j])
            i = j
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)


def split_names(text: str) -> list[str]:
    """Split a DROP name list on the commas outside parentheses."""
    names, depth, current = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            names.append("".join(current))
            current = []
        else:
            current.append(ch)
    names.append("".join(current))
    return [name.strip() for name in names if name.strip()]


def normalize(name: str) -> str:
    """public.fn(int) / "Foo" / public . t -> fn / foo / t"""
    name = re.sub(r"\(.*", "", name, flags=re.DOTALL)
    name = re.sub(r"\s+", "", name).replace('"', "").lower()
    return name.removeprefix("public.")


def reachable_functions(text: str) -> set[str]:
    """The functions created in text that its statements call, directly or through one another."""
    bodies: dict[str, str] = {}
    for match in FUNCTION_BODY.finditer(text):
        name = normalize(match.group("name"))
        bodies[name] = bodies.get(name, "") + "\n" + match.group("body")

    def calls(sql: str) -> set[str]:
        return {normalize(name) for name in CALL.findall(FUNCTION_DDL.sub(" ", sql))} & bodies.keys()

    reached: set[str] = set()
    found = calls(FUNCTION_BODY.sub(" ", text))
    while found:
        reached |= found
        found = set().union(*(calls(bodies[name]) for name in found)) - reached
    return reached


def dropped_objects(sql: str, *, include_data_loss: bool = False) -> list[tuple[str, str]]:
    """The (kind, name) pairs a migration drops for good."""
    text = strip_comments(sql)
    created: dict[tuple[str, str], list[int]] = {}
    for kind, pattern in CREATES:
        for match in pattern.finditer(text):
            created.setdefault((kind, normalize(match.group(1))), []).append(match.start())
    dropped = []
    for match in DROP.finditer(text):
        kind = KIND[re.sub(r"\s+", " ", match.group("kind")).lower()]
        for raw in split_names(match.group("names")) or ["<unnamed>"]:
            key = (kind, normalize(raw))
            positions = created.get(key, [])
            if any(pos < match.start() for pos in positions):
                continue  # a scratch object the same file created
            if kind in REDEFINABLE and positions:
                continue  # redefined in the same file
            dropped.append(key)
    # Schema consumers need only retired objects. Truncation leaves the
    # table in place and a column is not a standalone schema object.
    if not include_data_loss:
        return dropped
    for match in ALTER_TABLE.finditer(text):
        table = normalize(match.group(1))
        if any(pos < match.start() for pos in created.get(("table", table), [])):
            continue
        for action in split_names(match.group(2)):
            if re.match(r"DROP\s+CONSTRAINT\b", action, re.IGNORECASE):
                continue
            if column := DROP_COLUMN.match(action):
                dropped.append(("column", f"{table}.{normalize(column.group(1))}"))
    for match in TRUNCATE.finditer(text):
        start = match.end()
        while target := TRUNCATE_TARGET.match(text, start):
            key = ("table", normalize(target.group(1)))
            if not any(pos < match.start() for pos in created.get(key, [])):
                dropped.append(key)
            if not target.group(2):
                break
            start = target.end()
    for match in DROP_SCHEMA.finditer(text):
        dropped.extend(("schema", normalize(raw)) for raw in split_names(match.group("names")))
    called = reachable_functions(text)
    executed = FUNCTION_BODY.sub(
        lambda match: match.group(0) if normalize(match.group("name")) in called else " " * len(match.group(0)), text
    )
    for pattern in (DELETE_FROM, DROP_CHUNKS):
        for match in pattern.finditer(executed):
            table = normalize(match.group(1) or "<unnamed>")
            if not any(pos < match.start() for pos in created.get(("table", table), [])):
                dropped.append(("rows of", table))
    return dropped


def recorded_rows(record: Path) -> dict[int, set[str]]:
    """Migration number -> the object names its rows list in the Objects column (rows with a manifest digest)."""
    rows: dict[int, set[str]] = {}
    if not record.is_file():
        return rows
    for line in record.read_text().splitlines():
        if not (m := ROW.match(line)):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        objects = cells[1] if len(cells) > 1 else ""
        names = {normalize(token) for token in OBJECT_TOKEN.findall(objects)}
        rows.setdefault(int(m.group(1)), set()).update(names)
    return rows


def recorded_numbers(record: Path) -> set[int]:
    return set(recorded_rows(record))


def check(migrations: Path, record: Path, first: int = FIRST_CHECKED) -> list[str]:
    rows = recorded_rows(record)
    errors = []
    for path in sorted(migrations.glob("*.sql")):
        match = NUMBER.match(path.name)
        if not match or int(match.group(1)) < first:
            continue
        number = int(match.group(1))
        dropped = dropped_objects(path.read_text(), include_data_loss=True)
        if number < FIRST_COLUMN_CHECKED:
            dropped = [key for key in dropped if key[0] != "column"]
        if number < FIRST_ROWS_CHECKED:
            dropped = [key for key in dropped if key[0] != "rows of"]
        if not dropped:
            continue
        if number not in rows:
            objects = ", ".join(f"{kind} {name}" for kind, name in dropped)
            errors.append(
                f"{path.name} drops {objects} but {record.name} has no row for {number} with its MANIFEST.sha256 "
                f"SHA-256: archive the objects with scripts/archive-drop-group.sh first ({record.name})"
            )
            continue
        unlisted = [(kind, name) for kind, name in dropped if name not in rows[number]]
        if unlisted:
            objects = ", ".join(f"{kind} {name}" for kind, name in unlisted)
            errors.append(
                f"{path.name} drops {objects}, which no {record.name} row for {number} names in its Objects column: "
                f"archive them and list each one by name"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--migrations", type=Path, default=MIGRATIONS)
    parser.add_argument("--record", type=Path, default=RECORD)
    parser.add_argument("--first", type=int, default=FIRST_CHECKED)
    args = parser.parse_args(argv)
    errors = check(args.migrations, args.record, args.first)
    for error in errors:
        print(f"FAIL: {error}", file=sys.stderr)
    if not errors:
        print(f"drop archives: every drop migration from {args.first} on has its record row")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
