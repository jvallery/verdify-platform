"""A drop migration fails CI unless docs/runbooks/drop-archives.md records its archive (#1700)."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check-drop-archives.py"
SHA = "d02fbfdc710aec0cd65265997eb7c3a854fd2193ae8983c6fcaf47dd181f3a20"
HEADER = "| Migration | Objects | Archive | MANIFEST.sha256 SHA-256 |\n|---|---|---|---|\n"


def load():
    spec = importlib.util.spec_from_file_location("check_drop_archives", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cda = load()


def fixture(tmp_path: Path, sql: str, rows: str = "", number: int = 400) -> tuple[Path, Path]:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / f"{number}-fixture.sql").write_text(sql)
    record = tmp_path / "drop-archives.md"
    record.write_text("# Drop archives\n\n" + HEADER + rows)
    return migrations, record


def run(migrations: Path, record: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--migrations", str(migrations), "--record", str(record)],
        capture_output=True,
        text=True,
    )


def test_a_drop_migration_without_a_record_row_fails(tmp_path):
    migrations, record = fixture(tmp_path, "BEGIN;\nDROP TABLE public.old_runs;\nCOMMIT;\n")
    result = run(migrations, record)
    assert result.returncode == 1
    assert "400-fixture.sql drops table old_runs" in result.stderr


def test_the_same_migration_with_a_record_row_passes(tmp_path):
    row = f"| 400 | `public.old_runs` | archive/phase4-drops-400-20261130 | {SHA} |\n"
    migrations, record = fixture(tmp_path, "BEGIN;\nDROP TABLE public.old_runs;\nCOMMIT;\n", row)
    result = run(migrations, record)
    assert result.returncode == 0, result.stderr


def test_a_row_that_does_not_name_every_dropped_object_fails(tmp_path):
    # A label relabelled to the migration's number must not cover objects its archive never held.
    row = f"| 400 | `public.old_runs` | archive/phase4-drops-vp1750-20261130 | {SHA} |\n"
    sql = "DROP TABLE public.old_runs, public.group_1c;\nDROP FUNCTION public.fn_1c(uuid);\n"
    migrations, record = fixture(tmp_path, sql, row)
    result = run(migrations, record)
    assert result.returncode == 1
    assert "drops table group_1c, function fn_1c, which no" in result.stderr
    assert "table old_runs" not in result.stderr


def test_two_rows_for_one_number_together_name_the_objects(tmp_path):
    rows = (
        f"| 400 | `public.old_runs` | archive/phase4-drops-vp1750-20261130 | {SHA} |\n"
        f"| 400 | `public.group_1c`, `public.fn_1c(uuid)` | archive/phase4-drops-400-20261201 | {SHA} |\n"
    )
    sql = "DROP TABLE public.old_runs, public.group_1c;\nDROP FUNCTION public.fn_1c(uuid);\n"
    migrations, record = fixture(tmp_path, sql, rows)
    result = run(migrations, record)
    assert result.returncode == 0, result.stderr


def test_a_row_without_a_manifest_digest_does_not_count(tmp_path):
    row = "| 400 | `old_runs` | archive/phase4-drops-400-20261130 | pending |\n"
    migrations, record = fixture(tmp_path, "DROP TABLE old_runs;", row)
    assert run(migrations, record).returncode == 1


def test_every_drop_kind_counts_and_comments_do_not():
    sql = """
    -- DROP TABLE only_in_a_comment;
    /* DROP ROLE only_in_a_block_comment; */
    DROP VIEW IF EXISTS public.v_old CASCADE;
    DROP MATERIALIZED VIEW mv_old;
    DROP FUNCTION
        public.fn_a(uuid, timestamp with time zone),
        public.fn_b(text);
    DROP ROLE "Old_Role";
    """
    assert cda.dropped_objects(sql) == [
        ("view", "v_old"),
        ("view", "mv_old"),
        ("function", "fn_a"),
        ("function", "fn_b"),
        ("role", "old_role"),
    ]


def test_drops_inside_dollar_quoted_blocks_and_strings_count():
    sql = """
    DO $do$ BEGIN EXECUTE 'DROP TABLE public.t_dynamic'; END $do$;
    SELECT x FROM (VALUES (1, $ddl$
    DROP TABLE
        public.t_one,
        public.t_two;
    $ddl$)) v(x);
    """
    assert cda.dropped_objects(sql) == [("table", "t_dynamic"), ("table", "t_one"), ("table", "t_two")]


def test_redefined_views_and_functions_and_scratch_objects_are_not_drops():
    sql = """
    DROP VIEW public.v_redefined;
    CREATE VIEW public.v_redefined AS SELECT 1;
    DROP FUNCTION fn_redefined(int);
    CREATE OR REPLACE FUNCTION public.fn_redefined(bigint) RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;
    CREATE TEMP TABLE scratch AS SELECT 1;
    DROP TABLE scratch;
    """
    assert cda.dropped_objects(sql) == []


def test_a_table_dropped_and_created_again_still_counts():
    sql = "DROP TABLE public.readings;\nCREATE TABLE public.readings (id int);\n"
    assert cda.dropped_objects(sql) == [("table", "readings")]


def test_migrations_before_the_rule_are_not_checked(tmp_path):
    migrations, record = fixture(tmp_path, "DROP TABLE old_runs;", number=cda.FIRST_CHECKED - 1)
    assert run(migrations, record).returncode == 0


def test_the_repository_passes_and_records_316():
    assert cda.check(cda.MIGRATIONS, cda.RECORD) == []
    assert 316 in cda.recorded_numbers(cda.RECORD)


def test_dropped_columns_require_each_qualified_name(tmp_path):
    sql = """
    ALTER TABLE IF EXISTS ONLY public.samples
        DROP CONSTRAINT old_check, DROP COLUMN IF EXISTS "value" CASCADE, DROP quality;
    """
    migrations, record = fixture(tmp_path, sql)
    result = run(migrations, record)
    assert result.returncode == 1
    assert "column samples.value, column samples.quality" in result.stderr
    record.write_text(HEADER + f"| 400 | `public.samples.value`, `samples.quality` | archive/sample | {SHA} |\n")
    assert run(migrations, record).returncode == 0


def test_truncate_requires_every_table(tmp_path):
    sql = "TRUNCATE TABLE ONLY public.samples, history.samples * RESTART IDENTITY;"
    row = f"| 400 | `public.samples` | archive/sample | {SHA} |\n"
    migrations, record = fixture(tmp_path, sql, row)
    result = run(migrations, record)
    assert result.returncode == 1
    assert "table history.samples" in result.stderr


def test_data_loss_checks_ignore_comments_privileges_and_scratch_tables():
    sql = """
    -- TRUNCATE samples;
    /* ALTER TABLE samples DROP COLUMN value; */
    GRANT TRUNCATE   ON samples TO writer;
    CREATE TEMP TABLE scratch (value int);
    ALTER TABLE scratch DROP COLUMN value;
    TRUNCATE scratch;
    DO $$ BEGIN EXECUTE 'TRUNCATE public.samples'; END $$;
    """
    assert cda.dropped_objects(sql) == []
    assert cda.dropped_objects(sql, include_data_loss=True) == [("table", "samples")]


def test_conditional_create_does_not_prove_table_is_new():
    sql = """
    CREATE TABLE IF NOT EXISTS entries (id int);
    ALTER TABLE entries DROP COLUMN id;
    TRUNCATE entries;
    """
    assert cda.dropped_objects(sql) == []
    assert cda.dropped_objects(sql, include_data_loss=True) == [("column", "entries.id"), ("table", "entries")]


def test_deleted_rows_chunks_and_schemas_need_a_record(tmp_path):
    sql = """
    DELETE FROM ONLY public.samples WHERE ts < now();
    DROP SCHEMA IF EXISTS old_runtime, history CASCADE;
    SELECT public.drop_chunks('public.readings', older_than => interval '1 year');
    DO $$ BEGIN EXECUTE 'DELETE FROM public.notes'; PERFORM drop_chunks(relation => 'climate'); END $$;
    """
    migrations, record = fixture(tmp_path, sql)
    result = run(migrations, record)
    assert result.returncode == 1
    for name in ("schema old_runtime", "schema history", *("rows of " + t for t in ("samples", "readings", "notes"))):
        assert name in result.stderr
    names = ", ".join(f"`{name}`" for name in ("samples", "old_runtime", "history", "readings", "notes", "climate"))
    record.write_text(HEADER + f"| 400 | {names} | archive/sample | {SHA} |\n")
    assert run(migrations, record).returncode == 0


def test_chunks_of_a_table_that_is_not_named_count():
    assert cda.dropped_objects("SELECT drop_chunks(t, now()) FROM old;", include_data_loss=True) == [
        ("rows of", "<unnamed>")
    ]


def test_built_deletes_called_functions_and_dollar_quoted_statements_count():
    def lost(sql):
        return cda.dropped_objects(sql, include_data_loss=True)

    assert lost("DO $$ BEGIN EXECUTE format('DELETE FROM %I.%I', 'public', 'climate'); END $$;") == [
        ("rows of", "<unnamed>")
    ]
    assert lost("DO $$ BEGIN EXECUTE 'DELETE FROM ' || t; END $$;") == [("rows of", "<unnamed>")]
    assert lost("DO $$ BEGIN EXECUTE $q$DELETE FROM climate$q$; END $$;") == [("rows of", "climate")]
    body = "CREATE FUNCTION public.f() RETURNS void LANGUAGE plpgsql AS $$ BEGIN DELETE FROM climate; END $$;"
    assert lost(body) == []
    assert lost(body + " SELECT f();") == [("rows of", "climate")]


def test_deletes_that_take_nothing_away_are_not_counted():
    sql = """
    -- DELETE FROM samples;
    DROP SCHEMA empty_runtime;
    GRANT DELETE ON samples TO writer;
    CREATE TEMP TABLE scratch (id int);
    DELETE FROM scratch;
    CREATE OR REPLACE FUNCTION public.fn_store(d date) RETURNS void LANGUAGE sql AS $body$
        DELETE FROM public.daily WHERE date = d;
    $body$;
    """
    assert cda.dropped_objects(sql, include_data_loss=True) == []


def function(name: str, body: str) -> str:
    return f"CREATE OR REPLACE FUNCTION {name}() RETURNS int LANGUAGE plpgsql AS $$ BEGIN {body} END $$;\n"


@pytest.mark.parametrize(
    ("statement", "table"),
    [("DELETE FROM public.samples;", "samples"), ("PERFORM drop_chunks('public.readings', now());", "readings")],
)
def test_rows_lost_in_a_helper_of_a_called_helper_need_a_record(tmp_path, statement, table):
    sql = (
        function("public.f", statement)
        + function("g", "PERFORM public.f();")
        + function("h", "PERFORM g();")
        + "SELECT h();"
    )
    migrations, record = fixture(tmp_path, sql)
    result = run(migrations, record)
    assert result.returncode == 1
    assert f"drops rows of {table} but" in result.stderr
    record.write_text(HEADER + f"| 400 | `public.{table}` | archive/sample | {SHA} |\n")
    assert run(migrations, record).returncode == 0


@pytest.mark.parametrize(
    "call", ["n := f();", "RETURN f();", "IF f() > 0 THEN NULL; END IF;", "SELECT 1, f() INTO a, n;"]
)
def test_a_helper_called_inside_an_expression_counts(call):
    sql = function("f", "DELETE FROM samples;") + function("g", call) + "SELECT g();"
    assert cda.dropped_objects(sql, include_data_loss=True) == [("rows of", "samples")]


def test_helpers_that_call_each_other_end_and_count_only_when_called():
    cycle = function("f", "DELETE FROM samples; PERFORM g();") + function("g", "PERFORM f(); PERFORM g();")
    assert cda.dropped_objects(cycle, include_data_loss=True) == []
    assert cda.dropped_objects(cycle + "SELECT g();", include_data_loss=True) == [("rows of", "samples")]


def test_an_unused_helper_that_is_only_named_does_not_count():
    sql = (
        function("public.f", "DELETE FROM samples;")
        + function("unused", "PERFORM f();")
        + function("g", "RETURN 1;")
        + """
        REVOKE ALL ON FUNCTION public.f(), public.unused() FROM PUBLIC;
        COMMENT ON FUNCTION public.f() IS 'f() deletes';
        CREATE TRIGGER t BEFORE INSERT ON samples FOR EACH ROW EXECUTE FUNCTION public.f();
        SELECT g(), 'public.f()'::regprocedure;
        """
    )
    assert cda.dropped_objects(sql, include_data_loss=True) == []
