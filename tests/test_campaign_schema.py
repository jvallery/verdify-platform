import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from campaign_schema import FUNCTIONS, READERS, install, migration_stamp, prepare, schema_script, validate

DUMP = r"""\restrict example
CREATE TABLE public.schema_migrations (seq integer);
GRANT SELECT ON TABLE public.schema_migrations TO reader;
-- PostgreSQL database dump complete
\unrestrict example
"""


class CampaignSchemaTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.migrations = self.root / "db/migrations"
        self.migrations.mkdir(parents=True)
        (self.migrations / "340-first.sql").write_text("SELECT 1;")
        self.stamp = migration_stamp(self.root)

    def test_acl_survives_and_new_migration_invalidates_both_source_and_fixture(self):
        fixture = self.root / "schema.sql"
        fixture.write_text(prepare(DUMP, self.stamp, self.root))
        sql = schema_script(fixture, self.root)
        self.assertIn("GRANT SELECT", sql)
        self.assertNotIn("restrict", sql)
        for successor in ("340a-between.sql", "341-next.sql"):
            (self.migrations / successor).write_text("SELECT 2;")
            self.assertIn(successor, migration_stamp(self.root))
            with self.assertRaisesRegex(ValueError, "renew"):
                schema_script(fixture, self.root)
            with self.assertRaisesRegex(ValueError, "source database"):
                prepare(DUMP, self.stamp, self.root)

    def test_the_file_of_this_checkout_has_the_newest_migration(self):
        self.assertIn("CREATE TABLE public.climate (", schema_script())

    def test_the_file_has_coarser_site_constants(self):
        for declaration in (
            "lat CONSTANT DOUBLE PRECISION := {};",
            "lon_deg double precision := {};",
            "lat_rad float8 := RADIANS({});",
        ):
            fine = f"    {declaration.format('-12.3456')}\n{DUMP}"
            self.assertIn(declaration.format("-12.35"), prepare(fine, self.stamp, self.root))
            with self.assertRaisesRegex(ValueError, "site constant"):
                validate(re.sub(r"(?m)^\\.*$", "", fine))
        # Other constants of the same functions stay as they are.
        self.assertIn("x := 280.46646;", prepare(f"    x := 280.46646;\n{DUMP}", self.stamp, self.root))

    async def test_each_missing_direct_grant_fails_install(self):
        fixture = self.root / "schema.sql"
        fixture.write_text(prepare(DUMP, self.stamp, self.root))
        conn = AsyncMock()
        conn.fetchval.return_value = False
        grants = {(name, fn) for name in READERS for fn in FUNCTIONS}
        self.assertEqual(len(grants), 14)
        conn.fetch.return_value = grants
        await install(conn, fixture, self.root)
        for grant in grants:
            with self.subTest(grant=grant), self.assertRaises(ValueError) as exc:
                conn.fetch.return_value = grants - {grant}
                await install(conn, fixture, self.root)
            self.assertIn(repr(grant), str(exc.exception))

    def test_refuses_data_or_incomplete_dump(self):
        for bad in (
            DUMP + "COPY public.t FROM stdin;",
            DUMP + "INSERT INTO public.t VALUES (1);",
            DUMP + "SELECT pg_catalog.setval('public.t_id_seq', 2, true);",
            DUMP + "CREATE USER fixture;",
            DUMP.split("-- PostgreSQL")[0],
            DUMP + "\\connect other",
            DUMP + "-- " + ".".join(map(str, (10, 0, 0, 1))),
            DUMP + "-- " + ":".join(["0a"] * 6),
            DUMP + "-- " + ":".join(["fd00", "1", "2", "3", "4"]),
            DUMP + "-- host" + ".lan",
            DUMP + "-- https://host.example",
            DUMP + "-- somebody@host.example",
            DUMP + "-- db.namespace.svc.cluster.local",
        ):
            with self.assertRaises(ValueError):
                prepare(bad, self.stamp, self.root)
