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
from agents.marketing_agent import (TrendMarketingAgent, draft_warnings, drop_unused_trends, fixable_issues, insight_pool,
                                    normalize_posts, resolve_takeaways, review_expressions,
                                    resolve_used_insights)
from tools.common import ROOT, load, save
from tools.discord_sender import deliver_report, format_report, send_discord_report, split_message
from tools.s3_storage import ResultStore
from tools.schemas import SchemaError, validate

CUSTOMER = load(ROOT / "examples/customer_insight.example.json")
GAME = {"placeholder": False, "game_name": "Test Defense", "verified_features": ["웨이브 방어", "타워 배치"], "cta": "",
        "steam_url": None}


def live(doc):
    doc = copy.deepcopy(doc)
    doc["demo"] = False
    doc.pop("run_id", None)
    return doc


REFERENCES = [{"id": "naver_blog-1", "source": "naver_blog", "query": "디펜스 게임 후기", "title": "디펜스 게임 후기",
               "snippet": "무과금으로도 충분히 즐길 수 있었어요", "url": "https://blog.naver.com/x/1",
               "published_at": "20261201"}]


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
    def test_hashtags_moved_out_of_text_and_steam_has_none(self):
        raw = {"instagram": {"text": "펭귄을 합성해 보세요! #웨이브디펜스 #펭귄", "hashtags": ["펭귄", "#게임추천"]},
               "x": {"text": "보스전 #보스", "hashtags": []},
               "steam": {"text": "100스테이지 도전 #웨이브디펜스", "hashtags": ["#웨이브디펜스"]}}
        posts = normalize_posts(raw)
        self.assertEqual(posts["instagram"]["text"], "펭귄을 합성해 보세요!")
        self.assertEqual(posts["instagram"]["hashtags"], ["#펭귄", "#게임추천", "#웨이브디펜스"])
        self.assertEqual(posts["x"]["hashtags"], ["#보스"])
        self.assertEqual((posts["steam"]["text"], posts["steam"]["hashtags"]), ("100스테이지 도전", []))
        slang = normalize_posts({**raw, "x": {"text": "이 조합 완전 갓겜 각", "hashtags": [], "llm_slang": ["갓겜", "없는말", "갓겜"]}})
        self.assertEqual(slang["x"]["llm_slang"], ["갓겜"])
        mid = normalize_posts({**raw, "x": {"text": "#depengs에서 만나요! #PC게임", "hashtags": []}})
        self.assertEqual((mid["x"]["text"], mid["x"]["hashtags"]), ("depengs에서 만나요!", ["#PC게임"]))

    def test_trend_ids_must_appear_in_text(self):
        posts = {"instagram": {"text": "오늘도 고트 전략", "hashtags": [], "trend_candidate_ids": [1, 2]},
                 "x": {"text": "펭귄", "hashtags": ["#맛도리"], "trend_candidate_ids": [2]},
                 "steam": {"text": "설명", "hashtags": [], "trend_candidate_ids": []}}
        warnings = drop_unused_trends(posts, [{"candidate_id": 1, "keyword": "고트"}, {"candidate_id": 2, "keyword": "맛도리"}])
        self.assertEqual(posts["instagram"]["trend_candidate_ids"], [1])
        self.assertEqual(posts["x"]["trend_candidate_ids"], [2])
        self.assertEqual(len(warnings), 1)

    def test_expression_review_selects_usable_and_preferred(self):
        def expr(word, videos):
            return {"keyword": word, "source": "youtube_expression", "trend_type": "expression_candidate",
                    "popularity_raw": str(videos), "meaning": "m", "evidence": [{"url": f"https://y/{word}"}]}
        trends = [{"keyword": "영상 제목", "source": "youtube", "trend_type": "video_title_candidate"},
                  expr("GOAT", 4), expr("맛도리", 3), expr("고트", 3), expr("재탕", 2), expr("갓겜", 2)]
        reviews = [{"candidate_id": 1, "safe": True, "usable": 55, "tone_fit": 80},       # 기준 미달이지만 지정됨
                   {"candidate_id": 2, "safe": True, "usable": 75, "tone_fit": 70},
                   {"candidate_id": 3, "safe": True, "usable": 80, "tone_fit": 80, "duplicate_of": "GOAT"},
                   {"candidate_id": 4, "safe": False, "usable": 10, "tone_fit": 10},
                   {"candidate_id": 5, "safe": True, "usable": 90, "tone_fit": 90},
                   {"candidate_id": 0, "safe": True, "usable": 99, "tone_fit": 99}]          # 표현이 아닌 후보는 무시
        ranked, rows, required, warnings = review_expressions(trends, reviews, preferred=["goat", "킹받네"])
        self.assertEqual(required, ["GOAT"])
        self.assertEqual({r["keyword"] for r in ranked}, {"GOAT", "맛도리", "갓겜"})
        self.assertTrue(next(r for r in ranked if r["keyword"] == "GOAT")["preferred"])
        self.assertEqual([r["keyword"] for r in rows if not r["selected"]], ["고트", "재탕"])
        self.assertEqual(len(rows), 5)
        self.assertEqual(warnings, ["Preferred expression '킹받네' was not collected this run; not used."])
        # 서로를 같은 말로 지목하면 등장 영상이 많은 GOAT를 남긴다.
        mutual = [dict(r) for r in reviews]
        mutual[0]["duplicate_of"] = "고트"
        mutual[0]["usable"] = 90
        ranked, rows, _, _ = review_expressions(trends, mutual)
        self.assertIn("GOAT", {r["keyword"] for r in ranked})
        self.assertEqual(next(r for r in rows if r["keyword"] == "고트")["duplicate_of"], "GOAT")
        self.assertIsNone(next(r for r in rows if r["keyword"] == "GOAT")["duplicate_of"])
        # 지정했어도 안전하지 않다고 평가되면 쓰지 않는다.
        _, _, required, warnings = review_expressions(trends, reviews, preferred=["재탕"])
        self.assertEqual(required, [])
        self.assertIn("unsafe", warnings[0])

    def test_inflated_claims_are_fixable_even_without_numbers(self):
        def post(text):
            return {"text": text, "hashtags": [], "feature_refs": [], "trend_candidate_ids": []}
        game = {"release_status": "pre-release"}
        good = {"instagram": post("곧 출시 예정 " + "가" * 320), "x": post("곧 만나요 " + "가" * 100),
                "steam": post("출시 예정 " + "가" * 520)}
        claim = {**good, "steam": post("출시 예정. 실제 플레이어 설문에서 긍정적인 평가를 받았습니다 " + "가" * 520)}
        for quote_ok in (True, False):
            self.assertTrue(any("부풀리는 표현('실제 플레이어')" in i for i in fixable_issues(claim, game, quote_ok=quote_ok)))
        self.assertEqual(fixable_issues(good, game), [])

    def test_reference_takeaways_keep_only_known_ids_and_angles(self):
        refs = [{"id": "naver_blog-1"}, {"id": "naver_cafe-2"}]
        result = {"reference_takeaways": [{"point": "무과금 부담", "reference_ids": ["naver_blog-1", "naver_cafe-2", "x-9"]},
                                          {"point": "지어낸 근거", "reference_ids": ["x-9"]},
                                          {"point": "짧게 즐기기", "reference_ids": ["naver_cafe-2"]}],
                  "post_angles": {"instagram": 2, "x": 1, "steam": 0}}
        takeaways, angles, warnings = resolve_takeaways(result, refs)
        self.assertEqual(takeaways, [{"point": "무과금 부담", "reference_ids": ["naver_blog-1", "naver_cafe-2"]},
                                     {"point": "짧게 즐기기", "reference_ids": ["naver_cafe-2"]}])
        self.assertEqual(angles, {"instagram": 1})                        # 버린 점을 가리킨 x는 인정 안 함
        self.assertEqual(len(warnings), 2)
        self.assertEqual(resolve_takeaways({}, []), ([], {}, []))           # 참고 글이 없으면 경고 없음

    def test_fixable_issues(self):
        def post(text, hashtags=()):
            return {"text": text, "hashtags": list(hashtags), "feature_refs": [], "trend_candidate_ids": []}
        game = {"release_status": "pre-release"}
        good = {"instagram": post("곧 출시 예정 " + "가" * 320), "x": post("곧 만나요 " + "가" * 100),
                "steam": post("출시 예정 " + "가" * 520)}
        self.assertEqual(fixable_issues(good, game), [])
        self.assertEqual(fixable_issues({**good, "steam": post("곧 Steam에서 출시될 예정 " + "가" * 520)}, game), [])
        self.assertEqual(fixable_issues({**good, "steam": post("곧 Steam에서 만날 수 있습니다 " + "가" * 520)}, game), [])
        self.assertEqual(len(fixable_issues({**good, "steam": post("지금 바로 " + "가" * 520)}, game)), 1)
        survey = {**good, "steam": post("출시 예정. 그림체 만족도 4.8점 " + "가" * 520)}
        self.assertIn("출처", fixable_issues(survey, game, quote_ok=True)[0])
        labeled = {**good, "steam": post("출시 예정. 내부 테스트에서 그림체 만족도 4.8점 " + "가" * 520)}
        self.assertEqual(fixable_issues(labeled, game, quote_ok=True), [])
        self.assertIn("설문 수치", fixable_issues(survey, game, quote_ok=False)[0])
        self.assertEqual(len(fixable_issues(good, game, required=["GOAT"])), 1)
        good["x"] = post("곧 만나요 GOAT " + "가" * 100)
        self.assertEqual(fixable_issues(good, game, required=["GOAT"]), [])
        self.assertIn("비속어", fixable_issues({**good, "x": post("곧 만나요 존맛 " + "가" * 100)}, game)[0])
        self.assertIn("수집되지 않은 유행어", fixable_issues({**good, "x": {**post("곧 만나요 갓겜 " + "가" * 100), "llm_slang": ["갓겜"]}}, game)[0])
        bad = {**good, "x": post("곧 만나요 " + "가" * 150), "steam": post("출시 예정 카드 미니게임에서 티켓을 걸고 " + "가" * 520)}
        issues = fixable_issues(bad, game)
        self.assertEqual(len(issues), 2, issues)
        self.assertTrue(issues[0].startswith("x: X 가중 글자 수 초과"))
        self.assertIn("티켓을 걸", issues[1])

    def test_draft_warnings(self):
        def post(text, features, trends=(), x=False):
            pad = " " + "가" * (95 if x else 520)     # 분량 경고가 나지 않을 만큼 채운다
            return {"text": text + pad, "hashtags": [], "feature_refs": list(features), "trend_candidate_ids": list(trends)}
        posts = {"instagram": post("카드 미니게임", [0, 4]), "x": post("카지노에서 한판!", [0], x=True),
                 "steam": post("설명", [0, 1, 5, 6])}
        warnings = draft_warnings(posts, ranked=[{"candidate_id": 3}])
        self.assertEqual(len(warnings), 3)
        self.assertTrue(any("x draft uses fewer" in w for w in warnings))
        self.assertTrue(any("gambling-like" in w and "카지노" in w for w in warnings))
        self.assertTrue(any("not used" in w for w in warnings))
        posts["x"] = post("보스전과 무한 모드", [5, 6], trends=[3], x=True)
        self.assertEqual(draft_warnings(posts, ranked=[{"candidate_id": 3}]), [])
        game = {"release_status": "pre-release"}
        posts = {"instagram": post("🐧 출시 예정! 기대해 주세요", [0, 4]), "x": post("지금 플레이하세요" + "가" * 60, [5, 6], x=True),
                 "steam": post("곧 만나요", [0, 1])}
        warnings = draft_warnings(posts, ranked=[], game=game)
        self.assertEqual(len(warnings), 3, warnings)
        self.assertTrue(any("x draft does not say" in w for w in warnings))
        self.assertTrue(any("already released" in w for w in warnings))
        self.assertTrue(any("weighted characters" in w for w in warnings))

    def setUp(self):
        market = load(ROOT / "examples/market_insight.example.json")
        self.pool = insight_pool([CUSTOMER, market])
        self.market_ref = "market_agent:" + market["insights"][0]["insight_id"]

    def test_quote_numbers_need_enough_samples(self):
        def doc(n):
            return {"agent_name": "customer_agent", "insights": [{"insight_id": "a", "source_type": "human",
                    "marketing_eligible": True, "evidence": [{"type": "sample_size", "value": n}]}]}
        self.assertFalse(insight_pool([doc(4)])["customer_agent:a"]["quote_numbers_allowed"])
        self.assertTrue(insight_pool([doc(40)])["customer_agent:a"]["quote_numbers_allowed"])
        self.assertEqual(insight_pool([doc(4)])["customer_agent:a"]["allowed_usage"][0], "claim")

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
             patch("agents.marketing_agent.collect_reference_posts", return_value=(REFERENCES, [], [])), \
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
            draft_input = next(d for d in llm.inputs if "reference_posts" in d)      # 참고 글은 초안 단계에만 전달
            self.assertEqual(draft_input["reference_posts"],
                             [{"id": "naver_blog-1", "title": "디펜스 게임 후기", "snippet": "무과금으로도 충분히 즐길 수 있었어요"}])
            self.assertEqual(report["reference_posts"][0]["url"], "https://blog.naver.com/x/1")
            self.assertIn("naver_reference_posts", {s["name"] for s in report["data_sources"]})
            references = store.load_latest("references", required=True)     # 참고 글은 references/에 따로 저장
            self.assertEqual(references["agent_name"], "reference_collector")
            self.assertEqual(references["metrics"]["posts"][0]["snippet"], "무과금으로도 충분히 즐길 수 있었어요")
            self.assertEqual(report["inputs"]["references"]["run_id"], references["run_id"])
            with self.assertRaises(SchemaError):                                # 작성자 정보는 규격에서 거부
                bad = {**references, "metrics": {**references["metrics"],
                                                 "posts": [{**REFERENCES[0], "bloggername": "작성자"}]}}
                validate("references", bad)

            # 저장된 결과로 marketing 단계만 재실행(--cache: 트렌드도 저장소 latest 사용)
            llm2 = StubLLM(marketing_output(refs_hyp=["market_agent:mkt-hyp-01"]))
            self.assertEqual(self.run_main(root, llm2, ["--stage", "marketing", "--cache"]), 0)
            self.assertEqual(store.load_latest("marketing")["inputs"]["trends"]["run_id"], trends["run_id"])
            cached = store.load_latest("marketing")
            self.assertEqual(len(cached["reference_posts"]), 1)                     # --cache는 저장소의 참고 글 사용
            self.assertEqual(cached["inputs"]["references"]["run_id"], references["run_id"])

            # --send-discord: 에이전트가 초안을 저장한 뒤, 별도 전송 단계가 초안과 그 입력 run을 저장소에서 읽어 보낸다.
            hook = {"DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/1/token"}
            with patch("tools.discord_sender.send_discord_report", return_value={"drafts": "DISCORD_WEBHOOK_URL"}) as send, \
                 patch.dict("os.environ", hook):
                llm3 = StubLLM(marketing_output(refs_hyp=["market_agent:mkt-hyp-01"]))
                self.assertEqual(self.run_main(root, llm3, ["--stage", "marketing", "--cache", "--send-discord"]), 0)
            sent_draft = store.load_latest("marketing")
            self.assertEqual(send.call_args.args[1]["run_id"], sent_draft["run_id"])
            self.assertEqual(send.call_args.args[0]["run_id"], sent_draft["inputs"]["market"]["run_id"])
            self.assertEqual(send.call_args.args[3]["run_id"], sent_draft["inputs"]["trends"]["run_id"])
            # 웹훅 설정이 없으면 분석·LLM 호출 전에 멈춘다.
            no_hooks = {k: "" for k in ("DISCORD_WEBHOOK_URL", "DISCORD_WEBHOOK_MARKET", "DISCORD_WEBHOOK_CUSTOMER",
                                        "DISCORD_WEBHOOK_TRENDS", "DISCORD_WEBHOOK_DRAFTS")}
            with patch("main.LLM") as make_llm, patch.dict("os.environ", {**no_hooks, "STORAGE_BACKEND": "local"}):
                self.assertEqual(main.main(["--stage", "marketing", "--cache", "--send-discord"], root=root), 1)
            make_llm.assert_not_called()
            # 초안을 만든 뒤 트렌드 latest가 바뀌어도, 전송은 초안이 쓴 트렌드 run을 보낸다.
            store.save("trends", {**trends, "run_id": "trends-newer-run"})
            with patch("tools.discord_sender.send_discord_report") as send, patch.dict("os.environ", {**hook, "STORAGE_BACKEND": "local"}):
                self.assertEqual(main.main(["--stage", "discord"], root=root), 0)
            self.assertEqual(send.call_args.args[3]["run_id"], trends["run_id"])
            # 초안이 쓴 입력 run이 저장소에 없으면 다른 결과를 섞어 보내지 않고 멈춘다.
            missing = copy.deepcopy(sent_draft)
            missing["inputs"]["trends"]["run_id"] = "no-such-run"
            with patch("tools.discord_sender.send_discord_report") as send, patch.dict("os.environ", hook), \
                 self.assertRaises(ValueError):
                deliver_report(store, root, missing)
            send.assert_not_called()
            store.save("trends", trends)   # 이후 검증을 위해 latest를 원래 run으로 되돌림

            # 검토한 초안을 다시 만들지 않고 그대로 Discord로 보낸다(LLM 호출 없음).
            stored = store.load_latest("marketing")
            with patch("tools.discord_sender.send_discord_report") as send, patch("main.LLM") as make_llm, \
                 patch.dict("os.environ", {"STORAGE_BACKEND": "local"}):
                self.assertEqual(main.main(["--stage", "discord"], root=root), 0)
            make_llm.assert_not_called()
            self.assertEqual(send.call_args.args[1]["run_id"], stored["run_id"])
            self.assertEqual(send.call_args.args[3]["run_id"], trends["run_id"])   # 트렌드 결과도 함께 전달

            # 분야별 웹훅: 지정한 분야는 해당 채널로, 나머지는 기본 주소로 보낸다.
            hook = "https://discord.com/api/webhooks/{}/token"
            env = {"DISCORD_WEBHOOK_URL": hook.format("default"), "DISCORD_WEBHOOK_MARKET": hook.format("market"),
                   "DISCORD_WEBHOOK_DRAFTS": hook.format("drafts"), "DISCORD_WEBHOOK_CUSTOMER": "",
                   "DISCORD_WEBHOOK_TRENDS": ""}
            with patch("tools.discord_sender.http") as post, patch.dict("os.environ", env):
                routes = send_discord_report(market, stored, CUSTOMER, trends)
            self.assertEqual(routes, {"market": "DISCORD_WEBHOOK_MARKET", "customer": "DISCORD_WEBHOOK_URL",
                                      "trends": "DISCORD_WEBHOOK_URL", "drafts": "DISCORD_WEBHOOK_DRAFTS"})
            sent = [(c.args[0], json.dumps(c.kwargs["payload"]["embeds"], ensure_ascii=False)) for c in post.call_args_list]
            self.assertTrue(sent[0][0].endswith("/market/token") and "시장 분석" in sent[0][1])
            self.assertTrue(any(u.endswith("/drafts/token") and "Instagram" in t for u, t in sent))
            self.assertFalse(any("customer_agent:" in t for _, t in sent))       # 카드에는 추적용 ID를 넣지 않음
            for c in post.call_args_list:                                       # Discord 제한
                embeds = c.kwargs["payload"]["embeds"]
                self.assertLessEqual(len(embeds), 10)
                self.assertTrue(all(len(f["value"]) <= 1024 for e in embeds for f in e.get("fields", [])))
            self.assertTrue(all(c.kwargs["payload"]["allowed_mentions"] == {"parse": []} for c in post.call_args_list))
            # 주소가 하나라도 틀리면 아무것도 보내지 않는다.
            with patch("tools.discord_sender.http") as post, \
                 patch.dict("os.environ", {**env, "DISCORD_WEBHOOK_URL": "", "DISCORD_WEBHOOK_TRENDS": "http://evil.example/x"}):
                with self.assertRaises(ValueError):
                    send_discord_report(market, stored, CUSTOMER, trends)
            post.assert_not_called()

    def test_discord_413_splits_message_and_retries(self):
        from tools.discord_sender import _post_embeds
        sizes = []
        def fake_http(url, payload=None, **_):
            sizes.append(len(payload["embeds"]))
            if len(payload["embeds"]) > 2:
                raise RuntimeError("HTTP 413 at discord.com")
        cards = [{"title": str(i)} for i in range(5)]
        with patch("tools.discord_sender.http", side_effect=fake_http):
            _post_embeds("https://discord.com/api/webhooks/1/t", cards)
        self.assertEqual(sizes, [5, 2, 3, 1, 2])                         # 5 → 2 + 3 → (3 → 1 + 2)
        with patch("tools.discord_sender.http", side_effect=RuntimeError("HTTP 413 at discord.com")):
            with self.assertRaises(RuntimeError):                         # 카드 1개도 크면 오류
                _post_embeds("https://discord.com/api/webhooks/1/t", cards[:1])
        with patch("tools.discord_sender.http", side_effect=RuntimeError("HTTP 400 at discord.com")) as post:
            with self.assertRaises(RuntimeError):                         # 413 외 오류는 나누지 않음
                _post_embeds("https://discord.com/api/webhooks/1/t", cards)
            self.assertEqual(post.call_count, 1)

    def test_http_sends_korean_as_utf8(self):
        from tools import common
        captured = {}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"
        def fake_urlopen(request, timeout=None):
            captured["data"], captured["type"] = request.data, request.get_header("Content-type")
            return Response()
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            common.http("https://discord.com/api/webhooks/1/t", payload={"text": "한글"})
        self.assertIn("한글".encode("utf-8"), captured["data"])
        self.assertEqual(captured["type"], "application/json; charset=utf-8")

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


def test_market_opportunity_card_lists_positioning_and_hypotheses():
    from tools.discord_sender import opportunity_embeds
    market = {"metrics": {"playtime_findings": [{"app_id": 1, "finding": "1-5h 65%(23건)"}],
                          "positioning": [{"app_id": 1, "store_message": "s", "observed_feedback": "o", "match": "mismatch"}]},
              "insights": [{"insight_id": "mkt-hyp-01", "finding": "가설" * 300, "recommendation": "검증" * 300}] * 8}
    cards = opportunity_embeds(market, {1: "Game"})
    text = str(cards)
    assert "❌ 불일치" in text and "1-5h 65%" in text and "기회 가설 8" in text
    assert all(sum(len(f["name"]) + len(f["value"]) for f in c["fields"]) <= 5000 for c in cards)
