"""쿼리 실행 백엔드
- AthenaBackend: 실제 AWS Athena(읽기 전용 IAM 사용자 + 스캔량 제한 작업그룹 권장)
- DuckDBBackend: 인터넷·AWS 없이 시연·테스트용. 샘플 이벤트를 메모리에 올리고 Trino SQL을 DuckDB SQL로 바꿔 실행
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

ATHENA_USD_PER_TB = 5.0          # Athena 스캔 요금(서울 리전 기준 1TB당 약 5달러, 쿼리당 최소 10MB 과금)


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list]
    bytes_scanned: int = 0
    elapsed_ms: int = 0
    truncated: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        billed = max(self.bytes_scanned, 10 * 1024 * 1024) if self.bytes_scanned else 0
        return {
            "columns": self.columns,
            "rows": self.rows,
            "row_count": len(self.rows),
            "truncated": self.truncated,
            "bytes_scanned": self.bytes_scanned,
            "est_cost_usd": round(billed / 1e12 * ATHENA_USD_PER_TB, 6),
            "elapsed_ms": self.elapsed_ms,
            "notes": self.notes,
        }


class AthenaBackend:
    def __init__(self):
        import boto3
        self.region = os.environ.get("GGD_AWS_REGION", "ap-northeast-2")
        self.workgroup = os.environ.get("GGD_ATHENA_WORKGROUP", "ggd-readonly")
        self.database = os.environ.get("GGD_ATHENA_DATABASE", "game_analytics")
        self.timeout_s = int(os.environ.get("GGD_QUERY_TIMEOUT_S", "60"))
        session = boto3.Session(profile_name=os.environ.get("GGD_AWS_PROFILE") or None, region_name=self.region)
        self.client = session.client("athena")

    def run(self, sql: str, max_rows: int) -> QueryResult:
        started = time.monotonic()
        qid = self.client.start_query_execution(
            QueryString=sql,
            QueryExecutionContext={"Database": self.database},
            WorkGroup=self.workgroup,               # 결과 위치·스캔량 상한은 작업그룹 설정을 따름
        )["QueryExecutionId"]
        delay = 0.3
        while True:
            q = self.client.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
            state = q["Status"]["State"]
            if state in ("SUCCEEDED", "FAILED", "CANCELLED"):
                break
            if time.monotonic() - started > self.timeout_s:
                self.client.stop_query_execution(QueryExecutionId=qid)
                raise TimeoutError(f"{self.timeout_s}초 안에 끝나지 않아 쿼리를 중단했어요.")
            time.sleep(delay)
            delay = min(delay * 1.5, 2.0)
        if state != "SUCCEEDED":
            raise RuntimeError(f"Athena 쿼리 실패({state}): {q['Status'].get('StateChangeReason', '')}")

        columns, rows, truncated = None, [], False
        for page in self.client.get_paginator("get_query_results").paginate(QueryExecutionId=qid):
            result_set = page["ResultSet"]
            if columns is None:
                columns = [c["Name"] for c in result_set["ResultSetMetadata"]["ColumnInfo"]]
                data = result_set["Rows"][1:]       # 첫 줄은 컬럼 이름
            else:
                data = result_set["Rows"]
            for r in data:
                if len(rows) >= max_rows:
                    truncated = True
                    break
                rows.append([c.get("VarCharValue") for c in r["Data"]])
            if truncated:
                break
        stats = q.get("Statistics", {})
        return QueryResult(columns or [], rows,
                           bytes_scanned=int(stats.get("DataScannedInBytes", 0)),
                           elapsed_ms=int((time.monotonic() - started) * 1000),
                           truncated=truncated)


class DuckDBBackend:
    """시연·테스트용. events 목록(dict)을 game_analytics.events_live 테이블로 올린다."""

    def __init__(self, events: list[dict] | None = None):
        import duckdb
        from sample_data import generate_events
        self.con = duckdb.connect()
        self.con.execute("CREATE SCHEMA game_analytics")
        self.con.execute("""CREATE TABLE game_analytics.events_live(
            game_id VARCHAR, event_name VARCHAR, event_id VARCHAR, installation_id VARCHAR, session_id VARCHAR,
            app_version VARCHAR, value BIGINT, run_id VARCHAR, props VARCHAR, dt VARCHAR,
            event_time_utc TIMESTAMP, event_time_kst TIMESTAMP, event_date_kst DATE)""")
        rows = events if events is not None else generate_events()
        cols = ["game_id", "event_name", "event_id", "installation_id", "session_id", "app_version", "value",
                "run_id", "props", "dt", "event_time_utc", "event_time_kst", "event_date_kst"]
        self.con.executemany(f"INSERT INTO game_analytics.events_live VALUES ({','.join('?' * len(cols))})",
                             [[e.get(c) for c in cols] for e in rows])

    def run(self, sql: str, max_rows: int) -> QueryResult:
        import sqlglot
        started = time.monotonic()
        duck_sql = sqlglot.transpile(sql, read="trino", write="duckdb")[0]
        cur = self.con.execute(duck_sql)
        columns = [d[0] for d in cur.description]
        fetched = cur.fetchmany(max_rows + 1)
        rows = [[_plain(v) for v in r] for r in fetched[:max_rows]]
        return QueryResult(columns, rows, elapsed_ms=int((time.monotonic() - started) * 1000),
                           truncated=len(fetched) > max_rows,
                           notes=["시연 모드(DuckDB 샘플 데이터): 실제 플레이 데이터가 아니에요."])


def _plain(v):
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


def make_backend():
    kind = os.environ.get("GGD_BACKEND", "athena").lower()
    return DuckDBBackend() if kind == "duckdb" else AthenaBackend()
