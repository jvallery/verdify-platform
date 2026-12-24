import unittest
from copy import deepcopy
from unittest.mock import patch

from scripts import nightly_parity as audit


class NightlyParityTest(unittest.TestCase):
    def setUp(self):
        self.sample = {
            "history": deepcopy(audit.HISTORY),
            "extension": {"timescaledb": "2.29.2"},
            "role": {"reader": [False, True]},
            "membership": {"reader,worker": [False, True, True]},
            "function": {"public.report(integer)": ["owner", "abc"]},
            "table": {
                "public.climate": ["ts", {"2025-08-05": 2, "2025-08-06": 1}],
                "public.energy": ["ts", {"2025-08-05": 1}],
                "public.empty": [None, {}],
            },
            "hypertable": {"public.climate": 1, "public.energy": 1},
            "chunk": {"one": ["public.climate", True], "two": ["public.energy", True]},
        }

    def test_same_total_but_wrong_day(self):
        restored = deepcopy(self.sample)
        audit.compare(self.sample, restored)
        restored["table"]["public.climate"][1] = {"2025-08-05": 1, "2025-08-06": 2}
        with self.assertRaisesRegex(ValueError, "table mismatch"):
            audit.compare(self.sample, restored)

    def test_missing_objects_and_unreadable_chunk(self):
        for kind in self.sample:
            restored = deepcopy(self.sample)
            restored[kind].popitem()
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                audit.compare(self.sample, restored)
        self.sample["chunk"]["one"][-1] = False
        with self.assertRaisesRegex(ValueError, "chunk"):
            audit.validate(self.sample)

    def test_history_is_not_full_parity(self):
        data = {"history": deepcopy(audit.HISTORY)}
        audit.validate(data, history_only=True)
        with self.assertRaises(ValueError):
            audit.compare(data, data)
        data["history"]["energy"][1] -= 1
        with self.assertRaisesRegex(ValueError, "historical"):
            audit.validate(data, history_only=True)

    @patch("scripts.nightly_parity.subprocess.run")
    def test_no_snapshot_or_partial_sql(self, run):
        with self.assertRaisesRegex(ValueError, "snapshot"):
            audit.collect("source")
        run.assert_not_called()
        run.return_value.returncode = 1
        with self.assertRaisesRegex(ValueError, "read failed"):
            audit.collect("restore")
        sql = run.call_args.kwargs["input"]
        self.assertIn("READ ONLY", sql)
        self.assertIn("verdify_rehearsal", sql)
        self.assertNotIn("rolpassword", sql)
