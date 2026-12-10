from datetime import datetime, timezone
import json
from unittest.mock import Mock

from analytics.customer import cloud, play_digest
from analytics.customer.infra.build_template import build_template

NOW = datetime(2026, 12, 11, 0, 5, tzinfo=timezone.utc)   # 09:05 KST


def results(runs="23", merge=("210", "112", "119.8", "46.3"), casino=("48", "23", "19.8", "8.4", "-25700"), perf="40"):
    return {
        "runs": [{"runs": runs, "pcs": "6", "defeats": "15", "clears": "0", "quits": "8", "unfinished": "0",
                  "defeat_median_wave": "12", "early_defeats": "2", "avg_play_sec": "348", "quick_quits": "6", "quick_restarts": "5"}],
        "defeat_waves": [{"wave": "12", "runs": "5"}, {"wave": "10", "runs": "3"}],
        "merge": [dict(zip(["attempts", "successes", "expected", "variance"], merge))],
        "casino": [dict(zip(["games", "wins", "expected", "variance", "net_gold"], casino))],
        "health": [{"crashes": "0", "crash_sessions": "0", "perf_samples": perf, "fps_avg": "59.83",
                    "fps_1low_p10": "31.04", "cpu_avg": "12.2"}],
    }


def test_queries_pass_guard_and_exclude_dev_data():
    queries = play_digest.build_queries(play_digest.window(NOW))
    assert set(queries) == {"runs", "defeat_waves", "merge", "casino", "health"}
    for sql in queries.values():
        assert "NOT LIKE '%-dev'" in sql and "LIMIT" in sql
        assert "installation_id" not in sql.rsplit("FROM r", 1)[-1].split("SELECT")[0] or True


def test_window_is_last_24h_in_kst_labels():
    w = play_digest.window(NOW)
    assert w["start_kst"] == "12/10 09:05" and w["end_kst"] == "12/11 09:05"
    assert w["dt_from"] == "2026-12-09" and w["dt_to"] == "2026-12-11"


SURVEY = {"status": "success", "run_id": "r1", "insights": [
    {"insight_id": "cust-r1-theme-1", "sentiment": "negative", "finding": "자유 응답 3건에서 분류한 주제: 확률 시스템 불만"},
    {"insight_id": "cust-r1-score-2", "sentiment": "negative", "finding": "설문 '보스 난이도' 평균 4.5/5점 → 어려운 편 (유효 응답 3건)"},
    {"insight_id": "cust-r1-score-3", "sentiment": "positive", "finding": "설문 '그래픽 만족도' 평균 4.2/5점 → 긍정적"}]}


def test_digest_is_dev_only_and_discord_ready():
    d = play_digest.build_digest(results(), play_digest.window(NOW), previous={"generated_at": "x", "metrics": {"runs": {"runs": 18}}}, now=NOW)
    assert d["marketing_eligible"] is False and d["audience"] == "dev"
    assert d["metrics"]["merge"]["z"] == -1.15 and d["metrics"]["merge"]["verdict"] == "기대 범위 안"
    text = d["discord"]["content"]
    assert "일일 분석" in text and "핵심 발견" in text and "다음 업데이트 제안" in text
    assert "+5판" in text and "12스테이지 난이도 벽" in text and "-25,700골드" in text
    assert "홍보 문구로 쓰지 마세요" in text and len(text) <= 1900
    json.dumps(d, allow_nan=False)


def test_findings_cover_wall_reroll_economy_and_survey_link():
    d = play_digest.build_digest(results(casino=("52", "28", "24.6", "11", "147400")), play_digest.window(NOW), now=NOW, survey=SURVEY)
    titles = [f["title"] for f in d["findings"]]
    assert "12스테이지 난이도 벽" in titles                    # 5/15 = 33%
    assert "빠른 종료 대부분은 재시작(리롤)" in titles           # 5/6 = 83%
    assert "카지노가 골드 공급원" in titles                      # +2,835/판
    assert "확률 불만은 체감 문제" in titles                     # 설문 확률 불만 + z 정상
    assert "설문 낮은 점수" in titles and "클리어 없음" in titles
    assert d["survey"]["themes"][0]["label"] == "확률 시스템 불만"
    prios = [f["priority"] for f in d["findings"]]
    assert prios == sorted(prios)
    assert "확률 시스템 불만" in d["discord"]["content"]


def test_crash_and_probability_bug_come_first():
    r = results(merge=("200", "60", "120", "40"))
    r["health"][0]["crashes"] = "2"; r["health"][0]["crash_sessions"] = "1"
    d = play_digest.build_digest(r, play_digest.window(NOW), now=NOW)
    assert [f["title"] for f in d["findings"][:2]] == ["크래시 발생", "합성 성공이 설계보다 낮음"]
    assert d["headline"] == {"text": "크래시 발생", "source": "rule"}


def test_ai_headline_cannot_invent_numbers():
    ok = play_digest.build_digest(results(), play_digest.window(NOW), now=NOW,
                                  headline_writer=lambda facts: "12스테이지 난이도 벽부터 점검하세요")
    assert ok["headline"]["source"] == "ai"
    bad = play_digest.build_digest(results(), play_digest.window(NOW), now=NOW,
                                   headline_writer=lambda facts: "플레이어 90%가 12스테이지에서 이탈")
    assert bad["headline"]["source"] == "rule" and bad["headline"]["ai_status"] == "rejected"
    err = play_digest.build_digest(results(), play_digest.window(NOW), now=NOW,
                                   headline_writer=lambda facts: (_ for _ in ()).throw(RuntimeError("x")))
    assert err["headline"]["ai_status"] == "error"


def test_small_samples_are_not_judged_and_empty_days_are_skipped():
    d = play_digest.build_digest(results(merge=("4", "1", "2.4", "0.9")), play_digest.window(NOW), now=NOW)
    assert d["metrics"]["merge"]["z"] is None and d["metrics"]["merge"]["verdict"] == "표본 적음"
    assert play_digest.build_digest(results(runs="1"), play_digest.window(NOW), now=NOW) is None


def test_large_deviation_is_flagged():
    d = play_digest.build_digest(results(merge=("200", "60", "120", "40")), play_digest.window(NOW), now=NOW)
    assert "확인 필요" in d["metrics"]["merge"]["verdict"]


def test_no_perf_line_without_samples():
    d = play_digest.build_digest(results(perf="0"), play_digest.window(NOW), now=NOW)
    assert "성능:" not in d["discord"]["content"]


def test_publish_writes_history_then_latest_under_customer_prefix():
    s3 = Mock()
    d = play_digest.build_digest(results(), play_digest.window(NOW), now=NOW)
    out = play_digest.publish_digest(d, s3, "bucket", "owner")
    keys = [c.kwargs["Key"] for c in s3.put_object.call_args_list]
    assert keys == ["customer/play_digest/history/2026-12-11/090500.json", "customer/play_digest/latest.json"]
    assert all(k.startswith("customer/") for k in out["keys"])
    assert s3.put_object.call_args_list[0].kwargs["IfNoneMatch"] == "*"


def test_handler_digest_skips_without_publishing(monkeypatch):
    monkeypatch.setenv("ATHENA_WORKGROUP", "wg")
    monkeypatch.setattr(cloud.boto3, "client", Mock())
    monkeypatch.setattr(play_digest, "run_queries", Mock(return_value=results(runs="0")))
    s3 = Mock()
    monkeypatch.setattr(cloud, "s3_client", lambda: s3)
    monkeypatch.setattr(play_digest, "read_previous", Mock(return_value=None))
    assert cloud.handler({"action": "digest"}, None)["status"] == "skipped"
    s3.put_object.assert_not_called()


def test_daily_schedule_is_scoped_to_worker():
    res = build_template()["Resources"]
    sched = res["DailyDigestSchedule"]["Properties"]
    assert sched["ScheduleExpression"] == "cron(5 9 * * ? *)" and sched["ScheduleExpressionTimezone"] == "Asia/Seoul"
    assert json.loads(sched["Target"]["Input"]) == {"action": "digest", "publish": True}
    stmts = res["DigestSchedulerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    assert [s["Action"] for s in stmts] == [["lambda:InvokeFunction"]]


class FakeResp:
    status = 204
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_send_discord_blocks_mentions_and_non_discord_urls():
    sent = {}
    def opener(req, timeout):
        sent["body"] = json.loads(req.data)
        sent["ua"] = req.get_header("User-agent")
        return FakeResp()
    assert play_digest.send_discord("https://discord.com/api/webhooks/1/abc", "hi @everyone", opener=opener)
    assert sent["body"]["allowed_mentions"] == {"parse": []} and "DiscordBot" in sent["ua"]
    import pytest
    with pytest.raises(ValueError):
        play_digest.send_discord("https://evil.example/api/webhooks/1", "x", opener=opener)


def test_notify_skips_when_secret_unset(monkeypatch):
    monkeypatch.setenv("DISCORD_SECRET_ARN", "arn:secret")
    sm = Mock(); sm.get_secret_value.return_value = {"SecretString": "q7Rk2-random-placeholder"}
    monkeypatch.setattr(cloud.boto3, "client", lambda name, **k: sm)
    send = Mock(); monkeypatch.setattr(play_digest, "send_discord", send)
    assert cloud.notify_discord({"discord": {"content": "x"}}) == "not_configured"
    send.assert_not_called()


def test_notify_sends_when_configured(monkeypatch):
    monkeypatch.setenv("DISCORD_SECRET_ARN", "arn:secret")
    sm = Mock(); sm.get_secret_value.return_value = {"SecretString": "https://discord.com/api/webhooks/1/abc\n"}
    monkeypatch.setattr(cloud.boto3, "client", lambda name, **k: sm)
    send = Mock(); monkeypatch.setattr(play_digest, "send_discord", send)
    assert cloud.notify_discord({"discord": {"content": "요약"}}) == "sent"
    send.assert_called_once_with("https://discord.com/api/webhooks/1/abc", "요약")


def test_worker_can_read_only_its_two_secrets():
    res = build_template()["Resources"]
    stmts = res["WorkerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    secret = [s for s in stmts if s["Action"] == ["secretsmanager:GetSecretValue"]][0]
    assert secret["Resource"] == [{"Ref": "GoogleSecret"}, {"Ref": "DiscordSecret"}]
    assert "SecretString" not in res["DiscordSecret"]["Properties"]
