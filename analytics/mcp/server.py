"""Depengs 게임 운영 데이터 MCP 서버

AI(Claude 등)가 플레이 데이터를 직접 조회·분석할 수 있게 하는 도구 3개:
- get_schema: 테이블 컬럼·이벤트 목록·SQL 작성 요령
- run_query: 읽기 전용 SQL 실행(SELECT만, events_live만, 행 수 제한, 비용 표시)
- playtest_report: 플레이테스트 분석 묶음 실행(현장 PC 공용 환경의 참가자 추정 포함)

실행
  실제 데이터:  python server.py                     (AWS 프로필·Athena 작업그룹 필요, README 참고)
  시연(오프라인): GGD_BACKEND=duckdb python server.py  (가짜 샘플 데이터)
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import sql_guard
from backends import make_backend

HERE = Path(__file__).resolve().parent
CATALOG = json.loads((HERE / "event_catalog.json").read_text(encoding="utf-8"))
QUERIES_FILE = Path(os.environ.get("GGD_QUERIES_FILE", HERE.parent / "athena" / "queries_playtest.sql"))
MAX_ROWS_LIMIT = 1000

server = MCPServer(
    name="ggd-ops",
    instructions=(
        "Depengs(펭귄 디펜스) 플레이 데이터 분석 도구. 처음에는 get_schema로 이벤트와 컬럼을 확인하고, "
        "플레이테스트 전체 요약은 playtest_report, 세부 질문은 run_query(읽기 전용 Trino SQL)를 쓴다. "
        "현장 PC를 여러 명이 쓰므로 '사람' 수치는 추정치임을 답변에 밝히고, '판' 수치(run_id 기준)를 우선 근거로 쓴다. "
        "개발 데이터(app_version이 '-dev'로 끝남)는 기본적으로 제외한다."
    ),
)

_backend = None


def backend():
    global _backend
    if _backend is None:
        _backend = make_backend()
    return _backend


@server.tool()
def get_schema() -> dict:
    """분석용 테이블(game_analytics.events_live)의 컬럼, 이벤트 종류와 속성(props), SQL 작성 요령을 돌려준다."""
    return {"table": "game_analytics.events_live", **CATALOG}


@server.tool()
def run_query(sql: str, max_rows: int = 200) -> dict:
    """읽기 전용 SQL(Trino/Athena 문법)을 실행한다.
    SELECT만 가능하고 game_analytics.events_live만 읽을 수 있다. 결과는 최대 max_rows행(최대 1000).
    결과에는 스캔한 데이터 양과 예상 비용(USD)이 함께 나온다."""
    max_rows = max(1, min(int(max_rows), MAX_ROWS_LIMIT))
    try:
        safe_sql = sql_guard.check(sql, max_rows + 1)   # 1행 더 받아서 잘렸는지 판단
    except sql_guard.UnsafeSQL as e:
        return {"error": str(e), "hint": "get_schema로 테이블과 컬럼을 확인한 뒤 SELECT 한 문장으로 다시 시도하세요."}
    result = backend().run(safe_sql, max_rows).to_dict()
    result["executed_sql"] = safe_sql
    return result


# ── 플레이테스트 리포트 ─────────────────────────────────────────────
_REPORT_TITLES = [
    "요약: 판 수·추정 참가자 수·1인당 판 수·재도전 비율",
    "참가자 첫 판 경험(모드별)",
    "판이 끝난 스테이지 분포(난이도 벽 찾기)",
    "판 사이 쉬는 시간 분포(참가자 구분 기준의 근거)",
    "기준값 민감도(30/60/120/300초)",
]


def build_report_queries(date: str, gap_sec: int = 60, include_dev: bool = False) -> list[str]:
    """queries_playtest.sql을 읽어, 뷰(playtest_runs)를 만들지 않고 WITH로 붙인 읽기 전용 쿼리 5개로 바꾼다."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ValueError("date는 YYYY-MM-DD 형식이어야 해요.")
    text = QUERIES_FILE.read_text(encoding="utf-8")
    statements = [s.strip() for s in _split_sql(text) if s.strip()]
    view, queries = statements[0], statements[1:]
    m = re.search(r"CREATE OR REPLACE VIEW\s+game_analytics\.playtest_runs\s+AS\s+(.*)", view, re.S)
    if not m or len(queries) != len(_REPORT_TITLES):
        raise RuntimeError(f"{QUERIES_FILE.name} 구조가 예상과 달라요(뷰 1개 + 쿼리 {len(_REPORT_TITLES)}개).")
    body = m.group(1)
    body = _replace_once(body, "DATE '2026-12-10'", f"DATE '{date}'")
    body = _replace_once(body, "date_diff('second', prev_end_kst, start_kst) >= 60",
                         f"date_diff('second', prev_end_kst, start_kst) >= {int(gap_sec)}")
    if include_dev:
        body = _replace_once(body, "AND app_version NOT LIKE '%-dev'", "")
    return [f"WITH playtest_runs AS (\n{body}\n)\n" + q.replace("game_analytics.playtest_runs", "playtest_runs")
            for q in queries]


@server.tool()
def playtest_report(date: str = "2026-12-10", gap_sec: int = 60, include_dev: bool = False) -> dict:
    """플레이테스트 하루치 분석을 한 번에 실행한다(판 기준 수치는 정확, 참가자 수치는 추정).
    date: 한국 날짜(YYYY-MM-DD). gap_sec: 판 사이가 이 초 이상 비면 다른 참가자로 본다.
    include_dev: 개발 빌드 데이터까지 포함할지(리허설 확인용)."""
    try:
        queries = build_report_queries(date, gap_sec, include_dev)
    except (ValueError, RuntimeError) as e:
        return {"error": str(e)}
    sections, total_bytes = [], 0
    for title, q in zip(_REPORT_TITLES, queries):
        res = backend().run(sql_guard.check(q, 500), 500).to_dict()
        total_bytes += res["bytes_scanned"]
        sections.append({"title": title, "columns": res["columns"], "rows": res["rows"]})
    return {
        "date": date, "gap_sec": gap_sec, "include_dev": include_dev,
        "sections": sections,
        "bytes_scanned": total_bytes,
        "caveats": [
            "참가자 수는 '판 사이 쉬는 시간 또는 게임 재시작'으로 나눈 추정치예요(현장 PC 1대 공용).",
            "판 단위 수치(스테이지 분포 등)는 run_id 기준이라 정확해요.",
        ],
    }


def _split_sql(text: str) -> list[str]:
    """주석을 지우고 ; 기준으로 문장을 나눈다(문자열 안의 ;는 이 파일에 없음)."""
    no_comments = "\n".join(line.split("--", 1)[0] if not line.lstrip().startswith("--") else ""
                            for line in text.splitlines())
    return no_comments.split(";")


def _replace_once(s: str, old: str, new: str) -> str:
    if s.count(old) != 1:
        raise RuntimeError(f"queries_playtest.sql에서 '{old}'를 정확히 한 번 찾지 못했어요.")
    return s.replace(old, new)


if __name__ == "__main__":
    server.run()   # stdio
