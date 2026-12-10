"""AthenaBackend 로직 테스트(가짜 boto3 클라이언트, AWS 접속 없음)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backends import AthenaBackend  # noqa: E402


class FakeAthena:
    def __init__(self, states, pages, scanned=12345):
        self.states, self.pages, self.scanned, self.started = list(states), pages, scanned, None

    def start_query_execution(self, **kw):
        self.started = kw
        return {"QueryExecutionId": "q1"}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": "boom"},
                                   "Statistics": {"DataScannedInBytes": self.scanned}}}

    def get_paginator(self, name):
        pages = self.pages

        class P:
            def paginate(self, **kw):
                return iter(pages)
        return P()


def _row(*vals):
    return {"Data": [{"VarCharValue": v} for v in vals]}


def _backend(fake):
    b = AthenaBackend.__new__(AthenaBackend)
    b.client, b.workgroup, b.database, b.timeout_s = fake, "ggd-readonly", "game_analytics", 5
    return b


def test_pagination_and_truncation(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    pages = [{"ResultSet": {"ResultSetMetadata": {"ColumnInfo": [{"Name": "wave"}, {"Name": "n"}]},
                            "Rows": [_row("wave", "n"), _row("1", "5"), _row("2", "4")]}},
             {"ResultSet": {"ResultSetMetadata": {"ColumnInfo": []}, "Rows": [_row("3", "3"), _row("4", "2")]}}]
    fake = FakeAthena(["QUEUED", "RUNNING", "SUCCEEDED"], pages)
    res = _backend(fake).run("SELECT 1", max_rows=3)
    assert res.columns == ["wave", "n"]
    assert res.rows == [["1", "5"], ["2", "4"], ["3", "3"]] and res.truncated
    assert fake.started["WorkGroup"] == "ggd-readonly"          # 스캔 제한이 걸린 작업그룹으로 실행
    d = res.to_dict()
    assert d["bytes_scanned"] == 12345 and d["est_cost_usd"] > 0   # 최소 10MB 과금 반영


def test_failed_query_raises(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    import pytest
    with pytest.raises(RuntimeError, match="boom"):
        _backend(FakeAthena(["FAILED"], [])).run("SELECT 1", 10)
