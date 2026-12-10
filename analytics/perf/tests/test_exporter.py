import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import exporter  # noqa: E402
from prometheus_client import generate_latest  # noqa: E402


class FakeAthena:
    def __init__(self, rows, states=("RUNNING", "SUCCEEDED")):
        self.rows, self.states, self.sql = rows, list(states), None

    def start_query_execution(self, QueryString, WorkGroup, QueryExecutionContext):
        self.sql = QueryString
        return {"QueryExecutionId": "q1"}

    def get_query_execution(self, QueryExecutionId):
        return {"QueryExecution": {"Status": {"State": self.states.pop(0), "StateChangeReason": "bad"}}}

    def get_paginator(self, name):
        rows = self.rows

        class Pager:
            def paginate(self, QueryExecutionId):
                yield {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": v} if v is not None else {} for v in r]} for r in rows]}}
        return Pager()


class ExporterTest(unittest.TestCase):
    def test_run_query_returns_dicts(self):
        fake = FakeAthena([["build", "fps_avg"], ["release", "59.5"]])
        rows = exporter.run_query(fake, "SELECT 1", poll=0)
        self.assertEqual(rows, [{"build": "release", "fps_avg": "59.5"}])

    def test_failed_query_raises(self):
        with self.assertRaises(RuntimeError):
            exporter.run_query(FakeAthena([], states=("FAILED",)), "SELECT 1", poll=0)

    def test_apply_sets_gauges_and_clears_old_buckets(self):
        exporter.apply("by_enemies", [{"build": "dev", "bucket": "40+", "samples": "3", "fps_avg": "31.2",
                                       "fps_1low": None, "frame_p95": "40", "cpu_avg": "22", "objects": "500"}])
        text = generate_latest().decode()
        self.assertIn('depengs_perf_enemies_fps_avg{bucket="40+",build="dev"} 31.2', text)
        exporter.apply("by_enemies", [])
        self.assertNotIn('bucket="40+"', generate_latest().decode())

    def test_queries_exclude_ai_and_have_no_player_id_output(self):
        for name, sql in exporter.QUERIES.items():
            q = sql.format(db="game_analytics", hours=72)
            self.assertIn("NOT LIKE '%-ai-dev'", q)
            select = q.split(")\n", 1)[1]  # 공통 WITH 다음의 바깥 SELECT
            self.assertNotIn("installation_id AS", select)
            self.assertNotRegex(select.split("FROM")[0], r"SELECT[^,]*installation_id\s*,")


if __name__ == "__main__":
    unittest.main()
