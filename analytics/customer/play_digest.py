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
          count_if(result = 'defeat' AND wave <= 5) AS early_defeats,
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


def build_digest(results, w, *, previous=None, now=None, survey=None, headline_writer=None):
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
                 "early_defeats": _num(r.get("early_defeats"), int) or 0,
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
    digest["survey"] = survey_context(survey)
    digest["findings"] = analyze(metrics, digest["survey"], (previous or {}).get("metrics"))
    digest["headline"] = write_headline(digest["findings"], headline_writer)
    digest["discord"] = {"content": discord_text(digest)}
    return digest


def survey_context(report):
    """고객 에이전트 결과(customer/latest.json)에서 설문 주제·낮은 점수 항목만 뽑는다(원문 없음)."""
    if not report or report.get("status") != "success":
        return None
    themes, low = [], []
    for item in report.get("insights", []):
        finding = item.get("finding", "")
        if "-theme-" in item.get("insight_id", "") and "분류한 주제:" in finding:
            label = finding.split("분류한 주제:", 1)[1].split("(")[0].strip()
            themes.append({"label": label, "sentiment": item.get("sentiment")})
        elif item.get("sentiment") == "negative" and finding.startswith("설문"):
            low.append(finding.split("→")[0].strip())
    return {"run_id": report.get("run_id"), "themes": themes[:6], "low_scores": low[:3]}


def _pct(a, b):
    return round(100 * a / b) if b else 0


def analyze(m, survey, prev):
    """규칙 기반 해석: 각 발견 = (우선순위, 제목, 근거, 제안). 숫자는 모두 metrics에서 온다."""
    r, out = m["runs"], []
    def add(prio, title, detail, action):
        out.append({"priority": prio, "title": title, "detail": detail, "action": action})
    h = m["health"]
    if h["crashes"]:
        add(1, "크래시 발생", f"크래시 {h['crashes']}건(세션 {h['crash_sessions']}개)",
            "crash 이벤트의 위치(offset)로 원인부터 확인")
    mg = m["merge"]
    themes = " ".join(t["label"] for t in (survey or {}).get("themes", []))
    prob_complaint = "확률" in themes
    if mg["z"] is not None and mg["z"] <= -2:
        add(1, "합성 성공이 설계보다 낮음", f"성공 {mg['hits']}/{mg['trials']}, 기대 {mg['expected']}, z={mg['z']:+.2f}",
            "합성 확률 계산·적용 코드 점검(버그 가능성)")
    if h["fps_1low_p10"] is not None and h["fps_1low_p10"] < 30:
        add(2, "끊김 발생", f"1% Low 하위10% {h['fps_1low_p10']}fps",
            "Grafana 성능 대시보드에서 적 수 구간별 FPS로 원인 구간 확인")
    defeats = r["defeats"] or 0
    top = m["defeat_top_waves"][0] if m["defeat_top_waves"] else None
    if top and defeats >= 5 and _pct(top["runs"], defeats) >= 30:
        boss = " (보스 스테이지)" if top["wave"] % 10 == 0 else ""
        add(2, f"{top['wave']}스테이지 난이도 벽{boss}", f"패배 {top['runs']}/{defeats}판({_pct(top['runs'], defeats)}%)이 이 스테이지",
            f"{top['wave']}스테이지 적 체력·수·보상 타이밍 점검")
    if defeats >= 5 and _pct(r["early_defeats"], defeats) >= 40 and not (top and top["wave"] <= 5 and _pct(top["runs"], defeats) >= 30):
        add(2, "초반 패배가 많음", f"패배의 {_pct(r['early_defeats'], defeats)}%가 5스테이지 이하",
            "튜토리얼 이후 첫 5스테이지 난이도·초기 자원 점검")
    q, rs = r["quick_quits"], r["quick_restarts"]
    if q >= 5 and _pct(rs, q) >= 60:
        add(3, "빠른 종료 대부분은 재시작(리롤)", f"1분 안에 그만둔 {q}판 중 {rs}판({_pct(rs, q)}%)이 5분 안에 다시 시작",
            "판 안 '다시 시작' 버튼 추가 또는 초반 뽑기 운 편차 완화")
    elif q - rs >= 5 and _pct(q - rs, r["runs"]) >= 15:
        add(2, "초반 이탈 위험", f"1분 안에 그만두고 돌아오지 않은 판 {q - rs}개",
            "첫 1분 경험(튜토리얼·첫 웨이브) 점검")
    if mg["z"] is not None and abs(mg["z"]) < 2:
        if prob_complaint:
            add(3, "확률 불만은 체감 문제", f"설문에 확률 불만이 있지만 합성 성공 {mg['hits']}/{mg['trials']}(z={mg['z']:+.2f})는 설계 범위 안",
                "확률 표시와 실패 결과(티켓 반환 등) 피드백을 더 잘 보이게")
        else:
            add(4, "합성 확률은 설계대로", f"성공 {mg['hits']}/{mg['trials']}(z={mg['z']:+.2f})", "변경 불필요")
    cs = m["casino"]
    if cs["trials"] >= 10 and abs(cs["net_gold"]) >= 20000 and abs(cs["net_gold"]) / cs["trials"] >= 1000:
        per = round(cs["net_gold"] / cs["trials"])
        if cs["net_gold"] > 0:
            add(3, "카지노가 골드 공급원", f"카지노 {cs['trials']}판 순이익 {cs['net_gold']:+,}골드(판당 {per:+,})",
                "카지노 배당·베팅 한도가 경제를 흔드는지 점검")
        else:
            add(3, "카지노 손실이 큼", f"카지노 {cs['trials']}판 순손실 {cs['net_gold']:+,}골드(판당 {per:+,})",
                "좁은 간격 베팅에 승률 경고 표시")
    if r["clears"] == 0 and r["runs"] >= 20:
        add(4, "클리어 없음", f"{r['runs']}판 중 클리어 0", "후반 밸런스는 아직 데이터로 검증 불가(내부 테스트로 보완)")
    if prev and prev.get("runs", {}).get("defeat_median_wave") is not None and r["defeat_median_wave"] is not None:
        diff = r["defeat_median_wave"] - prev["runs"]["defeat_median_wave"]
        if abs(diff) >= 2:
            add(3, "패배 지점 변화", f"패배 스테이지 중앙값 {prev['runs']['defeat_median_wave']} → {r['defeat_median_wave']}",
                "직전 패치·버전 변경 영향인지 Grafana 버전 비교에서 확인")
    if survey and survey["low_scores"]:
        add(3, "설문 낮은 점수", ", ".join(survey["low_scores"][:2]), "해당 항목을 다음 업데이트 후보로 검토")
    out.sort(key=lambda f: f["priority"])
    return out


def _digits(text):
    import re
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def write_headline(findings, writer):
    """AI 한 줄 총평. 발견 목록에 없는 숫자가 나오면 버리고 규칙 결과로 대체."""
    fallback = findings[0]["title"] if findings else "특이 사항 없음"
    if not writer or not findings:
        return {"text": fallback, "source": "rule"}
    facts = "\n".join(f"- {f['title']}: {f['detail']} → {f['action']}" for f in findings[:6])
    try:
        text = (writer(facts) or "").strip().replace("\n", " ")[:200]
    except Exception:
        return {"text": fallback, "source": "rule", "ai_status": "error"}
    if not text or not _digits(text) <= _digits(facts):
        return {"text": fallback, "source": "rule", "ai_status": "rejected"}
    return {"text": text, "source": "ai"}


def bedrock_headline_writer(runtime, model_id):
    def write(facts):
        resp = runtime.converse(modelId=model_id, inferenceConfig={"maxTokens": 200, "temperature": 0.2},
            system=[{"text": "너는 게임 개발팀의 데이터 분석가다. 주어진 발견 목록만 근거로, 오늘 개발팀이 가장 먼저 볼 것을 "
                             "한국어 한 문장(80자 이내)으로 요약한다. 목록에 없는 숫자·사실·추측을 쓰지 않는다."}],
            messages=[{"role": "user", "content": [{"text": facts}]}])
        return resp["output"]["message"]["content"][0]["text"]
    return write


ICONS = {1: "🚨", 2: "⚠️", 3: "💡", 4: "ℹ️"}


def discord_text(d):
    m, w, r = d["metrics"], d["window"], d["metrics"]["runs"]
    lines = [f"**[Depengs 개발 에이전트 · 일일 분석]** {w['start_kst']} ~ {w['end_kst']} KST",
             f"> {d['headline']['text']}", "", "**핵심 발견**"]
    for i, f in enumerate(d["findings"][:5], 1):
        lines.append(f"{i}. {ICONS[f['priority']]} **{f['title']}**: {f['detail']}")
    if not d["findings"]:
        lines.append("- 특이 사항 없음")
    actions = [f["action"] for f in d["findings"] if f["priority"] <= 3 and f["action"] != "변경 불필요"][:3]
    if actions:
        lines += ["", "**다음 업데이트 제안**"] + [f"- {a}" for a in actions]
    if d.get("survey") and d["survey"]["themes"]:
        lines += ["", "**설문 주제(고객 에이전트)**: " + ", ".join(t["label"] for t in d["survey"]["themes"][:4])]
    delta = ""
    if d["previous"] and d["previous"].get("runs") is not None:
        delta = f"(지난 요약 대비 {r['runs'] - d['previous']['runs']:+d}판) "
    mg, cs, h = m["merge"], m["casino"], m["health"]
    stats = [f"판 {r['runs']} {delta}· PC {r['pcs']} · 패배 {r['defeats']} · 클리어 {r['clears']} · 그만두기 {r['quits']}",
             f"패배 중앙값 {r['defeat_median_wave']}스테이지 · 평균 {r['avg_play_min']}분 · 크래시 {h['crashes']}"]
    if mg["trials"]:
        stats.append(f"합성 {mg['hits']}/{mg['trials']}" + (f" (z={mg['z']:+.2f})" if mg["z"] is not None else ""))
    if cs["trials"]:
        stats[-1] += f" · 카지노 {cs['hits']}/{cs['trials']} {cs['net_gold']:+,}골드"
    if h["perf_samples"]:
        stats.append(f"성능 평균 {h['fps_avg']}fps · 1% Low {h['fps_1low_p10']}fps · CPU {h['cpu_avg']}%")
    lines += ["", "**지표**"] + [f"- {x}" for x in stats]
    lines.append("_사내 개발용 분석입니다. 홍보 문구로 쓰지 마세요._")
    text = "\n".join(lines)
    return text if len(text) <= 1900 else text[:1880] + "\n…(생략)"


def publish_digest(digest, s3, bucket, owner):
    body = (json.dumps(digest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    stamp = datetime.fromisoformat(digest["generated_at"]).astimezone(KST)
    history = f"{PREFIX}/history/{stamp:%Y-%m-%d}/{stamp:%H%M%S}.json"
    common = {"Bucket": bucket, "ExpectedBucketOwner": owner, "Body": body,
              "ContentType": "application/json; charset=utf-8"}
    s3.put_object(Key=history, IfNoneMatch="*", **common)
    s3.put_object(Key=f"{PREFIX}/latest.json", **common)
    return {"bucket": bucket, "keys": [history, f"{PREFIX}/latest.json"]}


def read_previous(s3, bucket, owner, key=f"{PREFIX}/latest.json"):
    try:
        obj = s3.get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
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
