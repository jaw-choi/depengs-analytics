"""오프라인 테스트: DuckDB 샘플 데이터로 실행(AWS 불필요).  실행: python -m pytest tests -q"""
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ["GGD_BACKEND"] = "duckdb"

import sql_guard  # noqa: E402
import server  # noqa: E402
from sample_data import generate_events  # noqa: E402


# ── 1. 안전 검사: AI가 위험한 SQL을 만들어도 실행되지 않아야 함 ──
@pytest.mark.parametrize("bad", [
    "DROP TABLE game_analytics.events_live",
    "DELETE FROM game_analytics.events_live",
    "INSERT INTO game_analytics.events_live SELECT * FROM game_analytics.events_live",
    "CREATE TABLE x AS SELECT 1",
    "SELECT 1; DROP TABLE game_analytics.events_live",
    "SELECT * FROM game_analytics.events_stream",          # 원본 테이블(중복 포함)은 막음
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM other_db.events_live",
    "WITH x AS (SELECT 1) SELECT * FROM secret_table",
])
def test_unsafe_sql_rejected(bad):
    with pytest.raises(sql_guard.UnsafeSQL):
        sql_guard.check(bad)
    assert "error" in server.run_query(bad)


def test_limit_enforced():
    assert "LIMIT 50" in sql_guard.check("SELECT * FROM game_analytics.events_live", 50)
    assert "LIMIT 10" in sql_guard.check("SELECT * FROM game_analytics.events_live LIMIT 10", 50)
    assert "LIMIT 50" in sql_guard.check("SELECT * FROM game_analytics.events_live LIMIT 99999", 50)


def test_cte_allowed():
    sql_guard.check("WITH r AS (SELECT run_id FROM game_analytics.events_live) SELECT count(*) FROM r")


# ── 2. 쿼리 실행 ──
def test_run_query_counts_runs():
    res = server.run_query("SELECT count(*) AS n FROM game_analytics.events_live "
                           "WHERE event_name = 'run_summary' AND app_version NOT LIKE '%-dev'")
    expected = sum(1 for e in generate_events() if e["event_name"] == "run_summary" and not e["app_version"].endswith("-dev"))
    assert res["rows"][0][0] == expected
    assert res["executed_sql"].endswith("LIMIT 201")


def test_row_cap():
    res = server.run_query("SELECT event_id FROM game_analytics.events_live", max_rows=5)
    assert res["row_count"] == 5 and res["truncated"] is True


# ── 3. 플테 리포트: 샘플에 넣은 정답과 비교 ──
def test_report_matches_ground_truth():
    rep = server.playtest_report("2026-12-10", 60)
    summary = dict(zip(rep["sections"][0]["columns"], rep["sections"][0]["rows"][0]))
    # 샘플: 30명, 사람 교대 간격 90초 이상, 같은 사람 재시작 간격 25초 이하 → 60초 기준이면 정확히 30명
    assert summary["est_players"] == 30
    assert summary["runs"] == sum(1 for e in generate_events() if e["event_name"] == "run_start" and e["run_id"] != "dev-run")
    # 개발 데이터(wave 30 clear)는 빠져야 함
    waves = {r[1] for r in rep["sections"][2]["rows"]}
    assert 30 not in waves


def test_report_finds_normal_wall():
    rep = server.playtest_report("2026-12-10")
    rows = [r for r in rep["sections"][2]["rows"] if r[0] == "normal"]
    top_wave = max(rows, key=lambda r: r[2])[1]
    assert 14 <= top_wave <= 17       # 샘플에 넣은 노말 16스테이지 벽 근처가 가장 많이 끝난 구간


def test_report_sensitivity():
    rep = server.playtest_report("2026-12-10")
    est = {r[0]: r[1] for r in rep["sections"][4]["rows"]}
    assert est[30] == est[60] == 30      # 재도전 간격(25초 이하)과 교대 간격(90초 이상) 사이 기준이면 정확
    assert est[120] <= 30 and est[300] < est[120]   # 기준이 교대 간격보다 크면 다른 사람을 합쳐 버림


def test_include_dev_and_bad_date():
    with_dev = server.playtest_report("2026-12-10", include_dev=True)
    assert 30 in {r[1] for r in with_dev["sections"][2]["rows"]}
    assert "error" in server.playtest_report("2026-12-10'; DROP")
