"""개발팀용 하루 요약(play_digest): 최근 24시간 플레이 집계 → 공유 버킷 customer/play_digest/.

- 마케팅 홍보용이 아니다(marketing_eligible=false).
- 개발 에이전트: 요약을 S3에 남기고, 디스코드 웹훅(Secrets Manager에만 보관)으로 직접 보낸다.
- 판이 MIN_RUNS 미만이면 아무것도 올리지 않는다.
- 원본 행·PC ID는 내보내지 않는다. 집계 수치만.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import time
import urllib.request

from analytics.mcp.sql_guard import check

KST = timezone(timedelta(hours=9))
MIN_RUNS = 2
PREFIX = "customer/play_digest"
Z_LIMIT = 2.0          # |z| < 2 이면 "기대 범위 안"
MIN_TRIALS = 10        # 이보다 적으면 확률 판단 안 함


def window(now=None, hours=24):
    end = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    start = end - timedelta(hours=hours)
    return {"start_utc": start.isoformat(), "end_utc": end.isoformat(),
            "start_kst": start.astimezone(KST).strftime("%m/%d %H:%M"),
            "end_kst": end.astimezone(KST).strftime("%m/%d %H:%M"),
            "dt_from": (start.astimezone(KST).date() - timedelta(days=1)).isoformat(),
            "dt_to": end.astimezone(KST).date().isoformat()}


def build_queries(w):
    lo = datetime.fromisoformat(w["start_utc"]).strftime("%Y-%m-%d %H:%M:%S")
    hi = datetime.fromisoformat(w["end_utc"]).strftime("%Y-%m-%d %H:%M:%S")
    base = f"""WITH e AS (
      SELECT * FROM game_analytics.events_live
      WHERE game_id = 'penguin_defense'
        AND dt BETWEEN '{w['dt_from']}' AND '{w['dt_to']}'
        AND event_time_utc >= TIMESTAMP '{lo}' AND event_time_utc < TIMESTAMP '{hi}'
        AND app_version <> 'test' AND app_version NOT LIKE '%-dev'
    )"""
    runs = base + """, starts AS (
      SELECT run_id, installation_id, min(event_time_utc) AS t FROM e
      WHERE event_name = 'run_start' AND run_id IS NOT NULL GROUP BY run_id, installation_id
    ), ends AS (
      SELECT run_id, max_by(props, event_time_utc) AS p, max(event_time_utc) AS t_end FROM e
      WHERE event_name = 'run_summary' AND run_id IS NOT NULL GROUP BY run_id
    ), r AS (
      SELECT s.run_id, s.installation_id, s.t, x.t_end,
             json_extract_scalar(x.p, '$.result') AS result,
             try_cast(json_extract_scalar(x.p, '$.wave') AS integer) AS wave,
             try_cast(json_extract_scalar(x.p, '$.play_sec') AS double) AS play_sec
      FROM starts s LEFT JOIN ends x ON s.run_id = x.run_id
    ), quick AS (
      SELECT r.run_id, count(n.run_id) > 0 AS restarted
      FROM r LEFT JOIN starts n ON n.installation_id = r.installation_id
        AND n.t > r.t_end AND n.t <= r.t_end + INTERVAL '5' MINUTE
      WHERE r.result = 'quit' AND r.play_sec < 60 GROUP BY r.run_id
    )"""
    sql = {
        "runs": runs + """ SELECT count(*) AS runs, count(DISTINCT installation_id) AS pcs,
          count_if(result = 'defeat') AS defeats, count_if(result = 'clear') AS clears,
          count_if(result = 'quit') AS quits, count_if(result IS NULL) AS unfinished,
          approx_percentile(CASE WHEN result = 'defeat' THEN wave END, 0.5) AS defeat_median_wave,
          avg(CASE WHEN play_sec >= 0 THEN play_sec END) AS avg_play_sec,
          (SELECT count(*) FROM quick) AS quick_quits,
          (SELECT count_if(restarted) FROM quick) AS quick_restarts
          FROM r""",
        "defeat_waves": runs + """ SELECT wave, count(*) AS runs FROM r
          WHERE result = 'defeat' AND wave IS NOT NULL GROUP BY wave ORDER BY runs DESC, wave LIMIT 3""",
        "merge": base + """ SELECT count(*) AS attempts,
          count_if(try_cast(json_extract_scalar(props, '$.result_rank') AS integer) > 0) AS successes,
          sum(1 - f / 100) AS expected, sum((1 - f / 100) * (f / 100)) AS variance
          FROM (SELECT props, least(greatest(coalesce(try_cast(json_extract_scalar(props, '$.fail_chance') AS double), 0), 0), 100) AS f
                FROM e WHERE event_name = 'merge_result')""",
        "casino": base + """ SELECT count(*) AS games, count_if(win) AS wins, sum(p) AS expected,
          sum(p * (1 - p)) AS variance, sum(net) AS net_gold
          FROM (SELECT json_extract_scalar(props, '$.win') = 'true' AS win,
                       least(greatest(4.0 * (coalesce(try_cast(json_extract_scalar(props, '$.distance') AS double), 1) - 1) / 50, 0), 1) AS p,
                       coalesce(try_cast(json_extract_scalar(props, '$.net') AS bigint), 0) AS net
                FROM e WHERE event_name = 'casino_result')""",
        "health": base + """ SELECT count_if(event_name = 'crash') AS crashes,
          count(DISTINCT CASE WHEN event_name = 'crash' THEN session_id END) AS crash_sessions,
          count_if(event_name = 'perf_sample') AS perf_samples,
          avg(CASE WHEN event_name = 'perf_sample' THEN try_cast(json_extract_scalar(props, '$.fps_avg') AS double) END) AS fps_avg,
          approx_percentile(CASE WHEN event_name = 'perf_sample' THEN try_cast(json_extract_scalar(props, '$.fps_1low') AS double) END, 0.1) AS fps_1low_p10,
          avg(CASE WHEN event_name = 'perf_sample' THEN try_cast(json_extract_scalar(props, '$.cpu_pct') AS double) END) AS cpu_avg
          FROM e""",
    }
    return {name: check(query, 50) for name, query in sql.items()}


def run_queries(athena, workgroup, queries, *, poll=1.5, timeout=200):
    ids = {name: athena.start_query_execution(QueryString=q, WorkGroup=workgroup,
                QueryExecutionContext={"Database": "game_analytics"})["QueryExecutionId"]
           for name, q in queries.items()}
    deadline, pending = time.time() + timeout, set(ids)
    while pending:
        for name in list(pending):
            state = athena.get_query_execution(QueryExecutionId=ids[name])["QueryExecution"]["Status"]["State"]
            if state == "SUCCEEDED":
                pending.discard(name)
            elif state in ("FAILED", "CANCELLED"):
                raise RuntimeError(f"digest query {name} {state}")
        if pending:
            if time.time() > deadline:
                raise TimeoutError("digest queries timed out")
            time.sleep(poll)
    results = {}
    for name, qid in ids.items():
        rows, columns = [], None
        for page in athena.get_paginator("get_query_results").paginate(QueryExecutionId=qid):
            data = page["ResultSet"]["Rows"]
            if columns is None:
                columns = [c.get("VarCharValue") for c in data[0]["Data"]]
                data = data[1:]
            rows += [dict(zip(columns, [c.get("VarCharValue") for c in r["Data"]])) for r in data]
        results[name] = rows
    return results


def _num(value, cast=float):
    if value in (None, "", "NaN"):
        return None
    return cast(float(value)) if cast is int else cast(value)


def _z(actual, expected, variance):
    if expected is None or not variance:
        return None
    return round((actual - expected) / math.sqrt(variance), 2)


def _chance(label, trials, hits, expected, variance):
    if trials < MIN_TRIALS:
        return {"trials": trials, "hits": hits, "expected": expected, "z": None, "verdict": "표본 적음"}
    z = _z(hits, expected, variance)
    verdict = "기대 범위 안" if z is not None and abs(z) < Z_LIMIT else "기대와 차이 큼, 확인 필요"
    return {"trials": trials, "hits": hits, "expected": round(expected, 1), "z": z, "verdict": verdict}


def build_digest(results, w, *, previous=None, now=None):
    """순수 함수: 쿼리 결과 → 요약 JSON. 판이 MIN_RUNS 미만이면 None."""
    r = results["runs"][0]
    runs = _num(r["runs"], int) or 0
    if runs < MIN_RUNS:
        return None
    m, c, h = results["merge"][0], results["casino"][0], results["health"][0]
    quick = _num(r["quick_quits"], int) or 0
    metrics = {
        "runs": {"runs": runs, "pcs": _num(r["pcs"], int), "defeats": _num(r["defeats"], int),
                 "clears": _num(r["clears"], int), "quits": _num(r["quits"], int),
                 "unfinished": _num(r["unfinished"], int),
                 "defeat_median_wave": _num(r["defeat_median_wave"], int),
                 "avg_play_min": round((_num(r["avg_play_sec"]) or 0) / 60, 1),
                 "quick_quits": quick, "quick_restarts": _num(r["quick_restarts"], int) or 0},
        "defeat_top_waves": [{"wave": _num(x["wave"], int), "runs": _num(x["runs"], int)} for x in results["defeat_waves"]],
        "merge": _chance("merge", _num(m["attempts"], int) or 0, _num(m["successes"], int) or 0,
                         _num(m["expected"]) or 0.0, _num(m["variance"]) or 0.0),
        "casino": {**_chance("casino", _num(c["games"], int) or 0, _num(c["wins"], int) or 0,
                             _num(c["expected"]) or 0.0, _num(c["variance"]) or 0.0),
                   "net_gold": _num(c["net_gold"], int) or 0},
        "health": {"crashes": _num(h["crashes"], int) or 0, "crash_sessions": _num(h["crash_sessions"], int) or 0,
                   "perf_samples": _num(h["perf_samples"], int) or 0,
                   "fps_avg": None if _num(h["fps_avg"]) is None else round(_num(h["fps_avg"]), 1),
                   "fps_1low_p10": None if _num(h["fps_1low_p10"]) is None else round(_num(h["fps_1low_p10"]), 1),
                   "cpu_avg": None if _num(h["cpu_avg"]) is None else round(_num(h["cpu_avg"]), 1)},
    }
    prev_runs = (previous or {}).get("metrics", {}).get("runs", {}).get("runs")
    digest = {"schema_version": "1.0", "kind": "play_digest", "audience": "dev",
              "marketing_eligible": False,
              "generated_at": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
              "window": {k: w[k] for k in ("start_utc", "end_utc", "start_kst", "end_kst")},
              "metrics": metrics,
              "previous": {"generated_at": previous.get("generated_at"), "runs": prev_runs} if previous else None}
    digest["discord"] = {"content": discord_text(digest)}
    return digest


def discord_text(d):
    m, w = d["metrics"], d["window"]
    r = m["runs"]
    delta = ""
    if d["previous"] and d["previous"].get("runs") is not None:
        diff = r["runs"] - d["previous"]["runs"]
        delta = f" (지난 요약 대비 {diff:+d}판)"
    lines = [f"**[Depengs 개발팀 플레이 요약]** {w['start_kst']} ~ {w['end_kst']} KST",
             f"판 {r['runs']} · PC {r['pcs']} · 패배 {r['defeats']} · 클리어 {r['clears']} · 그만두기 {r['quits']}{delta}"]
    if r["defeat_median_wave"] is not None:
        top = ", ".join(f"{x['wave']}스테이지({x['runs']})" for x in m["defeat_top_waves"])
        lines.append(f"패배 스테이지 중앙값 {r['defeat_median_wave']} · 많이 진 곳: {top}")
    lines.append(f"평균 플레이 {r['avg_play_min']}분")
    if r["quick_quits"]:
        lines.append(f"1분 안에 그만둔 판 {r['quick_quits']} 중 {r['quick_restarts']}판은 5분 안에 다시 시작(재시작, 이탈 아님)")
    for key, name in (("merge", "합성 성공"), ("casino", "카지노 승")):
        x = m[key]
        if x["trials"]:
            text = f"{name} {x['hits']}/{x['trials']}"
            if x["z"] is not None:
                text += f" (기대 {x['expected']}, z={x['z']:+.2f}, {x['verdict']})"
            else:
                text += f" ({x['verdict']})"
            if key == "casino":
                text += f" · 순손익 {x['net_gold']:+,}골드"
            lines.append(text)
    hlt = m["health"]
    if hlt["perf_samples"]:
        lines.append(f"성능: 평균 {hlt['fps_avg']}fps · 1% Low 하위10% {hlt['fps_1low_p10']}fps · 게임 CPU {hlt['cpu_avg']}%")
    lines.append(f"크래시 {hlt['crashes']}건" + (f" (세션 {hlt['crash_sessions']}개)" if hlt["crashes"] else ""))
    lines.append("_사내 개발용 수치입니다. 홍보 문구로 쓰지 마세요._")
    return "\n".join(lines)[:1900]


def publish_digest(digest, s3, bucket, owner):
    body = (json.dumps(digest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    stamp = datetime.fromisoformat(digest["generated_at"]).astimezone(KST)
    history = f"{PREFIX}/history/{stamp:%Y-%m-%d}/{stamp:%H%M%S}.json"
    common = {"Bucket": bucket, "ExpectedBucketOwner": owner, "Body": body,
              "ContentType": "application/json; charset=utf-8"}
    s3.put_object(Key=history, IfNoneMatch="*", **common)
    s3.put_object(Key=f"{PREFIX}/latest.json", **common)
    return {"bucket": bucket, "keys": [history, f"{PREFIX}/latest.json"]}


def read_previous(s3, bucket, owner):
    try:
        obj = s3.get_object(Bucket=bucket, Key=f"{PREFIX}/latest.json", ExpectedBucketOwner=owner)
        return json.loads(obj["Body"].read())
    except Exception:
        return None


def send_discord(webhook_url, content, *, opener=urllib.request.urlopen):
    """디스코드 웹훅 전송. 멘션(@everyone 등)은 막는다. 웹훅 URL·응답 본문은 로그에 남기지 않는다."""
    if not webhook_url.startswith("https://discord.com/api/webhooks/") and \
       not webhook_url.startswith("https://discordapp.com/api/webhooks/"):
        raise ValueError("not a Discord webhook URL")
    body = json.dumps({"content": content[:1900], "allowed_mentions": {"parse": []}}).encode("utf-8")
    req = urllib.request.Request(webhook_url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "DiscordBot (depengs-dev-agent, 1.0)"})
    with opener(req, timeout=10) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"discord status {resp.status}")
    return True
