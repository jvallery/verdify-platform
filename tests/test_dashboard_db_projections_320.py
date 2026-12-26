"""The dashboard's three projections: the review, the relay days and the replayed gaps.

The dashboard's login reads every projection and no table behind one, and the ingestor's login is refused on every
projection.
"""

from __future__ import annotations

import asyncio
import datetime as dt

import asyncpg
from campaign_schema import OWNER

DUTY = "verdify_dashboard_runtime"
LOGIN = "verdify_dashboard_runtime_login"
INGESTOR = "verdify_ingestor_runtime_login"
COLUMNS = {
    "v_dashboard_review": [
        "id", "kind", "review_date", "requested_at", "requested_by", "status", "attempts", "delivered_at", "failure",
        "run_finished_at", "input_tokens", "output_tokens", "total_tokens", "written_at", "summary", "band_proposal",
    ],
    "v_dashboard_relay_day": [
        "date", "greenhouse_id", "equipment", "starts", "run_s", "event_run_s", "repaired_runs", "computed_at",
    ],
    "v_dashboard_gap_replay": [
        "boot", "qseq", "first_ts", "last_ts", "climate_rows", "transition_rows", "format_version", "received_at",
    ],
}  # fmt: skip
BASE_TABLES = ("planner_review", "daily_relay_record", "gap_replay_quarters")


# Production samples of 2026-11-16 and 2026-11-17 (review 2, two relay days, two replayed quarters).
ROWS = """
INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery');
INSERT INTO public.planner_review (run_id, kind, review_date, requested_at, requested_by, status, attempts,
    delivered_at, hermes_run_id, gateway_status, run_finished_at, input_tokens, output_tokens, total_tokens,
    written_at, summary)
VALUES ('00000000-0000-4000-8000-000000000320', 'daily', DATE '2026-11-16', TIMESTAMPTZ '2026-11-17 14:00:04Z',
        'ingestor', 'written', 1, TIMESTAMPTZ '2026-11-17 14:00:04Z', 'run_sample', 202,
        TIMESTAMPTZ '2026-11-17 14:04:04Z', 340590, 14538, 355128, TIMESTAMPTZ '2026-11-17 14:03:07Z',
        'No band edit proposed.');
INSERT INTO public.daily_relay_record (date, equipment, starts, run_s, event_run_s, repaired_runs, computed_at)
VALUES (DATE '2026-11-16', 'heat2', 25, 13741, 13276, 1, TIMESTAMPTZ '2026-11-17 07:02:47Z'),
       (DATE '2026-11-16', 'vent', 22, 4281, 3679, 2, TIMESTAMPTZ '2026-11-17 07:02:47Z');
INSERT INTO public.gap_replay_quarters (boot, qseq, first_ts, last_ts, climate_rows, transition_rows,
    format_version, received_at)
VALUES (2, 55, TIMESTAMPTZ '2026-11-17 15:19:40Z', TIMESTAMPTZ '2026-11-17 15:34:12Z', 15, 2, 2,
        TIMESTAMPTZ '2026-11-17 15:34:46Z'),
       (2, 19, TIMESTAMPTZ '2026-11-17 06:34:24Z', TIMESTAMPTZ '2026-11-17 06:34:24Z', 1, 0, 2,
        TIMESTAMPTZ '2026-11-17 06:35:56Z');
"""

VIEW_ACL = """
SELECT (SELECT count(*) FROM aclexplode(c.relacl) a WHERE a.grantee = c.relowner) AS owner_entries,
       (SELECT count(*) FROM aclexplode(c.relacl) a WHERE a.grantee = 0) AS public_entries,
       (SELECT array_agg(r.rolname || ':' || a.privilege_type || ':' || a.is_grantable::text ORDER BY r.rolname)
          FROM aclexplode(c.relacl) a JOIN pg_roles r ON r.oid = a.grantee
         WHERE a.grantee <> c.relowner) AS others,
       (SELECT count(*) FROM pg_attribute t
         WHERE t.attrelid = c.oid AND t.attnum > 0 AND t.attacl IS NOT NULL) AS column_acls,
       c.relkind::text AS relkind, pg_get_userbyid(c.relowner) = current_user AS owned
  FROM pg_class c WHERE c.oid = $1::text::regclass
"""


async def refused(conn: asyncpg.Connection, sql: str) -> bool:
    try:
        await conn.fetch(sql)
    except asyncpg.InsufficientPrivilegeError:
        return True
    return False


async def scenario(dsn: str) -> dict:
    owner = await asyncpg.connect(dsn, user=OWNER)
    duty = await asyncpg.connect(dsn, user=LOGIN)
    ingestor = await asyncpg.connect(dsn, user=INGESTOR)
    try:
        await owner.execute(ROWS)
        return {
            "view_acls": {view: dict(await owner.fetchrow(VIEW_ACL, f"public.{view}")) for view in COLUMNS},
            "reads": {view: await duty.fetch(f"SELECT * FROM public.{view} ORDER BY 1, 2, 3") for view in COLUMNS},
            "duty_base": {name: await refused(duty, f"SELECT 1 FROM public.{name} LIMIT 1") for name in BASE_TABLES},
            # No privilege of any kind on a base table, by table or by column, held directly or through PUBLIC.
            "duty_privileges": {
                name: await duty.fetchval(
                    "SELECT has_table_privilege(current_user, $1::text, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"
                    " OR has_any_column_privilege(current_user, $1::text, 'SELECT,INSERT,UPDATE,REFERENCES')",
                    f"public.{name}",
                )
                for name in BASE_TABLES
            },
            "ingestor": {view: await refused(ingestor, f"SELECT 1 FROM public.{view} LIMIT 1") for view in COLUMNS},
        }
    finally:
        for conn in (owner, duty, ingestor):
            await conn.close()


def test_the_duty_reads_each_projection_and_nothing_else_reaches_them(campaign_dsn):
    got = asyncio.run(scenario(campaign_dsn))

    # The duty reads none of the base tables.
    assert got["duty_base"] == {name: True for name in BASE_TABLES}
    assert got["duty_privileges"] == {name: False for name in BASE_TABLES}

    # Each view: the owner's entry, one non-grantable SELECT for the duty, no PUBLIC entry, no column ACL.
    for view, acl in got["view_acls"].items():
        assert acl == {
            "owner_entries": acl["owner_entries"],
            "public_entries": 0,
            "others": [f"{DUTY}:SELECT:false"],
            "column_acls": 0,
            "relkind": "v",
            "owned": True,
        }, view
        assert acl["owner_entries"] > 0, view

    # The duty reads exactly the specified columns, in order, with the stored values.
    for view, rows in got["reads"].items():
        assert rows, view
        assert list(rows[0].keys()) == COLUMNS[view], view
    review = got["reads"]["v_dashboard_review"][0]
    assert (review["kind"], review["review_date"], review["status"], review["attempts"]) == (
        "daily",
        dt.date(2026, 11, 16),
        "written",
        1,
    )
    assert (review["input_tokens"], review["output_tokens"], review["total_tokens"]) == (340590, 14538, 355128)
    assert review["failure"] is None and review["band_proposal"] is None
    assert review["summary"] == "No band edit proposed."
    relay = {r["equipment"]: r for r in got["reads"]["v_dashboard_relay_day"]}
    assert (relay["heat2"]["starts"], relay["heat2"]["run_s"], relay["heat2"]["event_run_s"]) == (25, 13741, 13276)
    assert relay["vent"]["repaired_runs"] == 2 and relay["vent"]["greenhouse_id"] == "vallery"
    quarters = {(r["boot"], r["qseq"]): r for r in got["reads"]["v_dashboard_gap_replay"]}
    assert set(quarters) == {(2, 19), (2, 55)}
    assert (quarters[(2, 55)]["climate_rows"], quarters[(2, 55)]["transition_rows"]) == (15, 2)
    assert quarters[(2, 19)]["first_ts"] == quarters[(2, 19)]["last_ts"]

    # Another runtime duty is refused on every projection.
    assert got["ingestor"] == {view: True for view in COLUMNS}
