"""Depengs 성능 Exporter: Athena의 perf_sample 집계를 Prometheus 수치로 내보낸다.

- 5분(REFRESH_SEC)마다 최근 WINDOW_HOURS 시간의 perf_sample을 Athena로 집계한다.
- /metrics 로 내보내고, Prometheus가 가져간다(ServiceMonitor).
- PC를 구분하는 ID(installation_id)는 내보내지 않는다. 빌드·적 수 구간·사양 구간별 집계만.
"""
import os
import threading
import time

import boto3
from prometheus_client import Gauge, start_http_server

WORKGROUP = os.environ.get("ATHENA_WORKGROUP", "depengs-perf")
DATABASE = os.environ.get("ATHENA_DATABASE", "game_analytics")
WINDOW_HOURS = int(os.environ.get("WINDOW_HOURS", "72"))
REFRESH_SEC = int(os.environ.get("REFRESH_SEC", "300"))
PORT = int(os.environ.get("PORT", "9108"))

# perf_sample 한 줄을 숫자 컬럼으로 펼친 공통 부분. AI 자동 플레이(-ai-dev)와 test는 제외.
BASE = """
WITH s AS (
  SELECT CASE WHEN app_version LIKE '%-dev' THEN 'dev' ELSE 'release' END AS build,
         installation_id,
         CAST(json_extract_scalar(props, '$.fps_avg') AS double)   AS fps_avg,
         CAST(json_extract_scalar(props, '$.fps_1low') AS double)  AS fps_1low,
         CAST(json_extract_scalar(props, '$.frame_ms_p95') AS double) AS frame_p95,
         CAST(json_extract_scalar(props, '$.hitches') AS double)   AS hitches,
         CAST(json_extract_scalar(props, '$.cpu_pct') AS double)   AS cpu_pct,
         CAST(json_extract_scalar(props, '$.mem_mb') AS double)    AS mem_mb,
         CAST(json_extract_scalar(props, '$.enemies') AS integer)  AS enemies,
         CAST(json_extract_scalar(props, '$.units') AS integer)    AS units,
         CAST(json_extract_scalar(props, '$.objects') AS integer)  AS objects,
         CAST(json_extract_scalar(props, '$.cpu_cores') AS integer) AS cores,
         CAST(json_extract_scalar(props, '$.ram_gb') AS integer)   AS ram_gb
  FROM {db}.events_live
  WHERE event_name = 'perf_sample'
    AND app_version <> 'test' AND app_version NOT LIKE '%-ai-dev'
    AND event_time_utc >= current_timestamp - INTERVAL '{hours}' HOUR
)
"""

QUERIES = {
    # 전체 요약(빌드별)
    "overall": BASE + """
SELECT build, count(*) AS samples, count(DISTINCT installation_id) AS pcs,
       avg(fps_avg) AS fps_avg, approx_percentile(fps_1low, 0.1) AS fps_1low_p10,
       avg(cpu_pct) AS cpu_avg, max(cpu_pct) AS cpu_max,
       approx_percentile(mem_mb, 0.95) AS mem_p95, max(mem_mb) AS mem_max,
       sum(hitches) AS hitches
FROM s GROUP BY build""",
    # 화면 속 적 수 구간별: 적이 많아질수록 느려지는지
    "by_enemies": BASE + """
SELECT build, CASE WHEN enemies >= 40 THEN '40+'
                   ELSE CAST(enemies / 10 * 10 AS varchar) || '-' || CAST(enemies / 10 * 10 + 9 AS varchar) END AS bucket,
       count(*) AS samples, avg(fps_avg) AS fps_avg, avg(fps_1low) AS fps_1low,
       avg(frame_p95) AS frame_p95, avg(cpu_pct) AS cpu_avg, avg(objects) AS objects
FROM s GROUP BY 1, 2""",
    # PC 사양 구간별: 저사양에서 문제가 큰지
    "by_spec": BASE + """
SELECT build, CASE WHEN cores <= 4 THEN '4코어 이하' WHEN cores <= 8 THEN '5-8코어' ELSE '9코어 이상' END AS cpu,
       CASE WHEN ram_gb <= 8 THEN '8GB 이하' WHEN ram_gb <= 16 THEN '9-16GB' ELSE '17GB 이상' END AS ram,
       count(*) AS samples, count(DISTINCT installation_id) AS pcs,
       avg(fps_avg) AS fps_avg, avg(fps_1low) AS fps_1low, avg(cpu_pct) AS cpu_avg, avg(mem_mb) AS mem_avg
FROM s GROUP BY 1, 2, 3""",
}

P = "depengs_perf_"
G = {
    "overall": {k: Gauge(P + k, d, ["build"]) for k, d in [
        ("samples", "성능 샘플 수"), ("pcs", "PC 수"), ("fps_avg", "평균 FPS"),
        ("fps_1low_p10", "1% Low FPS의 하위 10%"), ("cpu_avg", "게임 CPU 사용률 평균(%)"),
        ("cpu_max", "게임 CPU 사용률 최대(%)"), ("mem_p95", "메모리 95% 값(MB)"),
        ("mem_max", "메모리 최대(MB)"), ("hitches", "50ms 넘게 멈칫한 프레임 수")]},
    "by_enemies": {k: Gauge(P + "enemies_" + k, d, ["build", "bucket"]) for k, d in [
        ("samples", "샘플 수"), ("fps_avg", "평균 FPS"), ("fps_1low", "1% Low FPS"),
        ("frame_p95", "프레임 시간 95%(ms)"), ("cpu_avg", "CPU 사용률(%)"), ("objects", "전체 개체 수")]},
    "by_spec": {k: Gauge(P + "spec_" + k, d, ["build", "cpu", "ram"]) for k, d in [
        ("samples", "샘플 수"), ("pcs", "PC 수"), ("fps_avg", "평균 FPS"), ("fps_1low", "1% Low FPS"),
        ("cpu_avg", "CPU 사용률(%)"), ("mem_avg", "메모리 평균(MB)")]},
}
LABELS = {"overall": ["build"], "by_enemies": ["build", "bucket"], "by_spec": ["build", "cpu", "ram"]}
LAST_OK = Gauge(P + "exporter_last_success_timestamp", "마지막 집계 성공 시각(unix)")
ERRORS = Gauge(P + "exporter_errors", "연속 실패 횟수")


def run_query(athena, sql, poll=1.0, timeout=120):
    qid = athena.start_query_execution(QueryString=sql, WorkGroup=WORKGROUP,
                                       QueryExecutionContext={"Database": DATABASE})["QueryExecutionId"]
    deadline = time.time() + timeout
    while True:
        state = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
        if state["State"] == "SUCCEEDED":
            break
        if state["State"] in ("FAILED", "CANCELLED") or time.time() > deadline:
            raise RuntimeError(f"Athena {state['State']}: {state.get('StateChangeReason', 'timeout')}")
        time.sleep(poll)
    rows = []
    for page in athena.get_paginator("get_query_results").paginate(QueryExecutionId=qid):
        rows += [[c.get("VarCharValue") for c in r["Data"]] for r in page["ResultSet"]["Rows"]]
    header, body = rows[0], rows[1:]
    return [dict(zip(header, r)) for r in body]


def apply(name, rows):
    """쿼리 결과를 Gauge에 반영. 이번에 없는 구간은 지운다(clear)."""
    for gauge in G[name].values():
        gauge.clear()
    for row in rows:
        labels = [row[l] or "unknown" for l in LABELS[name]]
        for key, gauge in G[name].items():
            if row.get(key) is not None:
                gauge.labels(*labels).set(float(row[key]))


def refresh(athena):
    for name, sql in QUERIES.items():
        apply(name, run_query(athena, sql.format(db=DATABASE, hours=WINDOW_HOURS)))


def loop(athena):
    errors = 0
    while True:
        try:
            refresh(athena)
            errors = 0
            LAST_OK.set(time.time())
        except Exception as exc:  # 다음 주기에 다시 시도, 이전 값은 유지
            errors += 1
            print(f"refresh failed ({errors}): {exc}", flush=True)
        ERRORS.set(errors)
        time.sleep(REFRESH_SEC)


def main():
    athena = boto3.client("athena")
    start_http_server(PORT)
    print(f"exporter on :{PORT} workgroup={WORKGROUP} window={WINDOW_HOURS}h", flush=True)
    threading.Thread(target=loop, args=(athena,), daemon=True).start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
