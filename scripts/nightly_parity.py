"""Compare a paired logical restore with its source snapshot, before migrations.

Use libpq's environment. `source --snapshot ID` imports the same exported
snapshot as pg_dump --snapshot=ID while the exporting transaction is open.
Pipe the JSON privately to `restore` on the socket-only drill database, after
the existing password-free roles check. Neither command initiates a backup.
`history` checks just the immutable UTC interval on an existing restored dump;
it needs no snapshot and never certifies the rest of the database.
"""

import argparse
import json
import re
import subprocess
import sys

HISTORY = {
    "climate": ["2025-08-05 09:26:00+00", 106985],
    "energy": ["2025-08-05 09:26:44.089284+00", 288256],
}

GUARD = """
SELECT 1 / (current_database() = 'verdify_rehearsal' AND current_setting('listen_addresses') = ''
            AND inet_server_addr() IS NULL)::int AS isolated \\gset
"""

HISTORICAL = "\n".join(
    f"""SELECT json_build_array('history','{name}',json_build_array(min(ts)::text,count(*)))
        FROM public.{name} WHERE ts < timestamptz '2025-12-18 00:00:00+00';"""
    for name in HISTORY
)

INVENTORY = r"""
SELECT json_build_array('extension',extname,extversion) FROM pg_extension;
SELECT json_build_array('role',rolname,json_build_array(rolsuper,rolinherit,rolcreaterole,
    rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconnlimit)) FROM pg_roles;
SELECT json_build_array('membership',json_build_array(parent.rolname,child.rolname,grantor.rolname)::text,
    json_build_array(m.admin_option,m.inherit_option,m.set_option))
FROM pg_auth_members m JOIN pg_roles parent ON m.roleid=parent.oid
JOIN pg_roles child ON m.member=child.oid JOIN pg_roles grantor ON m.grantor=grantor.oid;
SELECT json_build_array('function',p.oid::regprocedure::text,
    json_build_array(pg_get_userbyid(p.proowner),encode(sha256(convert_to(pg_get_functiondef(p.oid),'UTF8')),'hex')))
FROM pg_proc p JOIN pg_namespace n ON p.pronamespace=n.oid
WHERE p.prokind IN ('f','p','w') AND n.nspname !~ '^(pg_|information_schema$|_timescaledb_)';
SELECT json_build_array('hypertable',format('%I.%I',hypertable_schema,hypertable_name),num_chunks)
FROM timescaledb_information.hypertables;
SELECT json_build_array('chunk',format('%I.%I',chunk_schema,chunk_name),
    json_build_array(format('%I.%I',hypertable_schema,hypertable_name),range_start,range_end,
                     range_start_integer,range_end_integer,is_compressed,
                     to_regclass(format('%I.%I',chunk_schema,chunk_name)) IS NOT NULL))
FROM timescaledb_information.chunks;
-- Count logical parents, not compressed backing tables. Use the first time
-- dimension, or a date column on ordinary tables, in UTC. Include NULL dates.
WITH relations AS (
 SELECT format('%I.%I',n.nspname,c.relname) AS relation,
        (SELECT a.attname FROM pg_attribute a
         WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
           AND a.atttypid IN ('date'::regtype,'timestamp'::regtype,'timestamptz'::regtype)
         ORDER BY (a.attname=d.column_name) DESC NULLS LAST, (a.attname='ts') DESC, a.attnum LIMIT 1) AS clock
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 LEFT JOIN timescaledb_information.dimensions d ON d.hypertable_schema=n.nspname
       AND d.hypertable_name=c.relname AND d.dimension_number=1
 WHERE c.relkind IN ('r','p') AND c.relpersistence <> 't'
       AND n.nspname !~ '^(pg_|information_schema$|_timescaledb_)'
)
SELECT format('SELECT json_build_array(''table'',%L,json_build_array(%L::text,
  coalesce(json_object_agg(day_key,n),''{}''::json))) FROM
  (SELECT %s AS day_key,count(*) AS n FROM %s GROUP BY 1) AS counts',
  relation,clock,CASE WHEN clock IS NULL THEN '''total''::text'
  ELSE format('coalesce(%I::date::text,''undated'')',clock) END,relation)
FROM relations ORDER BY relation
\gexec
"""


def collect(mode, snapshot=None):
    if mode == "source":
        if not re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-\d+", snapshot or ""):
            raise ValueError("source requires the exported pg_dump snapshot")
        guard = f"SET TRANSACTION SNAPSHOT '{snapshot}';"
    else:
        guard = GUARD
    sql = f"""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
    {guard}
    SET LOCAL search_path = pg_catalog;
    SET LOCAL TIME ZONE 'UTC';
    SET LOCAL DateStyle = 'ISO, YMD';
    SET LOCAL statement_timeout = '20s';
    SET LOCAL lock_timeout = '1s';
    SET LOCAL max_parallel_workers_per_gather = 0;
    {HISTORICAL}
    {INVENTORY if mode != "history" else ""}
    ROLLBACK;"""
    result = subprocess.run(
        ["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1"], input=sql, text=True, capture_output=True, timeout=300
    )
    if result.returncode:
        raise ValueError("read failed; no partial comparison")
    data = {}
    for line in result.stdout.splitlines():
        kind, key, value = json.loads(line)
        if key in data.setdefault(kind, {}):
            raise ValueError(f"duplicate {kind}")
        data[kind][key] = value
    validate(data, mode == "history")
    return data


def validate(data, history_only=False):
    if data.get("history") != HISTORY:
        raise ValueError("historical count or first UTC reading differs")
    if history_only:
        return
    for kind in ("extension", "role", "membership", "function", "table", "hypertable", "chunk"):
        if not data.get(kind):
            raise ValueError(f"incomplete {kind} inventory")
    counts = dict.fromkeys(data["hypertable"], 0)
    for parent, *_, present in data["chunk"].values():
        if present is not True or parent not in counts:
            raise ValueError("missing or orphan chunk")
        counts[parent] += 1
    if counts != data["hypertable"] or not {"public.climate", "public.energy"} <= counts.keys() & data["table"].keys():
        raise ValueError("hypertable inventory disagrees with chunks or tables")


def compare(source, restored):
    validate(source)
    validate(restored)
    for kind in source.keys() | restored.keys():
        if source.get(kind) != restored.get(kind):
            raise ValueError(f"{kind} mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["source", "restore", "history"])
    parser.add_argument("--snapshot")
    args = parser.parse_args()
    if args.mode == "source":
        if sys.stdout.isatty():
            parser.error("pipe source inventory to private storage")
        json.dump(collect("source", args.snapshot), sys.stdout)
    elif args.mode == "restore":
        compare(json.load(sys.stdin), collect("restore"))
        print("PASS: nightly inventory and daily counts")
    else:
        print(json.dumps(collect("history")))


if __name__ == "__main__":
    main()
