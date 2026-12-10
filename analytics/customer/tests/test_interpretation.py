"""Interpretation rules: score meaning is decided by code, never by the model.

Regression source: AWS run 2026-12-09 (customer-20261209T080149Z). Correct numbers, wrong model wording:
- 1/5 on 'higher_is_more_difficult' (combat readability) was described as hard
- 4/5 on 'higher_is_harder' (overall difficulty) was described as moderate/appropriate
- 4/5 on merge satisfaction was described as "not high"
- one answer was generalized to "players"
"""
from datetime import date

import pytest

from analytics.customer.insight_ai import (MIN_RELIABLE_SAMPLE, assess_score, build_facts, data_origin,
                                           interpret)


@pytest.mark.parametrize("mean,direction,label", [
    (4, "higher_is_harder", "어려운 편"),
    (1, "higher_is_more_difficult", "쉬운 편"),
    (5, "higher_is_more_difficult", "어려운 편"),
    (4, "higher_is_more_positive", "긍정적"),
    (2, "higher_is_more_positive", "부정적"),
    (3, "higher_is_more_positive", "보통"),
    (3.4, "higher_is_more_positive", "보통"),
    (2.4, "higher_is_harder", "쉬운 편"),
])
def test_score_direction(mean, direction, label):
    assert assess_score(mean, direction, 10)["label"] == label


def test_direction_never_reversed():
    # The exact reversal from the bad run must be impossible.
    assert assess_score(1, "higher_is_more_difficult", 10)["label"] != "어려운 편"
    assert assess_score(4, "higher_is_harder", 10)["label"] not in ("쉬운 편", "보통 난이도")
    assert assess_score(4, "higher_is_more_positive", 10)["sentiment"] == "positive"
    assert assess_score(1, "higher_is_more_difficult", 10)["sentiment"] == "positive"
    assert assess_score(5, "higher_is_more_difficult", 10)["sentiment"] == "negative"


def test_unknown_direction_is_rejected():
    with pytest.raises(ValueError):
        assess_score(4, "higher_is_better_maybe", 10)


def test_small_sample_is_reference_only():
    verdict = assess_score(5, "higher_is_more_positive", MIN_RELIABLE_SAMPLE - 1)
    assert verdict["reliable"] is False and verdict["sentiment"] == "neutral"
    assert assess_score(5, "higher_is_more_positive", MIN_RELIABLE_SAMPLE)["sentiment"] == "positive"
    assert assess_score(3.5, "higher_is_more_positive", 10)["label"] == "긍정적"      # relaxed positive bar
    assert assess_score(3.5, "higher_is_harder", 10)["label"] == "보통 난이도"        # difficulty bar unchanged


@pytest.mark.parametrize("start,end,origin", [
    ("2026-12-07", "2026-12-09", "internal_test"),
    ("2026-12-09", "2026-12-10", "mixed"),
    ("2026-12-10", "2026-12-10", "playtest"),
])
def test_data_origin(start, end, origin):
    assert data_origin({"start_date": start, "end_date": end}, date(2026, 12, 10)) == origin


def score(mean, direction, n=1):
    return {"kind": "score", "valid_n": n, "mean": mean, "direction": direction}


TITLES = {
    "player_feedback.results_and_balance.overall_difficulty": "전체 난이도",
    "player_feedback.graphics_and_audio.combat_readability_difficulty": "전투 화면 파악 어려움",
    "player_feedback.game_systems.satisfaction.unit_merge": "합성 만족도",
    "player_feedback.tutorial.rule_understanding_helpfulness": "튜토리얼 규칙 이해 도움",
}


def make_report(n, start="2026-12-07", end="2026-12-09"):
    return {"run_id": "20261209T080155Z-3b1e2926", "limitations": [], "metrics": {
        "coverage": {"events": 3299},
        "analysis_context": {"start_date": start, "end_date": end},
        "telemetry": {"coverage": {"runs_started": 64, "runs_without_summary": 1},
                      "outcomes": [{"mode": "normal", "result": "quit", "runs": 49}], "features": {}},
        "player_feedback": {
            "results_and_balance": {"overall_difficulty": score(4, "higher_is_harder", n)},
            "graphics_and_audio": {"combat_readability_difficulty": score(1, "higher_is_more_difficult", n)},
            "game_systems": {"satisfaction": {"unit_merge": score(4, "higher_is_more_positive", n)}},
            "tutorial": {"rule_understanding_helpfulness": score(5, "higher_is_more_positive", n)},
        }}}


def normalized(n):
    return {"responses_included": n, "responses": [
        {"response_id": f"r{i}", "fields": {"player_feedback.free.comment_themes": {"state": "valid", "value": "유닛이 너무 많을 때 끊겼어요"}}}
        for i in range(n)]}


class BadModel:
    """Reproduces the wrong wording from the bad run; the code must not pass it through."""
    def analyze(self, packet):
        return {"summary": "플레이어들은 전투 화면 파악을 어렵다고 느꼈고 합성 만족도가 높지 않았습니다.",
                "themes": [{"text_ids": [packet["texts"][0]["text_id"]], "label": "유닛이 많을 때 성능",
                            "category": "Performance", "sentiment": "negative",
                            "recommendation": "대부분의 플레이어가 불편해하므로 최적화하세요."}],
                "limitations": ["플레이어들은 만족했습니다."]}, {"model_id": "test"}


def finding(report, title):
    return next(i["finding"] for i in report["insights"] if title in i["finding"])


def test_bad_run_is_reinterpreted_by_code():
    report = make_report(1)
    interpret(report, normalized(1), BadModel(), titles=TITLES, origin_start=date(2026, 12, 10))
    assert "쉬운 편" in finding(report, "전투 화면 파악 어려움")
    assert "어려운 편" in finding(report, "전체 난이도")
    assert "긍정적" in finding(report, "합성 만족도")
    assert "긍정적" in finding(report, "튜토리얼 규칙 이해 도움")       # not "enjoyment"
    assert all("참고용" in finding(report, t) for t in TITLES.values())
    human = [i for i in report["insights"] if i["source_type"] == "human"]
    assert {i["sentiment"] for i in human} == {"neutral"}                 # one answer must not steer marketing
    text = report["summary"] + " ".join(i["finding"] + i["recommendation"] for i in report["insights"]) + " ".join(report["limitations"])
    for wrong in ("플레이어들은", "대부분의 플레이어", "높지 않았"):
        assert wrong not in text
    assert "난이도 판단 근거로 쓰지 않음" in finding(report, "그만두기")
    assert all(i["finding"].startswith("[내부 테스트]") for i in report["insights"])
    assert report["metrics"]["analysis"]["model_prose_dropped"] >= 2


def test_reliable_playtest_sample_keeps_model_summary():
    n = MIN_RELIABLE_SAMPLE

    class GoodModel(BadModel):
        def analyze(self, packet):
            out, prov = super().analyze(packet)
            out["summary"] = "자유 응답에서는 유닛이 많을 때의 성능 이야기가 나왔습니다."
            return out, prov
    report = make_report(n, "2026-12-10", "2026-12-10")
    interpret(report, normalized(n), GoodModel(), titles=TITLES, origin_start=date(2026, 12, 10))
    assert report["metrics"]["analysis_context"]["data_origin"] == "playtest"
    assert "쉬운 편" in finding(report, "전투 화면 파악 어려움")
    assert next(i for i in report["insights"] if "전투 화면" in i["finding"])["sentiment"] == "positive"
    assert "성능 이야기" in report["summary"]
    theme = next(i for i in report["insights"] if "자유 응답" in i["finding"])
    assert theme["recommendation"] == ""                                  # generalizing advice dropped


def test_marketing_eligibility_rule():
    # Relaxed rule (2026-12-10): every real-playtest score except negative, from one answer; positive themes too.
    report = make_report(1, "2026-12-10", "2026-12-10")
    report["metrics"]["player_feedback"]["core"] = {"bad": score(1.5, "higher_is_more_positive", 1),
                                                    "fun": score(3.6, "higher_is_more_positive", 1)}
    interpret(report, normalized(1), GoodThemes(), titles={**TITLES, "player_feedback.core.bad": "불만 항목",
                                                           "player_feedback.core.fun": "재미"},
              origin_start=date(2026, 12, 10))
    eligible = {i["finding"] for i in report["insights"] if i["marketing_eligible"]}
    for title in ("합성 만족도", "튜토리얼 규칙 이해 도움", "전투 화면", "전체 난이도", "재미"):
        assert any(title in f for f in eligible), title                  # not negative -> eligible even with 1 answer
    assert "긍정적" in finding(report, "재미")                              # 3.6 >= 3.5 on agreement items
    assert not any("불만 항목" in f for f in eligible)                     # negative stays false
    assert any("그래픽" in f for f in eligible)                            # positive free-text theme
    assert not any("성능" in f for f in eligible)                          # negative theme stays false
    assert not any(i["marketing_eligible"] for i in report["insights"] if i["source_type"] == "gameplay_telemetry")
    # Pre-playtest data -> nothing eligible.
    report = make_report(1)
    interpret(report, normalized(1), GoodThemes(), titles=TITLES, origin_start=date(2026, 12, 10))
    assert not any(i["marketing_eligible"] for i in report["insights"])


class GoodThemes:
    def analyze(self, packet):
        tid = packet["texts"][0]["text_id"]
        return {"summary": "", "limitations": [], "themes": [
            {"text_ids": [tid], "label": "그래픽 칭찬", "category": "Content", "sentiment": "positive", "recommendation": ""},
            {"text_ids": [tid], "label": "유닛이 많을 때 성능", "category": "Performance", "sentiment": "negative", "recommendation": ""}]}, {"model_id": "test"}


def test_model_failure_keeps_code_insights():
    class Broken:
        def analyze(self, packet):
            raise RuntimeError("bedrock down")
    report = make_report(1)
    interpret(report, normalized(1), Broken(), titles=TITLES, origin_start=date(2026, 12, 10))
    assert report["metrics"]["analysis"]["ai_status"] == "failed:RuntimeError"
    assert any("전체 난이도" in i["finding"] for i in report["insights"])
    assert any("AI 주제 분류에 실패" in s for s in report["limitations"])


def test_model_cannot_reference_unknown_text():
    class Invented(BadModel):
        def analyze(self, packet):
            out, prov = super().analyze(packet)
            out["themes"][0]["text_ids"] = ["text-999"]
            return out, prov
    report = make_report(1)
    interpret(report, normalized(1), Invented(), titles=TITLES, origin_start=date(2026, 12, 10))
    assert report["metrics"]["analysis"]["ai_status"] == "failed:ValueError"
    assert not any("자유 응답" in i["finding"] and "주제" in i["finding"] for i in report["insights"])


def test_titles_come_from_mapping():
    facts = build_facts(make_report(1)["metrics"])                       # real survey_v2_map.json titles
    statements = " ".join(f["statement"] for f in facts)
    assert "player_feedback." not in statements
    titles = __import__("analytics.customer.insight_ai", fromlist=["score_titles"]).score_titles()
    assert titles["player_feedback.results_and_balance.balance_by_feature.bosses"] == "보스 난이도"
    assert titles["player_feedback.game_systems.satisfaction.unit_draw"] == "유닛 뽑기 만족도"
    assert titles["player_feedback.core_experience.enjoyment"] == "게임을 플레이하는 것이 즐거웠다."
