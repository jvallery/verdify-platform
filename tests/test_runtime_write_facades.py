"""The API and the ingestor write the big tables only through their facades, and use every facade that exists.

Their logins hold no right to write a hypertable itself, so a direct statement is refused in production.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from campaign_schema import FIXTURE

ROOT = Path(__file__).resolve().parents[1]
FACADES = dict(
    re.findall(
        r"^CREATE VIEW public\.(v_runtime_\w+_write) WITH \(security_barrier='true', security_invoker='false'\) AS\n"
        r"[^;]*?\n   FROM public\.(\w+)[^;]*;",
        FIXTURE.read_text(),
        re.M,
    )
)


def _enabled_runtime_sources() -> dict[Path, str]:
    paths = [ROOT / "api/main.py"]
    paths.extend(sorted((ROOT / "ingestor").rglob("*.py")))
    paths.extend(
        ROOT / "scripts" / name
        for name in (
            "greenhouse-quiet-mode.py",
            "setpoint-server.py",
        )
    )
    return {path: path.read_text() for path in paths}


SQL_METHODS = {
    "execute",
    "executemany",
    "fetch",
    "fetchrow",
    "fetchval",
    "cursor",
    "prepare",
}


def _asyncpg_sql_literals(path: Path, source: str) -> list[str]:
    """Return SQL-looking literal first arguments, excluding prose/docstrings."""

    literals: list[str] = []
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr not in SQL_METHODS
            or not node.args
        ):
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            literals.append(first.value)
        elif isinstance(first, ast.JoinedStr):
            literals.append(ast.get_source_segment(source, first) or ast.unparse(first))
    return literals


def _non_docstring_literals(path: Path, source: str) -> list[str]:
    """Fail closed on assigned/delayed SQL while ignoring actual docstrings."""

    tree = ast.parse(source, filename=str(path))
    docstrings: set[int] = set()
    for owner in ast.walk(tree):
        if not isinstance(owner, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) or not owner.body:
            continue
        first = owner.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            docstrings.add(id(first.value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]


def test_each_facade_of_the_schema_is_known():
    assert len(FACADES) == len(re.findall(r"^CREATE VIEW public\.v_runtime_\w+_write ", FIXTURE.read_text(), re.M)) > 0


def test_enabled_runtime_code_has_zero_direct_dml_on_facade_bases():
    violations: list[str] = []
    combined = "\n".join(_enabled_runtime_sources().values())
    for path, source in _enabled_runtime_sources().items():
        candidates = _asyncpg_sql_literals(path, source)
        candidates.extend(_non_docstring_literals(path, source))
        for base in FACADES.values():
            relation = rf"(?:public\.)?{re.escape(base)}\b"
            match = any(
                re.search(
                    rf"(?:\bINSERT\s+INTO\s+{relation}\s*"
                    rf"(?:\(|VALUES\b|SELECT\b|DEFAULT\b)"
                    rf"|\bUPDATE\s+{relation}"
                    rf"(?:\s+(?:AS\s+)?[a-z_][a-z0-9_]*)?\s+SET\b"
                    rf"|\bDELETE\s+FROM\s+{relation}"
                    rf"(?:\s+(?:AS\s+)?[a-z_][a-z0-9_]*)?\s*"
                    rf"(?:WHERE\b|USING\b|RETURNING\b|;|$))",
                    candidate,
                    re.IGNORECASE,
                )
                for candidate in candidates
            )
            if match:
                violations.append(f"{path.relative_to(ROOT)}:{base}")
    assert violations == []
    for facade in sorted(FACADES):
        assert re.search(
            rf"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+"
            rf"(?:public\.)?{re.escape(facade)}\b",
            combined,
            re.IGNORECASE,
        ), facade
    # The setpoint NOTIFY delivery CAS (the only locked read of the setpoint_changes facade) retired with #1656.
    assert "FROM v_runtime_setpoint_changes_write" not in combined


def test_the_programs_write_exactly_the_facades_that_exist():
    found: set[str] = set()
    for source in _enabled_runtime_sources().values():
        found.update(
            re.findall(
                r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+"
                r"(?:public\.)?(v_runtime_[a-z0-9_]+_write)\b",
                source,
                re.IGNORECASE,
            )
        )
    assert found == set(FACADES)
