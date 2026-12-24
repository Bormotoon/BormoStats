import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from common import ym_finance_run as runs

SCOPE = dict(organization_id="org", account_id="a", business_id="1", targets=[("1", "a")])
WINDOW = ("2026-12-01", "2026-12-30")
WAIT = dict(status="rate_limited", next_retry_at="2026-12-24T11:00:00+00:00", retry_scheduled=True)


class TestYmFinanceRun(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, YM_QUOTA_DB=str(Path(folder.name) / "ym.sqlite"))
        env.start()
        self.addCleanup(env.stop)

    def test_child_completion_updates_parent_without_replay(self):
        self.assertIsNone(runs.finance_run_for_main("r1"))
        self.assertFalse(runs.db_path().exists())
        for part in ("main", "services", "bonuses:2026-12"):
            self.assertIsNone(runs.claim("p", part, SCOPE, *WINDOW))
        runs.finish("p", "main", dict(status="success", run_id="r1"))
        runs.finish("p", "services", dict(status="success", rows=0))
        runs.finish("p", "bonuses:2026-12", WAIT)
        run = runs.finance_run_for_main("r1")
        self.assertEqual((run["main_status"], run["status"]), ("success", "partial"))
        self.assertEqual(run["next_retry_at"], WAIT["next_retry_at"])
        self.assertEqual(runs.claim("p", "services", SCOPE, *WINDOW, resume=True)["rows"], 0)
        runs.finish("p", "bonuses:2026-12", dict(status="success"))
        self.assertEqual(runs.finance_run_for_main("r1")["status"], "success")

    def test_concurrent_subscribers_are_not_later_refreshes(self):
        def join(i):
            return runs.claim(str(i), "services", SCOPE, *WINDOW)

        with ThreadPoolExecutor(4) as pool:
            values = list(pool.map(join, range(4)))
        self.assertEqual(values.count(None), 1)
        self.assertIsNone(runs.claim("x", "services", SCOPE, "2026-12-20", "2026-12-31"))
        self.assertIsNone(runs.claim("y", "services", dict(SCOPE, organization_id="o2"), *WINDOW))
        runs.finish(str(values.index(None)), "services", dict(status="success", rows=42))
        for i in range(4):
            self.assertEqual(runs.finance_run(str(i))["parts"]["services"]["rows"], 42)
        self.assertIsNone(join(5))

    def test_exhaustion_and_no_fake_retry(self):
        runs.claim("p", "main", SCOPE, *WINDOW)
        runs.finish("p", "main", dict(WAIT, retry_scheduled=False, retry_pending=True))
        self.assertEqual(runs.finance_run("p")["status"], "rate_limited")
        self.assertIsNone(runs.finance_run("p")["next_retry_at"])
        self.assertIsNone(runs.claim("p", "main", SCOPE, *WINDOW, resume=True))
        runs.finish("p", "main", dict(status="failed", reason="exhausted"))
        self.assertEqual(runs.finance_run("p")["status"], "failed")
        with self.assertRaises(ValueError):
            runs.claim("p", "main", dict(SCOPE, organization_id="other"), *WINDOW)


if __name__ == "__main__":
    unittest.main()
