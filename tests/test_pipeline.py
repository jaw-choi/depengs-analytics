"""데모 데이터를 사용해 파이프라인의 주요 동작과 출력 형식을 확인합니다."""
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
import shutil
from unittest.mock import patch
from tools.common import ROOT, load
from tools.demo import fixtures
from tools.review_analyzer import clean_reviews, calculate_review_stats, sample_reviews, classify_review_voc
from tools.keyword_ranker import rank_keywords
from tools.steam_collector import get_game_reviews, strip_html
from tools.s3_storage import ResultStore
from tools.schemas import validate
from agents.market_agent import MarketIntelligenceAgent
from agents.marketing_agent import TrendMarketingAgent

class UnitTests(unittest.TestCase):
    def test_dedup_and_statistics(self):
        _, rows, _ = fixtures()
        clean=clean_reviews(rows+[rows[0]])
        self.assertEqual(len(clean),18)
        stats=calculate_review_stats(clean)
        self.assertEqual(stats[0]["recommendation_pct"],66.67)
        self.assertEqual(stats[0]["median_playtime_minutes"],157.5)
        self.assertEqual(len(sample_reviews(clean,2)),6)

    def test_sampling_skips_short_reviews_and_tops_up_negatives(self):
        rows = [{"app_id": 1, "review_id": i, "text": "long enough review text here " + str(i),
                 "recommended": i >= 3, "language": "english" if i % 2 else "koreana"} for i in range(40)]
        rows += [{"app_id": 1, "review_id": 100 + i, "text": "good game!! :)", "recommended": False,
                  "language": "english"} for i in range(5)]
        report = {}
        picked = sample_reviews(rows, 10, min_chars=20, min_negative=3, report=report)
        self.assertEqual(len(picked), 10)
        self.assertFalse(any(r["review_id"] >= 100 for r in picked))
        self.assertEqual(sum(not r["recommended"] for r in picked), 3)
        game = report["by_game"]["1"]
        self.assertEqual((game["excluded_short"], game["negative_available"], game["negative_target"]), (5, 3, 3))
        self.assertEqual(sample_reviews(rows, 10, min_chars=20, min_negative=3), picked)
        cjk = [{"app_id": 2, "review_id": i, "text": "塔防很好玩值得推荐" + str(i), "recommended": True,
                "language": "schinese"} for i in range(3)]
        self.assertEqual(sample_reviews(cjk, 5, min_chars=20), [])
        self.assertEqual(len(sample_reviews(cjk, 5, min_chars=20, min_chars_by_language={"schinese": 10})), 3)
        # Never more than half of the sample is forced negative.
        few = sample_reviews(rows, 4, min_chars=20, min_negative=10, report=report)
        self.assertGreaterEqual(sum(not r["recommended"] for r in few), 2)
        self.assertEqual(report["by_game"]["1"]["negative_target"], 2)

    def test_rank_filters(self):
        _,_,trends=fixtures()
        assessments=[{"candidate_id":0,"keyword":"시간 순삭","safe":True,"relevance":95,"customer_fit":90},
                     {"candidate_id":1,"keyword":"없는 단어","safe":True,"relevance":100,"customer_fit":100}]
        ranked=rank_keywords(trends,assessments)
        self.assertEqual(len(ranked),1)
        self.assertEqual(ranked[0]["keyword"],"시간 순삭")
        trends[0]["popularity_raw"]=None
        self.assertIsNone(rank_keywords(trends,assessments)[0]["popularity_score"])

    def test_steam_paging_and_privacy(self):
        row={"recommendationid":"r1","review":"Fun","voted_up":True,"timestamp_created":1,"author":{"steamid":"private","playtime_at_review":48}}
        with patch("tools.steam_collector.get_json",return_value={"response":{"reviews":[row],"cursor":"next"}}):
            result=get_game_reviews(1,1)
        self.assertEqual(result[0]["playtime_minutes"],48)
        self.assertNotIn("steamid",str(result))
        self.assertEqual(strip_html("<p>Hi <b>there</b></p>"),"Hi there")

    def test_live_classifier_validation(self):
        _, rows, _ = fixtures()
        class Stub:
            calls = 0
            def json(self,*_):
                Stub.calls += 1
                return {"processed_ids":[[1,"made-up"]],"labels":[
                    {"app_id":1,"review_id":"made-up","category":"Strategy","sentiment":"positive"}]}
        quality = {}
        labels = classify_review_voc(rows[:1],["Strategy"],Stub(),quality=quality)
        # Invented IDs never become labels; the batch is retried once and the miss is recorded.
        self.assertEqual(labels, [])
        self.assertEqual(Stub.calls, 2)
        self.assertEqual(quality["retried_batches"], 1)
        self.assertEqual(quality["dropped_unknown_id_labels"], 1)
        self.assertEqual(quality["unclassified_review_ids"], [f"{rows[0]['app_id']}:{rows[0]['review_id']}"])

    def test_hypotheses_with_bad_evidence_are_dropped(self):
        from agents.market_agent import convert_llm_hypotheses
        selected = [{"app_id": 1, "review_id": "r1"}]
        result = {"hypotheses": [
            {"category": "Strategy", "finding": "ok", "evidence": [{"app_id": 1, "review_id": "r1"}, {"app_id": 1, "review_id": "x"}]},
            {"category": "Strategy", "finding": "made up", "evidence": [{"app_id": 1, "review_id": "x"}]},
            {"category": "Gameplay", "finding": "bad category", "evidence": [{"app_id": 1, "review_id": "r1"}]}]}
        report = {}
        insights = convert_llm_hypotheses(result, selected, ["Strategy"], report)
        self.assertEqual([i["insight_id"] for i in insights], ["mkt-hyp-01"])
        self.assertEqual(len(insights[0]["evidence"]), 1)
        self.assertEqual(report, {"dropped_evidence": 2, "dropped_hypotheses": 2})

    def test_classifier_remaps_unknown_category(self):
        _, rows, _ = fixtures()
        class Stub:
            def json(self,*_):
                return {"processed_ids":[[1,"demo-1-0"]],"labels":[
                    {"app_id":1,"review_id":"demo-1-0","category":"Gameplay","sentiment":"positive"},
                    {"app_id":1,"review_id":"demo-1-0","category":"Strategy","sentiment":"great"},
                    {"app_id":1,"review_id":"demo-1-0","category":"Strategy, UX/UI","sentiment":"negative"}]}
        quality={}
        labels=classify_review_voc(rows[:1],["Strategy","UX_UI","Other"],Stub(),quality=quality)
        self.assertEqual([l["category"] for l in labels],["Other","Strategy","UX_UI"])
        self.assertEqual(quality,{"remapped_to_other":1,"dropped_invalid_sentiment":1,"remapped_categories":{"Gameplay":1},
                                  "split_multi_category":1,"retried_batches":0,"dropped_unknown_id_labels":0,
                                  "unclassified_review_ids":[]})

    def test_offline_integration(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            shutil.copytree(ROOT/"config",root/"config")
            shutil.copytree(ROOT/"examples",root/"examples")
            store=ResultStore.from_env(root,demo=True,backend="local")
            market=MarketIntelligenceAgent(store=store).run(root,mode="demo")
            marketing=TrendMarketingAgent(store=store).run(None,root,mode="demo")
            self.assertTrue(market["demo"])
            self.assertTrue(marketing["demo"])
            self.assertEqual(market["metrics"]["review_count"],18)
            self.assertEqual(len(marketing["ranked_keywords"]),2)
            self.assertEqual(set(load(root/"outputs/demo/sns_posts.json")),{"instagram","steam","x"})
            self.assertFalse((root/"outputs/market_insight.json").exists())
            self.assertFalse((root/"outputs/shared").exists())
            validate("marketing", load(root/"outputs/demo/shared/marketing/latest.json"))
            self.assertEqual(marketing["inputs"]["customer"]["agent_name"],"customer_agent")
            self.assertIn("customer_agent:cust-human-strategy-01",{u["ref"] for u in marketing["used_insights"]})
            with self.assertRaises(ValueError):
                TrendMarketingAgent().run(market,root,mode="live")

if __name__ == "__main__":
    unittest.main()


def test_summarize_voc_counts_distinct_reviews():
    from tools.review_analyzer import summarize_voc
    labels = [{"app_id": 1, "review_id": "a", "category": "Balance", "sentiment": "negative"},
              {"app_id": 1, "review_id": "a", "category": "Balance", "sentiment": "negative"},
              {"app_id": 1, "review_id": "b", "category": "Balance", "sentiment": "negative"}]
    assert summarize_voc(labels)[0]["review_count"] == 2


def test_playtime_stats_report_missing_and_small_groups():
    from tools.review_analyzer import calculate_review_stats
    rows = [{"app_id": 1, "recommended": True, "playtime_minutes": 30}] * 3 + \
           [{"app_id": 1, "recommended": False, "playtime_minutes": None}]
    stats = calculate_review_stats(rows)[0]
    assert stats["playtime_missing_n"] == 1
    assert stats["playtime_groups"] == [{"group": "<1h", "n": 3, "recommendation_pct": 100.0, "small_sample": True}]


def test_evidence_pool_covers_every_game_with_negatives():
    from agents.market_agent import evidence_pool
    selected = [{"app_id": app, "review_id": f"{app}-{i}", "recommended": i % 3 != 0, "text": "x" * (10 + i),
                 "playtime_minutes": 120, "language": "english"} for app in (1, 2, 3) for i in range(30)]
    pool = evidence_pool(selected, [], per_game=6)
    assert {r["app_id"] for r in pool} == {1, 2, 3}
    assert all(sum(not r["recommended"] for r in pool if r["app_id"] == app) == 3 for app in (1, 2, 3))


def test_positioning_and_hypotheses_drop_bad_ids():
    from agents.market_agent import clean_positioning, convert_llm_hypotheses
    selected = [{"app_id": 1, "review_id": "r1"}]
    games = [{"app_id": 1}]
    result = {"positioning": [{"app_id": 1, "store_message": "s", "observed_feedback": "o", "match": "partial",
                               "evidence": [{"app_id": 1, "review_id": "r1"}, {"app_id": 1, "review_id": "fake"}]},
                              {"app_id": 9, "match": "match"}, {"app_id": 1, "match": "maybe"}],
              "hypotheses": [{"category": "Balance", "sentiment": "negative", "finding": "f", "depengs_fit": "합성",
                              "recommendation": "설문", "evidence": [{"app_id": 1, "review_id": "r1"}]}]}
    report = {}
    rows = clean_positioning(result, selected, games, report)
    assert rows == [{"app_id": 1, "store_message": "s", "observed_feedback": "o", "match": "partial",
                     "evidence": [{"app_id": 1, "review_id": "r1"}]}]
    insights = convert_llm_hypotheses(result, selected, {"Balance": "밸런스"}, report)
    assert insights[0]["recommendation"] == "[depengs 연결] 합성 / [검증] 설문"
    assert report["dropped_evidence"] == 1 and report["dropped_positioning"] == 2
