"""The programs agree with the schema that production has (tests/fixtures/campaign-schema.sql).

No database is needed: the schema is read as text. A failure here is a program that asks for an object, a column or a
right that production does not have, or a number that the database and the code no longer share.
"""

import functools
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from campaign_schema import FIXTURE, ROLES

from verdify_schemas import climate_law_constants as law
from verdify_schemas import irrigation as irr
from verdify_schemas import review
from verdify_schemas.telemetry import Diagnostics

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = FIXTURE.read_text()
SELECT, INSERT, UPDATE, EXECUTE = "SELECT", "INSERT", "UPDATE", "EXECUTE"
# Text of comments and code that is not SQL can look like "from climate"; only names of relations count.
RELATIONS = set(re.findall(r"^CREATE (?:MATERIALIZED VIEW|TABLE|VIEW) public\.(\w+)", SCHEMA, re.M))
SQL_TARGET = re.compile(r"(?<!DISTINCT )\b(FROM|JOIN|INTO|UPDATE)\s+(?:LATERAL\s+)?(?:public\.)?([a-z_][a-z0-9_]*)\b")
SQL_FUNCTION = re.compile(r"(?:\bpublic\.|\b(?:SELECT|FROM|LATERAL)\s+)(fn_[a-z0-9_]+)\(")


def table(name):
    """The columns and constraints of a table, as the dump writes them."""
    return SCHEMA.split(f"CREATE TABLE public.{name} (\n", 1)[1].split("\n);", 1)[0]


def table_columns(name):
    return set(re.findall(r"^    (?!CONSTRAINT)(\w+) ", table(name), re.M))


def facade_columns(name):
    """The columns of a view that only lists columns of one table."""
    (columns,) = re.findall(rf"^CREATE VIEW {re.escape(name)} [^;]*?AS\n SELECT ([^;]*?)\n   FROM ", SCHEMA, re.M)
    return [column.strip() for column in columns.split(",")]


def function(name):
    text = SCHEMA.split(f"CREATE FUNCTION public.{name}(", 1)[1]
    return " ".join(text.split("\nALTER FUNCTION ", 1)[0].split())


def values(text):
    return re.findall(r"'(\w+)'::text", text)


def grants(role):
    """What a duty role may do in public, by privilege: names of relations and functions."""
    allowed = {SELECT: set(), INSERT: set(), UPDATE: set(), EXECUTE: set()}
    for privileges, kind, name in re.findall(
        rf"^GRANT (.+?) ON (TABLE|FUNCTION) public\.(\w+)\S*.* TO (?:{role}|PUBLIC);", SCHEMA, re.M
    ):
        for privilege in allowed:
            if (kind == "FUNCTION") == (privilege == EXECUTE) and re.search(rf"\b({privilege}|ALL)\b", privileges):
                allowed[privilege].add(name)
    # Everybody may execute a function until the right of PUBLIC is taken away.
    functions = set(re.findall(r"^CREATE FUNCTION public\.(\w+)", SCHEMA, re.M))
    closed = set(re.findall(r"^REVOKE ALL ON FUNCTION public\.(\w+).* FROM PUBLIC;", SCHEMA, re.M))
    allowed[EXECUTE] |= functions - closed
    return allowed


@pytest.mark.parametrize(
    ("role", "patterns", "sees"),
    [
        (
            "verdify_dashboard_runtime",
            ("verdify_services/**/*.py", "api/operator*.py", "api/operator_routes/**/*.py", "api/product_metrics.py"),
            {"climate", "system_state", "activity_log", "v_dashboard_energy"},
        ),
        # The ingestor records the equipment counters with its second login.
        (
            "verdify_ingestor_runtime|verdify_experiment_equipment_source_collector",
            ("ingestor/**/*.py",),
            {"climate", "alert_silence", "alert_log"},
        ),
        ("verdify_mcp_runtime", ("mcp/**/*.py",), {"daily_summary"}),
        ("verdify_api_runtime", ("api/main.py",), {"climate"}),
    ],
)
def test_a_service_has_a_right_to_each_object_it_names(role, patterns, sees):
    """A failure is a refused statement in production: grant the right to the duty in a new migration."""
    allowed, wanted = grants(role), {SELECT: set(), INSERT: set(), UPDATE: set(), EXECUTE: set()}
    for pattern in patterns:
        for path in ROOT.glob(pattern):
            text = path.read_text()
            for keyword, name in SQL_TARGET.findall(text):
                if name in RELATIONS:
                    wanted[{"INTO": INSERT, "UPDATE": UPDATE}.get(keyword, SELECT)].add(name)
            wanted[EXECUTE].update(SQL_FUNCTION.findall(text))
    assert {privilege: names - allowed[privilege] for privilege, names in wanted.items()} == {
        privilege: set() for privilege in wanted
    }
    # The scan sees what it guards, so it cannot pass by finding nothing.
    assert sees <= wanted[SELECT]


def test_the_alert_monitor_reads_columns_that_the_silences_have():
    read = re.search(r'"SELECT ([a-z_, ]+) FROM alert_silence "', (ROOT / "ingestor/tasks/alerts.py").read_text())
    assert set(read[1].split(", ")) <= table_columns("alert_silence")


# ── No program names what the migrations dropped ────────────────────────────

SOURCES = {".py", ".ts", ".tsx", ".js", ".json", ".yaml", ".yml", ".sh", ".sql", ".md"}
PROGRAMS = (
    "api dashboard deploy grafana ingestor mcp scripts site verdify_public verdify_schemas verdify_services".split()
)
NOT_READ = {
    # The release: these name the sealed states that a database went through.
    "scripts/bootstrap-six-runtime-roles.py",
    "scripts/c0-boundary-transition.py",
    "scripts/c0-migration-delivery.py",
    "scripts/ordinary-boundary-diff.py",
    # A check of a restored backup from before 316. It cannot pass on a backup of today.
    "scripts/qualify-v2-restored-interface.sql",
    # A drawing of the foreign keys that is made from a live database, and its test.
    "verdify_schemas/RELATIONSHIPS.md",
    "verdify_schemas/tests/test_relationships.py",
}


@functools.cache
def dropped():
    """(schema, name) -> migration, for each object that a migration drops and production no longer has."""
    spec = importlib.util.spec_from_file_location("drop_archives", ROOT / "scripts/check-drop-archives.py")
    archives = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = archives
    spec.loader.exec_module(archives)
    live = set(re.findall(r"^CREATE (?:MATERIALIZED VIEW|TABLE|VIEW|FUNCTION|SEQUENCE) (\w+)\.(\w+)", SCHEMA, re.M))
    live |= {("public", role) for role in re.findall(r"^CREATE ROLE (\w+)", ROLES.read_text(), re.M)}
    found = {}
    for path in sorted((ROOT / "db/migrations").glob("*.sql")):
        for _, name in archives.dropped_objects(path.read_text()):
            schema, _, name = name.rpartition(".")
            if re.fullmatch(r"\w+", name):  # not the %I of a format()
                found[schema or "public", name] = path.name
    return {key: path for key, path in found.items() if key not in live}


def dropped_names(text):
    """The dropped objects that a text names. A name that is also a word counts only where SQL has a relation."""
    found = set()
    for name in _names_of_dropped() & set(re.findall(r"\w+", text)):
        # irrigation_schedule is a tool of the MCP server, too.
        word = "_" not in name or name == "irrigation_schedule"
        before = r"\b(?:(?:FROM|JOIN|INTO|UPDATE)\s+(?:public\.)?|public\.)" if word else r"(?<![\w.])(?:public\.)?"
        if re.search(rf"{before}{name}\b", text):
            found.add(name)
    return found


@functools.cache
def _names_of_dropped():
    # A name that lives on in another schema is not gone.
    return {name for _, name in dropped()} - set(re.findall(r"^CREATE [A-Z ]+ \w+\.(\w+)", SCHEMA, re.M))


def test_no_program_dashboard_or_manifest_names_what_a_migration_dropped():
    assert len(dropped()) > 500
    found = {}
    for top in PROGRAMS:
        for path in (ROOT / top).rglob("*"):
            name = path.relative_to(ROOT).as_posix()
            if path.suffix in SOURCES and "node_modules" not in path.parts and name not in NOT_READ and path.is_file():
                if names := dropped_names(path.read_text()):
                    found[name] = names
    assert not found


def test_the_check_for_dropped_names_sees_them():
    assert dropped_names("SELECT 1 FROM public.irrigation_log") == {"irrigation_log"}
    assert dropped_names("SELECT 1 FROM sensors; GRANT x TO verdify_planner_runtime") == {
        "sensors",
        "verdify_planner_runtime",
    }
    assert not dropped_names("the sensors of climate; tool irrigation_schedule; v_irrigation_log_new")


@pytest.mark.parametrize(
    ("schema", "files"),
    [
        ("verdify_grafana_runtime", "grafana/**/*.json"),
        ("verdify_lab_publisher_runtime", "scripts/lab*"),
        ("verdify_setpoint_server_runtime", "scripts/setpoint-server.py"),
        ("verdify_vision_runtime", "deploy/k8s/vision/src/*.py"),
    ],
)
def test_no_login_reads_what_left_its_own_schema(schema, files):
    """Its SQL names the object without the schema, and an object of the same name in public is closed to it."""
    names = "|".join(name for owner, name in dropped() if owner == schema)
    paths = list(ROOT.glob(files))
    assert names and paths
    read = re.compile(rf"\b(?:FROM|JOIN|INTO)\s+(?:{names})\b|\b(?=fn_)(?:{names})\(", re.IGNORECASE)
    for path in paths:
        found = read.search(path.read_text().replace("\\n", " "))
        assert not found, f"{path}: {found[0]}"


def test_each_function_with_the_rights_of_its_owner_has_a_fixed_search_path():
    """Without it a caller chooses which object an unqualified name in the function means."""
    functions = re.split(r"^(?=CREATE (?:FUNCTION|PROCEDURE) )", SCHEMA, flags=re.M)[1:]
    heads = [re.split(r"\n +AS ", text, maxsplit=1)[0] for text in functions]
    trusted = [head for head in heads if "SECURITY DEFINER" in head]
    assert len(trusted) > 40
    assert not [head.split("(")[0] for head in trusted if "SET search_path TO " not in head]


# ── Numbers and names that the database and the code share ──────────────────


def test_the_irrigation_tables_hold_what_the_program_record_can_carry():
    slot, line, ledger, push = (table(f"irrigation_{name}") for name in ("slot", "line", "ledger", "push"))
    fields = irr.RecordSlot.model_fields
    for column in ("on_s", "count", "gap_s", "prewet_s", "flush_s"):
        low, high = (m for m in fields[column].metadata if hasattr(m, "ge") or hasattr(m, "le"))
        assert f"(({column} >= {low.ge}) AND ({column} <= {high.le}))" in slot, column
    low, high = irr.LINE_BOUNDS["daily_cap_min"]
    assert f"((daily_cap_min >= {low}) AND (daily_cap_min <= {high}))" in line
    low, high = irr.START_RANGE[irr.START_KIND["clock"]]
    assert f"'clock'::text) THEN ((start_min >= {low}) AND (start_min <= {high}))" in slot
    low, high = irr.START_RANGE[irr.START_KIND["sunset"]]
    assert f"ELSE ((start_min >= '{low}'::integer) AND (start_min <= {high}))" in slot

    def check(text, name):
        return re.search(rf"CONSTRAINT {name} CHECK (.*)", text)[1]

    assert set(values(check(slot, "irrigation_slot_start_kind_check"))) == {"clock", *set(irr.START_KIND) - {"clock"}}
    assert values(check(line, "irrigation_line_line_id_check")) == list(irr.LINE_IDS)
    assert set(values(check(line, "irrigation_line_kind_check"))) == set(irr.LINE_KIND.values())
    misters = [irr.LINE_IDS[i] for i in sorted(irr.DEGRADED_ONLY_IDX)]
    for text, name in (
        (slot, "irrigation_slot_degraded_only_misters"),
        (line, "irrigation_line_vpd_member_misters"),
        (line, "irrigation_line_schedule_member_misters"),
    ):
        assert values(check(text, name)) == misters, name
    closed = [name for i, name in enumerate(irr.LINE_IDS) if i not in irr.SCHEDULABLE_IDX]
    assert values(check(slot, "irrigation_slot_schedulable_line")) == closed
    assert values(check(ledger, "irrigation_ledger_cause_check")) == [cause.value for cause in irr.IrrigationCause]
    assert values(check(ledger, "irrigation_ledger_outcome_check")) == [outcome.value for outcome in irr.RunOutcome]
    assert f"octet_length(bytes) = {irr.PROGRAM_RECORD_LEN})" in push


def test_the_review_table_matches_its_model():
    checks = dict(re.findall(r"CONSTRAINT planner_review_(\w+)_check CHECK (.*)", table("planner_review")))
    assert set(values(checks["failure"])) == set(review.ReviewFailure.__args__)
    assert set(values(checks["status"])) == set(review.ReviewStatus.__args__)
    assert f"(length(summary) <= {review.REVIEW_SUMMARY_MAX_CHARS})" in checks["summary"]


def test_the_ingestor_writes_only_columns_that_its_views_have(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "ingestor"))
    import entity_map

    diagnostics = set(facade_columns("public.v_runtime_diagnostics_write"))
    assert set(Diagnostics.model_fields) <= diagnostics and set(entity_map.DIAGNOSTIC_MAP.values()) <= diagnostics
    climate = set(facade_columns("public.v_runtime_climate_write"))
    assert set(entity_map.CLIMATE_MAP.values()) | set(entity_map.ESPHOME_FEEDBACK_MAP.values()) <= climate
    assert climate == table_columns("climate") & climate


def test_the_soil_probes_have_a_column_and_a_target_row_can_name_them(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "ingestor"))
    from tasks._common import SOIL_DRYOUT_PROBES

    checks = dict(
        re.findall(r"soil_moisture_targets_(\w+)_check CHECK .*~ '(.*?)'::text", table("soil_moisture_targets"))
    )
    # The rows of production come from this insert. No later migration changes which probe belongs to which zone.
    source = (ROOT / "db/migrations/303-soil-targets-configurable.sql").read_text()
    rows = set(re.findall(r"\('(\w+)',\s*'(soil_moisture_\w+)',\s*'(soil\.\w+)',\s*'(\w+)'\)", source))
    assert rows == {(target, column, sensor, zone) for column, sensor, zone, target in SOIL_DRYOUT_PROBES}
    for column, sensor, zone, _ in SOIL_DRYOUT_PROBES:
        assert column in table_columns("climate")
        assert re.search(checks["probe_column"], column) and re.search(checks["sensor_id"], sensor)
        assert re.search(checks["occupancy_zone"], zone)


def test_the_band_chart_draws_the_lines_of_the_climate_law():
    text = function("fn_band_timeline")
    numbers = re.findall(r"([\d.]+)::double precision AS (\w+)", text.split("law AS (", 1)[1].split("),", 1)[0])
    assert len(numbers) == 11
    assert {name: float(value) for value, name in numbers} == {name: getattr(law, name.upper()) for _, name in numbers}
    assert "CONSTANTS_SHA256 " + law.CONSTANTS_SHA256[:8] in text


def test_the_nightly_dry_out_floor_is_the_floor_of_the_law():
    floor = f"greatest(g.vpd_low, {law.NIGHT_VPD_FLOOR_KPA}::double precision)"
    assert floor in function("fn_band_dryout_night")
    assert f"max(served vpd_low, {law.NIGHT_VPD_FLOOR_KPA} kPa)" in (ROOT / "verdify_services/series.py").read_text()


def test_the_daily_record_counts_the_relays_that_the_controller_counts():
    relays = re.findall(r"\('(\w+)', (true|false), (true|false)\)", function("fn_daily_record_relays"))
    assert len(relays) == 11
    # The controller books a run of these six at each OFF; the counters of the misters do not work so.
    controls = (ROOT / "firmware/greenhouse/controls.yaml").read_text()
    assert "r.runtime_ms += now_ms - r.on_stamp_ms;" in controls
    counted = {name for name, counter, _ in relays if counter == "true"}
    assert counted == {"heat1", "heat2", "fan1", "fan2", "vent", "fog"}
    for name in counted:
        assert f"id(runtime_{name}_ms)" in controls, name
    wet = {name for name, _, water in relays if water == "true"}
    assert wet == {"fog", "mister_south", "mister_west", "mister_center", "drip_wall", "drip_center"}


def test_the_refresh_job_calls_what_exists_in_the_order_of_what_it_reads():
    """The daily record reads the compliance rollup, and both read the materialized views."""
    job = yaml.safe_load((ROOT / "deploy/k8s/components/grafana/band-curve-refresh-cronjob.yaml").read_text())
    command = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
    calls = re.findall(r"SELECT verdify_matview_refresh_runtime\.(fn_\w+)\(\)", command)
    assert calls == [
        "fn_attest_login",
        "fn_refresh_mv_band_curve",
        "fn_refresh_mv_equipment_runtime_daily",
        "fn_refresh_mv_daily_kpi",
        "fn_refresh_band_compliance",
        "fn_refresh_daily_record",
    ]
    for name in calls:
        right = (
            rf"GRANT ALL ON FUNCTION verdify_matview_refresh_runtime\.{name}\(\) TO verdify_matview_refresh_runtime;"
        )
        assert re.search(right, SCHEMA), name


def test_no_number_for_a_person_is_graded_against_the_retired_bands():
    """One band: the served one. The host grades nothing itself, and the graphs read no requested setting."""
    daily = (ROOT / "ingestor/tasks/daily.py").read_text()
    refresh = daily.split("async def _refresh_daily_summary_for_date", 1)[1].split("\nasync def ", 1)[0]
    assert "setpoint_changes" not in refresh and "crop_target_profiles" not in daily
    written = refresh.split("UPDATE daily_summary SET", 1)[1].split('"""', 1)[0]
    for column in ("compliance_pct=", "stress_hours_"):
        assert column not in written, column
    assert "setpoint_changes" not in (ROOT / "verdify_services/series.py").read_text()
    for name in ("fn_band_compliance_5m", "fn_band_compliance_day", "fn_band_compliance_store"):
        assert not re.search("setpoint_changes|crop_target_profiles", function(name)), name


def test_a_replayed_outage_is_no_gap_for_its_readers():
    text = SCHEMA.split("CREATE VIEW public.v_irrigation_day_coverage ", 1)[1].split(";", 1)[0]
    assert "v_data_gaps_unreplayed" in text and not re.search(r"\bdata_gaps\b", text)
    series = (ROOT / "verdify_services/series.py").read_text()
    assert "FROM public.v_data_gaps_unreplayed" in series and "FROM public.data_gaps" not in series


def test_the_days_energy_comes_from_the_meter_columns():
    """The energy of a day is the measured one, and its peak is stored in kW."""
    refresh = " ".join((ROOT / "ingestor/partial_energy.py").read_text().split())
    assert "SET (kwh_total,peak_kw) = ( SELECT ed.measured_kwh::double precision,(ed.peak_watts/1000.0)" in refresh
    view = SCHEMA.split("CREATE VIEW public.v_energy_daily AS", 1)[1].split(";", 1)[0]
    # A clamp that is mounted backwards reads negative: both measured columns take the size of each channel.
    assert "min((abs((checked.ch0_power_w)::numeric) + abs((checked.ch1_power_w)::numeric))) AS load_watts" in view
    for column in ("measured_kwh", "peak_watts"):
        (line,) = re.findall(rf"^ +round\((.*)\) AS {column},?$", view, re.M)
        assert "load_watts" in line, column


def test_the_forecasts_stay_longer_than_the_host_needs_them():
    """The database drops whole chunks, the host deletes rows. The host has to be first."""
    policy = r"add_retention_policy\('public\.weather_forecast', INTERVAL '(\d+) days'\)"
    kept = [
        int(days)
        for path in sorted((ROOT / "db/migrations").glob("*.sql"))
        for days in re.findall(policy, path.read_text())
    ][-1]
    host = re.findall(
        r"fetched_at < now\(\) - interval '(\d+) days'", (ROOT / "ingestor/tasks/forecast.py").read_text()
    )
    assert host == ["30"] and kept >= 35


def test_grafana_sees_when_a_review_was_written_and_not_what_it_says():
    columns = facade_columns("verdify_grafana_runtime.planner_review")
    assert columns == ["id", "kind", "review_date", "status", "requested_at", "written_at"]


def test_the_water_panels_ask_the_view_that_their_login_has():
    right = "GRANT SELECT ON TABLE verdify_grafana_runtime.v_water_attribution_daily TO verdify_grafana_runtime;"
    assert right in SCHEMA
    for board, panels in (("site-climate", {107}), ("site-climate-water", {4, 7, 8, 107})):
        found = json.loads((ROOT / f"grafana/dashboards/{board}.json").read_text())["panels"]
        found += [inner for panel in found for inner in panel.get("panels", [])]
        for panel in found:
            if panel["id"] in panels:
                panels = panels - {panel["id"]}
                sql = " ".join(target.get("rawSql", "") for target in panel["targets"])
                # date is a day, and $__time() inside this query would give Grafana a text.
                assert "FROM v_water_attribution_daily" in sql and "$__time(" not in sql, (board, panel["id"])
        assert not panels, board
