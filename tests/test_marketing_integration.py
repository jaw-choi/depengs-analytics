"""Marketing Agent 입력·출력 규격과 실제 실행 경로(live)를 외부 API 없이 통합 검증합니다.

Steam/Trends/LLM 호출은 모두 스텁으로 대체하므로 네트워크·과금이 발생하지 않습니다.
"""
import copy
import json
import shutil
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
from agents.marketing_agent import TrendMarketingAgent, insight_pool, resolve_used_insights
from tools.common import ROOT, load, save
from tools.discord_sender import format_report, split_message
from tools.s3_storage import ResultStore
from tools.schemas import validate

CUSTOMER = load(ROOT / "examples/customer_insight.example.json")
GAME = {"placeholder": False, "game_name": "Test Defense", "verified_features": ["웨이브 방어", "타워 배치"], "cta": "",
        "steam_url": None}


def live(doc):
    doc = copy.deepcopy(doc)
    doc["demo"] = False
    doc.pop("run_id", None)
    return doc


class StubLLM:
    """프롬프트 종류에 따라 결정적 JSON을 돌려주는 LLM 스텁."""
    def __init__(self, marketing=None):
        self.marketing = marketing
        self.calls = []
        self.inputs = []

    def json(self, system, data):
        self.calls.append(system[:40])
        self.inputs.append(data)
        if "Classify each review" in system:
            return {"processed_ids": [[r["app_id"], r["review_id"]] for r in data["reviews"]],
                    "labels": [{"app_id": r["app_id"], "review_id": r["review_id"], "category": "Strategy",
                                "sentiment": "positive"} for r in data["reviews"]]}
        if "Assess each trend" in system:
            return {"assessments": [{"candidate_id": 0, "keyword": "디펜스", "safe": True, "relevance": 90,
                                     "customer_fit": 80, "reason": "장르 관련"},
                                    {"candidate_id": 1, "keyword": "사건", "safe": False, "relevance": 0,
                                     "customer_fit": 0, "reason": "부적절"}]}
        if "시장 분석가" in system:
            ev = data["review_evidence"][0]
            return {"summary": "전략 빌드 선호가 관찰됨", "positioning": [],
                    "hypotheses": [{"category": "Strategy", "sentiment": "positive", "finding": "빌드 다양성 니즈",
                                    "recommendation": "플레이테스트로 검증",
                                    "evidence": [{"app_id": ev["app_id"], "review_id": ev["review_id"]}]}],
                    "limitations": []}
        return copy.deepcopy(self.marketing)


def marketing_output(refs_claim=(), refs_hyp=(), trend_ids=(0,), feature_refs=(0,)):
    post = {"text": "웨이브를 막아라", "hashtags": ["타워디펜스", "#전략"], "trend_candidate_ids": list(trend_ids),
            "insight_refs": list(refs_claim), "feature_refs": list(feature_refs)}
    return {"summary": "s", "target_audience": {"segment": "전략 게이머", "rationale": "r", "insight_refs": list(refs_hyp)},
            "strategy": {"message": "m", "rationale": "r", "insight_refs": list(refs_claim)},
            "posts": {"instagram": dict(post), "x": dict(post), "steam": {**post, "hashtags": []}},
            "used_insights": [{"ref": r, "usage": "claim"} for r in refs_claim]}


def trends_now():
    t = datetime.now(timezone.utc).isoformat()
    return [{"keyword": "디펜스 게임 신작", "source": "google_trends", "trend_type": "search_keyword", "region": "KR",
             "collected_at": t, "popularity_raw": "2000+", "source_url": None},
            {"keyword": "사건 사고", "source": "google_trends", "trend_type": "search_keyword", "region": "KR",
             "collected_at": t, "popularity_raw": "5000+", "source_url": None}]


def steam_reviews(app_id, limit, language):
    return [{"app_id": app_id, "review_id": f"{app_id}-{i}", "text": f"Great strategy and fun waves {i}", "recommended": i % 3 != 0,
             "playtime_minutes": 60 * i, "created_at": "2026-12-01T00:00:00+00:00", "language": "english",
             "votes_up": 0, "source_url": None} for i in range(limit)]


def project(directory):
    root = Path(directory)
    for name in ("config", "examples", "prompts"):
        shutil.copytree(ROOT / name, root / name)
    save(root / "config/game_info.json", GAME)
    return root


class MarketingRuleTests(unittest.TestCase):
    def setUp(self):
        market = load(ROOT / "examples/market_insight.example.json")
        self.pool = insight_pool([CUSTOMER, market])
        self.market_ref = "market_agent:" + market["insights"][0]["insight_id"]

    def test_claims_only_from_eligible_human_insights(self):
        ok = marketing_output(refs_claim=["customer_agent:cust-human-strategy-01"], refs_hyp=[self.market_ref])
        used = resolve_used_insights(ok, self.pool, GAME)
        self.assertEqual({u["ref"]: u["usage"] for u in used},
                         {"customer_agent:cust-human-strategy-01": "claim", self.market_ref: "hypothesis"})
        for ref in (self.market_ref, "customer_agent:cust-ai-balance-01", "customer_agent:cust-human-difficulty-01"):
            with self.assertRaises(ValueError, msg=ref):
                resolve_used_insights(marketing_output(refs_claim=[ref]), self.pool, GAME)

    def test_rejects_unknown_refs_and_features(self):
        with self.assertRaises(ValueError):
            resolve_used_insights(marketing_output(refs_hyp=["market_agent:made-up"]), self.pool, GAME)
        with self.assertRaises(ValueError):
            resolve_used_insights(marketing_output(feature_refs=[5]), self.pool, GAME)

    def test_discord_report_split(self):
        text = "\n".join(["가" * 100] * 50 + ["나" * 4000])
        chunks = split_message(text)
        self.assertTrue(all(len(c) <= 1900 for c in chunks))
        self.assertEqual("".join(c.replace("\n", "") for c in chunks), text.replace("\n", ""))


class LivePathIntegrationTests(unittest.TestCase):
    """main.py live 모드 전체 흐름: 수집(스텁) -> market -> 저장소 -> marketing -> 저장소."""

    def run_main(self, root, llm, argv, reviews=steam_reviews):
        with patch("main.LLM", return_value=llm), \
             patch("agents.market_agent.get_game_details", side_effect=lambda app_id, fb=None: {"app_id": app_id, "name": f"G{app_id}", "description": "d"}), \
             patch("agents.market_agent.get_game_reviews", side_effect=reviews), \
             patch("agents.marketing_agent.collect_trends", return_value=(trends_now(), [], [])), \
             patch.dict("os.environ", {"STORAGE_BACKEND": "local"}):
            return main.main(argv, root=root)

    def test_all_split_runs_each_language_into_its_own_namespace(self):
        def reviews(app_id, limit, language):
            if language == "japanese" and app_id == 2849080:   # 일부 게임은 해당 언어 리뷰가 없음
                return []
            return [{**r, "language": language} for r in steam_reviews(app_id, limit, language)]
        with TemporaryDirectory() as directory:
            root = project(directory)
            store = ResultStore.from_env(root, backend="local")
            code = self.run_main(root, StubLLM(), ["--stage", "market", "--language", "all-split",
                                                     "--limit", "10", "--sample", "4"], reviews=reviews)
            self.assertEqual(code, 0)
            languages = load(root / "config/review_sampling.json")["split_languages"]
            for language in languages:
                report = store.load_latest(f"market_{language}", required=True)
                self.assertEqual(report["metrics"]["review_language_filter"], language)
                self.assertTrue((root / f"outputs/market_insight_{language}.json").exists())
            self.assertIsNone(store.load_latest("market"))                 # Marketing이 읽는 결과는 그대로
            japanese = store.load_latest("market_japanese")
            self.assertTrue(any("No japanese reviews" in x for x in japanese["limitations"]))

    def test_live_pipeline_with_customer_result(self):
        with TemporaryDirectory() as directory:
            root = project(directory)
            store = ResultStore.from_env(root, backend="local")
            store.save("customer", live(CUSTOMER))                          # 팀원 결과가 저장소에 있다고 가정
            llm = StubLLM(marketing_output(refs_claim=["customer_agent:cust-human-strategy-01"],
                                           refs_hyp=["market_agent:mkt-hyp-01"]))
            self.assertEqual(self.run_main(root, llm, ["--limit", "10", "--sample", "4"]), 0)
            market = store.load_latest("market", required=True)
            report = store.load_latest("marketing", required=True)
            trends = store.load_latest("trends", required=True)
            self.assertFalse(market["demo"] or report["demo"])
            self.assertIn("mkt-hyp-01", {i["insight_id"] for i in market["insights"]})
            self.assertEqual(market["metrics"]["review_count"], 30)
            self.assertEqual([k["keyword"] for k in report["ranked_keywords"]], ["디펜스"])   # 부적절 후보 제외
            self.assertEqual(report["posts"]["instagram"]["hashtags"], ["#타워디펜스", "#전략"])
            self.assertEqual(report["inputs"]["market"]["run_id"], market["run_id"])
            self.assertEqual(report["inputs"]["trends"]["run_id"], trends["run_id"])
            self.assertEqual(report["inputs"]["customer"]["agent_name"], "customer_agent")
            self.assertEqual({u["source_type"] for u in report["used_insights"]}, {"human", "competitor_review"})
            self.assertEqual(load(root / "outputs/marketing_report.json")["run_id"], report["run_id"])
            self.assertIn("customer_agent:cust-human-strategy-01", format_report(market, report, CUSTOMER))

            # 저장된 결과로 marketing 단계만 재실행(--cache: 트렌드도 저장소 latest 사용)
            llm2 = StubLLM(marketing_output(refs_hyp=["market_agent:mkt-hyp-01"]))
            self.assertEqual(self.run_main(root, llm2, ["--stage", "marketing", "--cache"]), 0)
            self.assertEqual(store.load_latest("marketing")["inputs"]["trends"]["run_id"], trends["run_id"])

    def test_region_language_run_is_passed_as_regional_context(self):
        def reviews(app_id, limit, language):
            return [{**r, "language": "koreana" if language == "koreana" or i % 2 else "english"}
                    for i, r in enumerate(steam_reviews(app_id, limit, language))]
        with TemporaryDirectory() as directory:
            root = project(directory)
            store = ResultStore.from_env(root, backend="local")
            self.assertEqual(self.run_main(root, StubLLM(), ["--stage", "market", "--language", "koreana",
                                                             "--limit", "6", "--sample", "3"], reviews=reviews), 0)
            llm = StubLLM(marketing_output(refs_hyp=["market_agent:mkt-hyp-01"]))
            self.assertEqual(self.run_main(root, llm, ["--limit", "6", "--sample", "3", "--region", "KR"],
                                           reviews=reviews), 0)
            report = store.load_latest("marketing", required=True)
            korean = store.load_latest("market_koreana", required=True)
            self.assertEqual(report["inputs"]["regional_market"]["run_id"], korean["run_id"])
            self.assertIn("market_agent_koreana", {d["name"] for d in report["data_sources"]})
            regional = llm.inputs[-1]["regional_market"]
            self.assertEqual(regional["language"], "koreana")
            self.assertEqual(len(regional["main_run_language_rows"]), 3)       # 게임 3개의 koreana 행
            self.assertEqual(regional["language_run"]["review_count"], 18)
            self.assertNotIn("evidence", regional["main_run_language_rows"][0]["voc_summary"][0])

            # 매핑 없는 지역은 경고만 남기고 진행
            self.assertEqual(self.run_main(root, llm, ["--stage", "marketing", "--region", "ZZ"]), 0)
            self.assertIsNone(llm.inputs[-1]["regional_market"])
            self.assertTrue(any("No review language mapped" in w for w in store.load_latest("marketing")["warnings"]))

    def test_live_without_customer_warns_and_customer_file_option(self):
        with TemporaryDirectory() as directory:
            root = project(directory)
            llm = StubLLM(marketing_output(refs_hyp=["market_agent:mkt-hyp-01"]))
            self.assertEqual(self.run_main(root, llm, ["--limit", "5", "--sample", "2"]), 0)
            report = load(root / "outputs/marketing_report.json")
            self.assertIsNone(report["inputs"]["customer"])
            self.assertTrue(any("Customer Agent result not found" in w for w in report["warnings"]))
            # Mock(demo=true) 고객 파일은 실제 실행에 섞을 수 없다
            self.assertEqual(self.run_main(root, llm, ["--stage", "marketing", "--customer-file",
                                                       str(root / "examples/customer_insight.example.json")]), 1)
            path = root / "customer_live.json"
            path.write_text(json.dumps(live(CUSTOMER), ensure_ascii=False), encoding="utf-8")
            self.assertEqual(self.run_main(root, llm, ["--stage", "marketing", "--customer-file", str(path)]), 0)
            self.assertEqual(load(root / "outputs/marketing_report.json")["inputs"]["customer"]["location"], "provided")

    def test_llm_citing_unknown_insight_fails_without_saving(self):
        with TemporaryDirectory() as directory:
            root = project(directory)
            llm = StubLLM(marketing_output(refs_hyp=["market_agent:invented"]))
            self.assertEqual(self.run_main(root, llm, ["--limit", "5", "--sample", "2"]), 1)
            self.assertIsNone(ResultStore.from_env(root, backend="local").load_latest("marketing"))

    def test_demo_cli(self):
        with TemporaryDirectory() as directory:
            root = project(directory)
            self.assertEqual(main.main(["--demo", "--storage", "local"], root=root), 0)
            validate("marketing", load(root / "outputs/demo/shared/marketing/latest.json"))
            self.assertFalse((root / "outputs/shared").exists())


if __name__ == "__main__":
    unittest.main()


class MarketPositioningInputTests(unittest.TestCase):
    def test_positioning_gets_game_name_and_tolerates_missing(self):
        from agents.marketing_agent import market_positioning
        market = {"metrics": {"games": [{"app_id": 960090, "name": "Bloons TD 6"}],
                              "positioning": [{"app_id": 960090, "store_message": "s", "observed_feedback": "o",
                                               "match": "partial"}, "bad"]}}
        self.assertEqual(market_positioning(market),
                         [{"game": "Bloons TD 6", "app_id": 960090, "store_message": "s",
                           "observed_feedback": "o", "match": "partial"}])
        self.assertEqual(market_positioning({"metrics": {}}), [])
        self.assertEqual(market_positioning({}), [])
