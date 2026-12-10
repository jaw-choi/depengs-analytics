"""Bounded, read-only Athena aggregations for the Customer pipeline."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import re

from analytics.mcp.sql_guard import check

KST = timezone(timedelta(hours=9))
QUERY_NAMES = {"coverage", "versions", "event_counts", "outcomes", "waves", "features", "languages", "tutorial"}


def analysis_scope(start_date, end_date, *, game_id="penguin_defense", now=None):
    if not re.fullmatch(r"[a-z0-9_]+", game_id):
        raise ValueError("invalid game ID")
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("collection clock must have a timezone")
    today = now.astimezone(KST).date()
    if start > end or end > today or (end - start).days > 30:
        raise ValueError("use an inclusive KST date range of at most 31 days, ending no later than today")
    lower = datetime.combine(start, time.min, KST).astimezone(timezone.utc)
    upper = min(datetime.combine(end + timedelta(days=1), time.min, KST).astimezone(timezone.utc), now)
    return {"game_id": game_id, "start_date": start.isoformat(), "end_date": end.isoformat(),
            "start_utc": lower.isoformat(), "end_utc_exclusive": upper.isoformat(),
            "as_of": now.isoformat(), "timezone": "Asia/Seoul",
            "arrival_partition_start": (start - timedelta(days=1)).isoformat(),
            "arrival_partition_end": today.isoformat()}


def build_queries(scope):
    # Scope is rebuilt to validate all caller-provided values before interpolation.
    verified = analysis_scope(scope["start_date"], scope["end_date"], game_id=scope["game_id"],
                              now=datetime.fromisoformat(scope["as_of"]))
    if scope != verified:
        raise ValueError("scope does not match validated dates")
    lower = datetime.fromisoformat(scope["start_utc"]).strftime("%Y-%m-%d %H:%M:%S.%f")
    upper = datetime.fromisoformat(scope["end_utc_exclusive"]).strftime("%Y-%m-%d %H:%M:%S.%f")
    base = f"""WITH e AS (
      SELECT * FROM game_analytics.events_live
      WHERE game_id = '{scope['game_id']}'
        AND dt BETWEEN '{scope['arrival_partition_start']}' AND '{scope['arrival_partition_end']}'
        AND event_time_utc >= TIMESTAMP '{lower}' AND event_time_utc < TIMESTAMP '{upper}'
        AND app_version <> 'test' AND app_version NOT LIKE '%-dev'
    )"""
    runs = base + """, starts AS (
      SELECT run_id, max_by(props, event_time_utc) AS start_props FROM e
      WHERE event_name = 'run_start' AND run_id IS NOT NULL GROUP BY run_id
    ), ends AS (
      SELECT run_id, max_by(props, event_time_utc) AS end_props FROM e
      WHERE event_name = 'run_summary' AND run_id IS NOT NULL GROUP BY run_id
    ), r AS (
      SELECT s.run_id, coalesce(json_extract_scalar(start_props, '$.mode_name'), 'unknown') AS mode,
        end_props,
        json_extract_scalar(end_props, '$.result') AS result,
        try_cast(json_extract_scalar(end_props, '$.play_sec') AS double) AS play_sec,
        try_cast(json_extract_scalar(end_props, '$.wave') AS integer) AS wave
      FROM starts s LEFT JOIN ends x ON s.run_id = x.run_id
    )"""
    definitions = {
        "coverage": base + """ SELECT count(*) AS events, count(DISTINCT installation_id) AS installations,
          count(DISTINCT session_id) AS sessions,
          count(DISTINCT CASE WHEN event_name='run_start' THEN run_id END) AS runs_started,
          count(DISTINCT CASE WHEN event_name='run_summary' THEN run_id END) AS summary_run_ids,
          count_if(event_name='crash') AS crash_events,
          count(DISTINCT CASE WHEN event_name='crash' THEN session_id END) AS crash_sessions
          FROM e""",
        "versions": base + " SELECT app_version, count(*) AS events FROM e GROUP BY app_version",
        "event_counts": base + " SELECT event_name, count(*) AS events FROM e GROUP BY event_name",
        "outcomes": runs + """ SELECT mode, coalesce(result,'unknown') AS result, count(*) AS runs,
          count_if(end_props IS NOT NULL) AS summaries,
          count_if(play_sec >= 0) AS valid_playtimes,
          avg(CASE WHEN play_sec >= 0 THEN play_sec END) AS avg_play_sec,
          approx_percentile(CASE WHEN play_sec >= 0 THEN play_sec END, 0.5) AS median_play_sec
          FROM r GROUP BY mode, coalesce(result,'unknown')""",
        "waves": runs + " SELECT mode, result, wave, count(*) AS runs FROM r WHERE end_props IS NOT NULL GROUP BY mode,result,wave",
        "features": runs + """ SELECT count_if(end_props IS NOT NULL) AS summary_runs,
          sum(try_cast(json_extract_scalar(end_props,'$.merge_try') AS bigint)) AS merge_attempts,
          sum(try_cast(json_extract_scalar(end_props,'$.merge_ok') AS bigint)) AS merge_successes,
          sum(try_cast(json_extract_scalar(end_props,'$.upgrades') AS bigint)) AS upgrades,
          sum(try_cast(json_extract_scalar(end_props,'$.sells') AS bigint)) AS sells,
          sum(try_cast(json_extract_scalar(end_props,'$.casino_enter') AS bigint)) AS casino_entries,
          sum(try_cast(json_extract_scalar(end_props,'$.gold_casino') AS bigint)) AS casino_gold,
          count_if(try_cast(json_extract_scalar(end_props,'$.merge_try') AS bigint) IS NOT NULL) AS merge_observed_runs,
          count_if(try_cast(json_extract_scalar(end_props,'$.upgrades') AS bigint) IS NOT NULL) AS upgrades_observed_runs,
          count_if(try_cast(json_extract_scalar(end_props,'$.sells') AS bigint) IS NOT NULL) AS sells_observed_runs,
          count_if(try_cast(json_extract_scalar(end_props,'$.casino_enter') AS bigint) IS NOT NULL) AS casino_observed_runs
          FROM r""",
        "languages": base + """ SELECT cast(value AS varchar) AS lang, count(DISTINCT session_id) AS sessions
          FROM e WHERE event_name='session_info'
          AND coalesce(json_extract_scalar(props,'$.trigger'),'start')='start' GROUP BY value""",
        "tutorial": base + """ SELECT event_name, value AS step, count(*) AS events FROM e
          WHERE event_name IN ('tutorial_step','tutorial_skip','tutorial_complete') GROUP BY event_name,value""",
    }
    return [{"name": name, "sql": check(sql, 1001)} for name, sql in definitions.items()]


INTEGER_COLUMNS = {"events", "installations", "sessions", "runs_started", "summary_run_ids", "crash_events",
                   "crash_sessions", "runs", "summaries", "valid_playtimes", "wave", "summary_runs", "merge_attempts",
                   "merge_successes", "upgrades", "sells", "casino_entries", "casino_gold", "merge_observed_runs",
                   "upgrades_observed_runs", "sells_observed_runs", "casino_observed_runs", "step"}


def result_rows(columns, rows):
    result = []
    for row in rows:
        value = dict(zip(columns, row))
        for key, item in value.items():
            if item is not None and key in INTEGER_COLUMNS:
                value[key] = int(item)
            elif item is not None and key in {"avg_play_sec", "median_play_sec"}:
                value[key] = float(item)
        result.append(value)
    return result


def read_query_result(client, query_id):
    status = client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
    if status["Status"]["State"] != "SUCCEEDED":
        raise ValueError("Athena query has not succeeded")
    columns, rows = None, []
    for page in client.get_paginator("get_query_results").paginate(QueryExecutionId=query_id):
        rs = page["ResultSet"]
        data = rs["Rows"]
        if columns is None:
            columns = [c["Name"] for c in rs["ResultSetMetadata"]["ColumnInfo"]]
            data = data[1:]
        for row in data:
            rows.append([v.get("VarCharValue") for v in row["Data"]])
            if len(rows) > 1000:
                raise ValueError("Athena aggregation exceeded row limit; refusing truncated metrics")
    return {"rows": result_rows(columns or [], rows), "query_execution_id": query_id,
            "bytes_scanned": status.get("Statistics", {}).get("DataScannedInBytes", 0)}


def assemble_telemetry(results):
    if set(results) != QUERY_NAMES:
        raise ValueError("incomplete telemetry query set")
    coverage = results["coverage"]["rows"][0]
    outcomes = results["outcomes"]["rows"]
    completed = sum(row["summaries"] for row in outcomes)
    if sum(row["runs"] for row in outcomes) != coverage["runs_started"]:
        raise ValueError("run cohort totals do not match coverage")
    return {"coverage": {**coverage, "runs_with_summary": completed,
                          "runs_without_summary": coverage["runs_started"] - completed,
                          "summary_without_start_count": coverage["summary_run_ids"] - completed},
            "versions": results["versions"]["rows"], "outcomes": outcomes,
            "waves": results["waves"]["rows"], "features": results["features"]["rows"][0],
            "event_counts": results["event_counts"]["rows"], "languages": results["languages"]["rows"],
            "tutorial": results["tutorial"]["rows"],
            "queries": [{"name": name, "query_execution_id": value["query_execution_id"],
                         "bytes_scanned": value.get("bytes_scanned", 0)} for name, value in results.items()]}
