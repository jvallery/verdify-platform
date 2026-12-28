"""Production's schema accepts the SQL of the programs and of the Grafana dashboards, each under its own login.

EXPLAIN (GENERIC_PLAN) plans a statement with its parameters left open and does not run it. It fails for a relation, a
column or a function that does not exist, for a wrong type and for a right that the login lacks.
"""

import ast
import asyncio
import importlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest

ROOT = Path(__file__).resolve().parents[1]
STATEMENT = re.compile(r"(?:\s|--.*\n)*(?:SELECT|WITH|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s")
# login, the folder on the program's path, its files, and the fewest statements to find: finding nothing is no pass
PROGRAMS = [
    ("dashboard", ".", "verdify_services/**/*.py", 190),
    ("dashboard", "api", "operator_api.py", 5),
    ("dashboard", "api", "operator_routes/*.py", 0),  # none today
    ("dashboard", "api", "product_metrics.py", 10),
    ("dashboard", "api", "greenhouse_brief_job.py", 5),
    ("api", "api", "main.py", 15),
    ("ingestor", "ingestor", "**/*.py", 260),
    ("mcp", "mcp", "server.py", 50),
    ("setpoint_server", "scripts", "setpoint-server.py", 1),
    ("vision", "deploy/k8s/vision/src", "analyze-greenhouse-snapshot.py", 2),
]
# The ingestor records the equipment counters and receipts with its second login.
COLLECTOR = "verdify_experiment_v2_equipment_source_collector_login"
COLLECTED = re.compile(r"\bfn_record_equipment_(?:counter_sample|state_source_receipt)\(")
EXEMPT = {
    "source_spool.py": "its queue is a SQLite file",
    "write_fanout_row": "only a development copy that listens to production's broker runs it",
    "outcome_kpi cycles_columns": "the columns that two statements share; both are checked whole",
}
# What a function puts in its SQL at run time: one possible value for each name.
AT_RUN_TIME = {
    "activity.py list": {"clauses": ["true"], "bind": lambda value: "$1", "limit": 5},
    "crops.py plantings": {"clauses": ["true"], "args": [1]},
    "crops.py perform": {"names": "name", "marks": "$1", "fields": ["notes"], "sets": "notes = $2"},
    "writes.py _update_one_line": {"assignments": ["enabled = $5"]},
    "series.py raw_series_sql": {
        "bucket": "ts",
        "aggregates": ["avg(temp_avg) AS a0"],
        "any_value": "temp_avg IS NOT NULL",
        "table": "climate",
    },
    "series.py daily_rows_sql": {"selected": "cycles_fog", "stamp_sql": "captured_at", "view": "daily_summary"},
    "series.py forecast_rows_sql": {"selected": "temp_f"},
    "settings.py _update_band_rows": {"target": SimpleNamespace(column="value")},
    "system_health.py probe_last_seen_sql": {"columns": ["temp_north"]},
    "history_spool.py oldest": {"table": "climate"},
    "ingestor.py _insert_climate_row": {"cols_sql": "ts", "placeholders": "$1"},
    "_common.py update_latest_climate_row": {"parts": ["hydro_ph = $1"], "vals": [6, "now"]},
    "alerts.py _soil_probe_offline_cycle": {"columns": ["soil_moisture_west"]},
    "alerts.py _soil_dryout_probe_check": {"col": "soil_moisture_west", "lookback_interval": "2 hours"},
    "confirmation.py setpoint_confirmation_monitor": {"switch_values_sql": "('sw_x', 'fog')"},
    "ha.py water_flowing_sync": {"ph": "$1"},
    "server.py crops": {"sets": ["name = $2"]},
}
# The same for the templates that a program fills with format().
TEMPLATE = {"{open}": "", "{window}": "24 hours", "{limit}": "5", "{source}": "v_equipment_runtime_daily"}


def statements(path, module):
    """(place, statement) for each whole statement of a program, or (place, error) if it cannot be put together."""

    def visit(node, function, names):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name in EXEMPT:
                return
            function, names = node.name, names | AT_RUN_TIME.get(f"{path.name} {node.name}", {})
        if isinstance(node, ast.Constant | ast.JoinedStr | ast.BinOp):
            place = f"{path.relative_to(ROOT)}:{node.lineno}"
            try:
                text = eval(compile(ast.Expression(node), place, "eval"), dict(names))  # noqa: S307 - our own source
            except Exception as error:  # noqa: BLE001
                parts = [part.value for part in ast.walk(node) if isinstance(part, ast.Constant)]
                # Outside a function it is a part of a comprehension, and the module holds the results.
                if function and any(isinstance(part, str) and STATEMENT.match(part) for part in parts):
                    yield place, f"{error!r}: add a value to AT_RUN_TIME"
                return
            if isinstance(text, str) and STATEMENT.match(text):
                yield place, text
            return
        if function and isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            found = list(visit(node.value, function, names))
            if len(found) == 1 and isinstance(node.value, ast.Constant | ast.JoinedStr | ast.BinOp):
                names[node.targets[0].id] = found[0][1]  # a later statement can be made from it
            if f"{function} {node.targets[0].id}" not in EXEMPT:
                yield from found
            return
        for child in ast.iter_child_nodes(node):
            yield from visit(child, function, names)

    yield from visit(ast.parse(path.read_text()), "", vars(module))
    for name, value in vars(module).items():
        if isinstance(value, dict):
            texts = [text for text in value.values() if isinstance(text, str) and STATEMENT.match(text)]
            yield from ((f"{path.relative_to(ROOT)} {name}", text) for text in texts)


def refused(dsn, login, found):
    """What the database says against the statements, by place."""

    async def explain():
        errors = []
        conn = await asyncpg.connect(dsn, user=login)
        for place, text in found:
            try:
                await conn.execute(f"EXPLAIN (GENERIC_PLAN) {text}")
            except asyncpg.PostgresError as error:
                errors.append(f"{place}: {error} in {' '.join(text.split())[:120]}")
        await conn.close()
        return errors

    return asyncio.run(explain())


@pytest.mark.parametrize(("login", "folder", "files", "fewest"), PROGRAMS, ids=lambda value: str(value))
def test_the_schema_accepts_every_statement_of_a_program(campaign_dsn, monkeypatch, login, folder, files, fewest):
    for name in ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_PORT", "DB_NAME"):
        monkeypatch.setenv(name, "1")  # the ingestor wants them at its import; nothing connects with them
    for name in ("ingestor", folder):  # the vision job has a module of the ingestor
        monkeypatch.syspath_prepend(str(ROOT / name))
    own, second = [], []
    for path in sorted((ROOT / folder).glob(files)):
        # Only a file with SQL is imported.
        if path.name not in EXEMPT and re.search(r"\b(?:SELECT|INSERT|UPDATE|DELETE)\b", path.read_text()):
            name = ".".join(path.relative_to(ROOT / folder).with_suffix("").parts)
            for place, text in statements(path, importlib.import_module(name)):
                text = re.sub("|".join(TEMPLATE), lambda match: TEMPLATE[match[0]], text)
                (second if login == "ingestor" and COLLECTED.search(text) else own).append((place, text))
    assert len(own) >= fewest and len(second) == (2 if login == "ingestor" else 0)
    errors = refused(campaign_dsn, f"verdify_{login}_runtime_login", own) + refused(campaign_dsn, COLLECTOR, second)
    assert not errors, "\n".join(errors)


def queries(value):
    if isinstance(value, dict):
        if isinstance(value.get("rawSql"), str):
            yield value["rawSql"]
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from queries(item)


def test_the_schema_accepts_every_query_of_the_dashboards(campaign_dsn):
    start, end = "'2026-05-01T00:00:00Z'", "'2026-05-02T00:00:00Z'"
    macros = {
        "timeFilter": rf"\1 BETWEEN {start} AND {end}",
        "time": r'\1 AS "time"',
        "timeFrom": start,
        "timeTo": end,
    }
    found = []
    for path in sorted((ROOT / "grafana").glob("**/*.json")):
        for text in queries(json.loads(path.read_text())):
            for name, sql in macros.items():
                # As Grafana does it, the argument ends at the first closing bracket.
                text = re.sub(rf"\$__{name}\(([^)]*)\)", sql, text)
            found.append((path.name, text))
    assert len(found) >= 700
    errors = refused(campaign_dsn, "verdify_grafana_runtime_login", found)
    assert not errors, "\n".join(errors)


# EXPLAIN does not look at the sequence that numbers a new row, but the INSERT needs a right to it.
UNNUMBERED = """
SELECT l.rolname || ': ' || c.oid::regclass || ' needs ' || s.oid::regclass
  FROM pg_attrdef d
  JOIN pg_class c ON c.oid = d.adrelid
  JOIN pg_depend u ON u.classid = 'pg_attrdef'::regclass AND u.objid = d.oid AND u.refclassid = 'pg_class'::regclass
  JOIN pg_class s ON s.oid = u.refobjid AND s.relkind = 'S'
  JOIN pg_roles l ON l.rolcanlogin AND NOT l.rolsuper
 WHERE has_any_column_privilege(l.oid, c.oid, 'INSERT')
   AND NOT has_sequence_privilege(l.oid, s.oid, 'USAGE')
"""


def test_a_login_that_may_add_rows_may_number_them(campaign_dsn):
    async def missing():
        conn = await asyncpg.connect(campaign_dsn)
        try:
            everyone = UNNUMBERED.replace("AND NOT has_sequence_privilege(l.oid, s.oid, 'USAGE')", "")
            assert len(await conn.fetch(everyone)) > 5
            return [row[0] for row in await conn.fetch(UNNUMBERED)]
        finally:
            await conn.close()

    assert asyncio.run(missing()) == []
