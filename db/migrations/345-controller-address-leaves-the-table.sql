-- 345: the row of the greenhouse no longer holds settings of the controller connection. The ingestor takes them from its
-- configuration only (#2363), and nothing else reads the two columns.
-- DROP COLUMN only hides a column: the row keeps its bytes in the table's file. CLUSTER writes the table, which has one
-- row, into a new file without them. No view, function, index or constraint uses either column, so there is no CASCADE.
-- The table is locked for milliseconds. Many tables refer to it, so an insert that waits for the lock waits as long.
-- Rollback: every older image works with this schema. An older ingestor that asks for the columns logs a warning and
-- takes its configuration.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '10s';
-- PENDING until 341 to 344 are final: the predecessor block with 344's checksum, the successor block, and the api and
-- ingestor receipts if their seals move. Both blocks are measured with scripts/qualify-migration-successor.py.

ALTER TABLE public.greenhouses DROP COLUMN esp32_host, DROP COLUMN esp32_api_key;
CLUSTER public.greenhouses USING greenhouses_pkey;
ALTER TABLE public.greenhouses SET WITHOUT CLUSTER;
