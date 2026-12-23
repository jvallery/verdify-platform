"""No Grafana panel and no public-site generator reads an object that the migrations drop (plan section 8.5).

The dropped set comes from a static replay of the DDL in ``db/migrations``, file by file and statement by
statement, including the statements that run from dollar-quoted bodies (316 drops from ``$ddl$`` blocks, 317 from
its own tagged bodies). A table, view, materialized view or function that a later statement creates again is live,
so the held-back objects of plan section 8.10 and redefined views never count as dropped.

- Panels: every rawSql of every provisioned dashboard (panels, template variables, annotations) is parsed with
  the PostgreSQL 16 parser, and each relation and function it names is resolved through the Grafana login's
  search path (``verdify_grafana_runtime``, ``pg_catalog``, ``public``).
- Lab site: the scripts of ``scripts/lab-publish-k3s.sh`` that read the database, and the repository modules they
  import. Their SQL is built in Python, so a dropped name in a string literal fails unless an object of that name is
  still live in some schema.
- The share manifest: every uid has its dashboard and every shared panel id is still in it (section 8.10 rule 2).
"""

import ast
import json
import re
from pathlib import Path

import pytest
from pglast import parser

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = ROOT / "db/migrations"
SCHEMA = ROOT / "db/schema.sql"
PUBLISHER = ROOT / "scripts/lab-publish-k3s.sh"
CATALOG = ROOT / "verdify_public/grafana_catalog.json"
DASHBOARD_DIRS = (ROOT / "grafana/dashboards", ROOT / "grafana/provisioning/dashboards/json")
GRAFANA_SEARCH_PATH = ("verdify_grafana_runtime", "pg_catalog", "public")
TIME_MACROS = {"__time", "__timeFrom", "__timeTo", "__timeFilter"}
DOLLAR_BODY = re.compile(r"^\$(\w*)\$(.*)\$\1\$$", re.S)
DROPPED_KINDS = {
    "OBJECT_TABLE": "relation",
    "OBJECT_VIEW": "relation",
    "OBJECT_MATVIEW": "relation",
    "OBJECT_FOREIGN_TABLE": "relation",
    "OBJECT_FUNCTION": "function",
}


def statements(sql):
    return json.loads(parser.parse_sql_json(sql))["stmts"]


def qualified(parts):
    return ("public", parts[0]) if len(parts) == 1 else (parts[-2], parts[-1])


def sval(items):
    return [item["String"]["sval"] for item in items]


def apply_ddl(stmt, catalog, migration):
    """Record what one parsed statement drops or creates, as (kind, schema, name) -> (state, migration)."""
    if "DropStmt" in stmt:
        kind = DROPPED_KINDS.get(stmt["DropStmt"].get("removeType"))
        for obj in stmt["DropStmt"].get("objects", []) if kind else []:
            parts = sval(obj["List"]["items"]) if "List" in obj else sval(obj["ObjectWithArgs"]["objname"])
            catalog[(kind, *qualified(parts))] = ("dropped", migration)
    relation = None
    if "CreateStmt" in stmt:
        relation = stmt["CreateStmt"]["relation"]
    elif "ViewStmt" in stmt:
        relation = stmt["ViewStmt"]["view"]
    elif "CreateTableAsStmt" in stmt:
        relation = stmt["CreateTableAsStmt"]["into"]["rel"]
    if relation:
        catalog[("relation", relation.get("schemaname", "public"), relation["relname"])] = ("live", migration)
    if "CreateFunctionStmt" in stmt:
        catalog[("function", *qualified(sval(stmt["CreateFunctionStmt"]["funcname"])))] = ("live", migration)
    rename = stmt.get("RenameStmt", {})
    if rename.get("renameType") in {"OBJECT_TABLE", "OBJECT_VIEW", "OBJECT_MATVIEW"} and rename.get("relation"):
        schema = rename["relation"].get("schemaname", "public")
        catalog[("relation", schema, rename["relation"]["relname"])] = ("dropped", migration)
        catalog[("relation", schema, rename["newname"])] = ("live", migration)


def replay(sql, catalog, migration, depth=0):
    """Statement by statement; each statement's dollar-quoted bodies are replayed right after it."""
    for piece in parser.split(sql, with_parser=False):
        try:
            for entry in statements(piece):
                apply_ddl(entry["stmt"], catalog, migration)
        except parser.ParseError:
            pass  # a PL/pgSQL fragment or a psql meta-command: only its nested bodies can hold DDL
        if depth >= 6:
            continue
        for token in parser.scan(piece):
            body = DOLLAR_BODY.match(piece[token.start : token.end + 1]) if token.name == "SCONST" else None
            if body:
                replay(body.group(2), catalog, migration, depth + 1)


def migration_order(path):
    return int(re.match(r"\d+", path.name).group()), path.name


_CATALOG = None


def replayed_catalog():
    global _CATALOG
    if _CATALOG is None:
        catalog = {}
        # The baseline dump the migrations run on (it predates migration 290), then every migration in order.
        for path in [SCHEMA, *sorted(MIGRATIONS.glob("[0-9]*.sql"), key=migration_order)]:
            try:
                replay(path.read_text(), catalog, path.stem)
            except parser.ParseError:
                pass  # an old file the scanner cannot split; its nested bodies are not reachable either
        _CATALOG = catalog
    return _CATALOG


def resolve(kind, schema, name, search_path):
    """(schema, dropping migration) when the reference resolves only to dropped objects, else None."""
    catalog = replayed_catalog()
    candidates = [(kind, schema, name)] if schema else [(kind, path, name) for path in search_path]
    known = [(key[1], *catalog[key]) for key in candidates if key in catalog]
    if known and all(state == "dropped" for _, state, _ in known):
        return known[0][0], known[0][2]
    return None


def parse_panel_sql(sql):
    # Grafana variables become a literal and the time macros inert function calls, for syntax analysis only. The
    # PostgreSQL scanner leaves comments and quoted strings untouched for the macros.
    sql = re.sub(r"\$\{[^}]*\}|\[\[[^\]]*\]\]", "1", sql)
    tokens = parser.scan(sql)
    edits = []
    for dollar, name in zip(tokens[:-1], tokens[1:], strict=True):
        if dollar.name != "ASCII_36" or name.start != dollar.end + 1:
            continue
        word = sql[name.start : name.end + 1]
        edits.append((dollar.start, name.end + 1, word if word in TIME_MACROS else "1"))
    for start, end, text in reversed(edits):
        sql = sql[:start] + text + sql[end:]
    return statements(sql)


def references(node, visible_ctes=frozenset()):
    """(kind, schema or None, name) for each relation and function call; CTE names are not relations."""
    if isinstance(node, list):
        for child in node:
            yield from references(child, visible_ctes)
    if not isinstance(node, dict):
        return
    if "RangeVar" in node:
        relation = node["RangeVar"]
        schema = relation.get("schemaname")
        if schema or relation["relname"] not in visible_ctes:
            yield "relation", schema and schema.lower(), relation["relname"]
    if "FuncCall" in node:
        parts = sval(node["FuncCall"]["funcname"])
        yield "function", parts[-2] if len(parts) > 1 else None, parts[-1]

    # A nonrecursive CTE sees earlier siblings, while a recursive WITH gives
    # all the siblings names throughout the WITH. Inner statements may shadow.
    with_clause = node.get("withClause", {})
    ctes = [entry["CommonTableExpr"] for entry in with_clause.get("ctes", [])]
    query_scope = visible_ctes
    if with_clause.get("recursive"):
        query_scope |= {cte["ctename"] for cte in ctes}
    for cte in ctes:
        yield from references(cte["ctequery"], query_scope)
        query_scope |= {cte["ctename"]}
    for key, child in node.items():
        if key != "withClause":
            yield from references(child, query_scope)


def panels(items):
    for panel in items:
        yield panel
        yield from panels(panel.get("panels", []))


def dashboard_queries(dashboard):
    """(location, sql) for every SQL the dashboard runs."""
    for panel in panels(dashboard.get("panels", [])):
        for target in panel.get("targets") or []:
            if target.get("rawSql"):
                yield f"{panel.get('id')} target {target.get('refId', 'unlabelled')}", target["rawSql"]
    for variable in dashboard.get("templating", {}).get("list", []):
        query = variable.get("query")
        query = query.get("query") if isinstance(query, dict) else query
        if variable.get("type") == "query" and isinstance(query, str) and query.strip():
            yield f"variable {variable.get('name')}", query
    for annotation in dashboard.get("annotations", {}).get("list", []):
        query = annotation.get("rawQuery") or (annotation.get("target") or {}).get("rawSql")
        if query:
            yield f"annotation {annotation.get('name')}", query


def sql_errors(location, sql):
    try:
        found = set(references(parse_panel_sql(sql)))
    except parser.ParseError as error:
        return [f"{location}: SQL failed to parse: {error}"]
    errors = []
    for kind, schema, name in sorted(found, key=lambda ref: (ref[0], ref[1] or "", ref[2])):
        dropped = resolve(kind, schema, name, GRAFANA_SEARCH_PATH)
        if dropped:
            errors.append(f"{location} references {kind} {dropped[0]}.{name} dropped by migration {dropped[1]}")
    return errors


def dashboards():
    found = {}
    for directory in DASHBOARD_DIRS:
        for path in sorted(directory.glob("*.json")):
            dashboard = json.loads(path.read_text())
            found[dashboard["uid"]] = dashboard
    return found


def generator_files():
    """The publisher's database scripts and the repository modules they import, transitively."""
    steps = re.findall(r"^from_database \w+ ([\w.-]+)", PUBLISHER.read_text(), re.M)
    assert steps == ["lab-export-csv.py", "lab-numbers.py"]
    seen = {}

    def visit(path):
        if path in seen:
            return
        seen[path] = path.read_text()
        if path.suffix != ".py":
            return
        for node in ast.walk(ast.parse(seen[path])):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                modules = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
            for module in modules:
                parts = module.split(".")
                for base in (ROOT, ROOT / "scripts", path.parent):
                    for candidate in (base.joinpath(*parts).with_suffix(".py"), base.joinpath(*parts, "__init__.py")):
                        if candidate.is_file():
                            visit(candidate.resolve())

    for step in steps:
        visit((ROOT / "scripts" / step).resolve())
    return seen


def string_literals(path, text):
    if path.suffix == ".py":
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield node.lineno, node.value
    else:
        for number, line in enumerate(text.splitlines(), 1):
            if not line.lstrip().startswith("#"):
                yield number, line


def generator_errors(files):
    catalog = replayed_catalog()
    live = {name for (_, _, name), (state, _) in catalog.items() if state == "live"}
    dropped = {}
    for (kind, schema, name), (state, migration) in catalog.items():
        if state == "dropped" and name not in live:
            dropped[name] = (kind, schema, migration)
    assert dropped
    word = re.compile(r"\b(" + "|".join(sorted(map(re.escape, dropped), key=len, reverse=True)) + r")\b")
    errors = []
    for path, text in files.items():
        for line, literal in string_literals(path, text):
            for match in word.finditer(literal):
                kind, schema, migration = dropped[match.group(1)]
                errors.append(
                    f"{path.relative_to(ROOT)}:{line} names {kind} {schema}.{match.group(1)} "
                    f"dropped by migration {migration}"
                )
    return errors


def test_replay_finds_the_plan_drops_and_keeps_held_back_objects():
    catalog = replayed_catalog()
    for kind, schema, name, migration in [
        ("relation", "public", "twin_decisions", "316"),
        ("relation", "public", "v_setpoint_forward", "317"),
        ("relation", "public", "gpu_power", "309"),
        ("function", "public", "fn_house_compliance", "309"),
    ]:
        state, by = catalog[(kind, schema, name)]
        assert state == "dropped" and by.startswith(migration), (name, state, by)
    # Held back for the public site (plan section 8.10) or redefined after a drop: live.
    for kind, schema, name in [
        ("relation", "public", "setpoint_plan"),
        ("relation", "public", "v_active_plan"),
        ("relation", "public", "v_planner_performance"),
        ("relation", "public", "plan_journal"),
        ("relation", "public", "daily_summary"),
        ("function", "public", "fn_band_timeline"),
        ("function", "public", "fn_planner_scorecard"),
    ]:
        assert catalog[(kind, schema, name)][0] == "live", name


@pytest.mark.parametrize(
    "inject", [None, "relation", "function"], ids=["current-source", "dropped-relation", "dropped-function"]
)
def test_no_dashboard_query_reads_a_dropped_object(inject):
    found = dashboards()
    if inject:
        panel = next(panel for panel in panels(found["site-home"]["panels"]) if panel["id"] == 2)
        target = next(target for target in panel["targets"] if target["refId"] == "A")
        predicate = (
            "EXISTS (SELECT 1 FROM public.twin_decisions)"
            if inject == "relation"
            else "fn_house_compliance('1 day') > 0"
        )
        target["rawSql"] = f"{target['rawSql'].strip().rstrip(';')} WHERE {predicate}"

    errors = [
        error
        for uid, dashboard in found.items()
        for location, sql in dashboard_queries(dashboard)
        for error in sql_errors(f"{uid}/{location}", sql)
    ]
    expected = {
        None: [],
        "relation": [
            "site-home/2 target A references relation public.twin_decisions dropped by migration "
            "316-experiment-v2-and-shadow-drops"
        ],
        "function": [
            "site-home/2 target A references function public.fn_house_compliance dropped by migration "
            "309-one-band-retirement"
        ],
    }[inject]
    assert errors == expected, "\n".join(errors)


@pytest.mark.parametrize("inject", [False, True], ids=["current-source", "dropped-relation"])
def test_no_site_generator_reads_a_dropped_object(inject):
    files = generator_files()
    if inject:
        path = (ROOT / "scripts/lab-numbers.py").resolve()
        files[path] += '\nPROBE_SQL = "SELECT count(*) FROM public.v_setpoint_forward"\n'
    errors = generator_errors(files)
    expected = (
        [
            f"scripts/lab-numbers.py:{files[path].count(chr(10))} names relation "
            "public.v_setpoint_forward dropped by migration 317-served-band-readers-and-relay-record"
        ]
        if inject
        else []
    )
    assert errors == expected, "\n".join(errors)


def test_share_manifest_uids_and_panels_are_provisioned():
    found = dashboards()
    catalog = json.loads(CATALOG.read_text())
    assert len(catalog) == 20
    missing = [
        f"{uid}/{panel_id}"
        for uid, entry in catalog.items()
        for panel_id in entry["panels"]
        if uid not in found or panel_id not in {panel.get("id") for panel in panels(found[uid]["panels"])}
    ]
    assert missing == [], missing


PROVISIONED_DATASOURCE = {"type": "grafana-postgresql-datasource", "uid": "verdify-tsdb"}


def test_every_shared_panel_target_names_the_provisioned_data_source():
    """#2002: the public dashboard query route resolves a target's data source by its uid and type, and it cannot
    resolve a target with none (``query.invalidDatasourceId``) or a panel that mixes the legacy ``postgres`` type
    with the provisioned one (``data source not found``). Every target of a shared panel names the provisioned
    data source, and so does the panel."""
    found = dashboards()
    catalog = json.loads(CATALOG.read_text())
    wrong = []
    for uid, entry in catalog.items():
        shared = {panel.get("id"): panel for panel in panels(found[uid]["panels"])}
        for panel_id in entry["panels"]:
            panel = shared[panel_id]
            targets = panel.get("targets") or []
            for target in targets:
                if target.get("datasource") != PROVISIONED_DATASOURCE:
                    wrong.append(f"{uid}/{panel_id} target {target.get('refId')}: {target.get('datasource')}")
            if targets and panel.get("datasource") != PROVISIONED_DATASOURCE:
                wrong.append(f"{uid}/{panel_id} panel: {panel.get('datasource')}")
    assert wrong == [], wrong


@pytest.mark.parametrize(
    ("predicate", "reject"),
    [
        ("EXISTS (SELECT 1 FROM public.twin_decisions)", True),
        ("EXISTS (SELECT 1 FROM PUBLIC.TWIN_DECISIONS)", True),
        ('EXISTS (SELECT 1 FROM public."twin_decisions")', True),
        ("EXISTS (SELECT 1 FROM twin_decisions)", True),
        ("EXISTS (SELECT 1 FROM public.setpoint_plan)", False),
        ("EXISTS (SELECT 1 FROM daily_summary)", False),
        ("EXISTS (SELECT 1 FROM other_schema.twin_decisions)", False),
        ("EXISTS (WITH twin_decisions AS (SELECT 1) SELECT 1 FROM twin_decisions)", False),
        ("EXISTS (WITH twin_decisions AS (SELECT 1) SELECT 1 FROM public.twin_decisions)", True),
        ("EXISTS (WITH twin_decisions AS (SELECT 1 FROM twin_decisions) SELECT 1 FROM twin_decisions)", True),
        ("'public.twin_decisions' IS NOT NULL /* FROM public.twin_decisions /* nested */ */", False),
        ("'$zone' = '${zone:csv}' AND $__timeFilter(ts)", False),
    ],
)
def test_panel_sql_resolution(predicate, reject):
    dashboard = dashboards()["site-home"]
    panel = next(panel for panel in panels(dashboard["panels"]) if panel["id"] == 2)
    target = next(target for target in panel["targets"] if target["refId"] == "A")
    sql = f"{target['rawSql'].strip().rstrip(';')} WHERE {predicate}"
    assert sql_errors("site-home/2 target A", sql) == (
        [
            "site-home/2 target A references relation public.twin_decisions dropped by migration "
            "316-experiment-v2-and-shadow-drops"
        ]
        if reject
        else []
    )
