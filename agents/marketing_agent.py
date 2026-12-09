"""고객·시장 분석 결과와 트렌드로 마케팅 전략 및 채널별 홍보 초안을 생성하는 에이전트입니다.

입력: 저장소(local/S3)의 customer/latest.json, market/latest.json, trends(실시간 수집 또는 latest.json)
출력: 공통 규격 marketing_report (사용한 인사이트 ID·출처 기록) -> marketing/latest.json
모든 결과는 관리자 검토용 초안이며 자동 게시하지 않는다.
"""
from datetime import datetime, timezone

from tools.common import ROOT, load, save, now
from tools.keyword_ranker import rank_keywords
from tools.s3_storage import StorageError, new_run_id
from tools.schemas import NON_CLAIM_SOURCES, SCHEMA_VERSION, validate
from tools.trend_collector import build_trend_report, collect_trends

AGENT_NAME = "marketing_agent"
CHANNELS = ("instagram", "x", "steam")
ASSESS_PROMPT = (
    "Assess each trend candidate for promoting the given game. Extract ONLY a literal substring of its keyword/title. "
    "Return {'assessments':[{'candidate_id':integer,'keyword':string,'safe':boolean,'relevance':0-100,'customer_fit':0-100,'reason':string}]}. "
    "Reject unrelated, controversial, tragedy, political, harassment or misleading trends (safe=false). "
    "Video title candidates are not proven memes. expression_candidate rows are slang/meme candidates found in "
    "several popular videos (popularity_raw = number of videos); judge whether the expression fits a game post "
    "naturally and is safe for all ages. customer_fit means fit with the supplied customer/market insights "
    "(needs observed in reviews and playtests), NOT measured preference.")


def insight_pool(documents):
    """customer/market 문서의 인사이트를 '<agent>:<insight_id>' 참조로 평탄화한다."""
    pool = {}
    for doc in documents:
        if not doc:
            continue
        for item in doc["insights"]:
            ref = f"{doc['agent_name']}:{item['insight_id']}"
            claim_ok = item["marketing_eligible"] and item["source_type"] not in NON_CLAIM_SOURCES
            pool[ref] = {"ref": ref, "source_agent": doc["agent_name"], **item,
                         "allowed_usage": ["claim", "hypothesis", "targeting"] if claim_ok else ["hypothesis", "targeting"]}
    return pool


def market_positioning(market):
    """경쟁작 홍보 문구와 실제 리뷰 반응 비교(metrics.positioning)에 게임명을 붙여 전달한다."""
    metrics = market.get("metrics") or {}
    names = {g.get("app_id"): g.get("name") for g in metrics.get("games") or [] if isinstance(g, dict)}
    return [{"game": names.get(item.get("app_id"), str(item.get("app_id"))), **item}
            for item in metrics.get("positioning") or [] if isinstance(item, dict)]


def _voc_counts(summary):
    return [{k: item.get(k) for k in ("category", "sentiment", "review_count")} for item in summary or []]


def regional_market(market, language, regional_doc=None):
    """region 언어의 경쟁작 리뷰 분석을 참고용으로 모은다 (ref 인용 불가).

    - main_run_language_rows: market/latest.json의 language_analysis 중 해당 언어 행
    - language_run: 그 언어만 수집한 별도 실행(market_<language>/latest.json) 요약, 있으면
    """
    metrics = market.get("metrics") or {}
    names = {g.get("app_id"): g.get("name") for g in metrics.get("games") or [] if isinstance(g, dict)}
    rows = [{"game": names.get(r.get("app_id"), str(r.get("app_id"))), "review_count": r.get("review_count"),
             "recommendation_pct": r.get("recommendation_pct"), "voc_sample_count": r.get("voc_sample_count"),
             "voc_summary": _voc_counts(r.get("voc_summary"))}
            for r in metrics.get("language_analysis") or [] if isinstance(r, dict) and r.get("language") == language]
    language_run = None
    if regional_doc:
        m = regional_doc.get("metrics") or {}
        run_names = {g.get("app_id"): g.get("name") for g in m.get("games") or [] if isinstance(g, dict)}
        language_run = {"generated_at": regional_doc.get("generated_at"), "summary": regional_doc.get("summary"),
                        "review_count": m.get("review_count"), "voc_sample_n": m.get("voc_sample_n"),
                        "voc_by_game": {run_names.get(int(k), k) if str(k).isdigit() else k: _voc_counts(v)
                                        for k, v in (m.get("voc_by_game") or {}).items()},
                        "positioning": market_positioning(regional_doc),
                        "findings": [i.get("finding") for i in regional_doc.get("insights") or []][:15]}
    if not rows and not language_run:
        return None
    return {"language": language, "main_run_language_rows": rows, "language_run": language_run}


def input_ref(doc, location):
    if not doc:
        return None
    return {"agent_name": doc["agent_name"], "generated_at": doc["generated_at"], "run_id": doc.get("run_id"),
            "demo": doc["demo"], "location": location}


def normalize_posts(posts):
    clean = {}
    for channel in CHANNELS:
        post = dict(posts[channel])
        post["hashtags"] = ["#" + str(h).strip().lstrip("#").replace(" ", "") for h in post.get("hashtags", [])
                            if str(h).strip().lstrip("#")]
        for key in ("trend_candidate_ids", "insight_refs", "feature_refs"):
            post[key] = list(post.get(key, []))
        clean[channel] = post
    return clean


def resolve_used_insights(result, pool, game):
    """LLM이 인용한 인사이트를 검증하고 출처를 붙인다. 존재하지 않는 ID나 허용되지 않은 사용 방식은 거부한다."""
    feature_count = len(game.get("verified_features", []))
    cited = set(result["strategy"].get("insight_refs", [])) | set(result["target_audience"].get("insight_refs", []))
    for channel in CHANNELS:
        post = result["posts"][channel]
        cited |= set(post["insight_refs"])
        if any(type(i) is not int or not 0 <= i < feature_count for i in post["feature_refs"]):
            raise ValueError("Post cites a feature not listed in game_info.verified_features")
    usage = {}
    for item in result.get("used_insights", []):
        usage[item["ref"]] = item.get("usage", "hypothesis")
    for ref in cited:
        usage.setdefault(ref, "hypothesis")
    used = []
    for ref, how in sorted(usage.items()):
        if ref not in pool:
            raise ValueError(f"Unknown insight reference: {ref}")
        if how not in pool[ref]["allowed_usage"]:
            raise ValueError(f"{ref} cannot be used as {how}")
        used.append({"ref": ref, "insight_id": pool[ref]["insight_id"], "source_agent": pool[ref]["source_agent"],
                     "source_type": pool[ref]["source_type"], "usage": how})
    return used


def demo_content(pool):
    """오프라인 데모용 결정적 출력. 존재하는 인사이트만 인용한다."""
    def pick(*refs):
        return [r for r in refs if r in pool]
    claim = pick("customer_agent:cust-human-strategy-01")
    market = pick("market_agent:mkt-1-strategy-pos", "market_agent:mkt-1-difficulty-neg")
    return {
        "summary": "[DEMO] 전략 배치의 재미를 핵심 메시지로, 경쟁작 난이도 불만은 검증 과제로 분리한 가상 사례.",
        "target_audience": {"segment": "[DEMO] 전략·디펜스 장르 선호 PC 게이머", "rationale": "가상 고객·시장 인사이트 기반",
                            "insight_refs": claim + market[:1]},
        "strategy": {"message": "[DEMO] 매 웨이브 배치를 바꿔 보는 전략의 재미", "rationale": "사람 플레이테스트 긍정 반응(가상)",
                     "insight_refs": claim + market},
        "posts": {"instagram": {"text": "[DEMO] 한 웨이브만 더! 몰려오는 적에 맞서 전략을 시험해 보세요.",
                                "hashtags": ["#웨이브디펜스", "#시간순삭"], "trend_candidate_ids": [0],
                                "insight_refs": claim, "feature_refs": [0]},
                  "x": {"text": "[DEMO] 몇 웨이브까지 버틸 수 있을까요?", "hashtags": ["#전략게임"],
                        "trend_candidate_ids": [1], "insight_refs": [], "feature_refs": [0]},
                  "steam": {"text": "[DEMO] 적의 웨이브를 방어하는 PC 게임.", "hashtags": [],
                            "trend_candidate_ids": [], "insight_refs": [], "feature_refs": [0]}},
        "used_insights": [{"ref": r, "usage": "claim"} for r in claim] + [{"ref": r, "usage": "hypothesis"} for r in market],
    }


class TrendMarketingAgent:
    def __init__(self, llm=None, store=None):
        self.llm = llm
        self.store = store
        self.saved = None
        self.customer = None

    def _load_customer(self, root, demo, customer, warnings):
        if customer is not None:
            return validate("customer", customer), "provided"
        if self.store is None:
            warnings.append("Customer Agent result unavailable (no storage configured).")
            return None, None
        try:
            doc = self.store.load_latest("customer")
        except StorageError as exc:
            warnings.append(f"Customer Agent result unavailable: {exc}")
            return None, None
        if doc is None and demo:
            # 데모: 팀원 결과 대신 Mock JSON을 데모 전용 저장 위치에 넣어 S3/로컬 연동 흐름을 그대로 검증한다.
            self.store.save("customer", load(root/"examples/customer_insight.example.json"))
            doc = self.store.load_latest("customer")
        if doc is None:
            warnings.append(f"Customer Agent result not found at {self.store.latest_location('customer')}; "
                            "marketing uses competitor hypotheses only.")
            return None, None
        return doc, self.store.latest_location("customer")

    def _load_trends(self, root, mode, region, warnings):
        raw = root/("data/demo/raw" if mode == "demo" else "data/raw")
        if mode == "demo":
            from tools.demo import fixtures
            report = build_trend_report(fixtures()[2], region, demo=True)
            save(raw/"trends.json", report["metrics"]["candidates"])
        elif mode == "cache":
            report = self.store.load_latest("trends") if self.store else None
            if report is None:
                raise ValueError("No cached trends; run without --cache first")
            if report["metrics"].get("region") != region:
                raise ValueError("Cache region differs from requested region")
            warnings.append("Cached trends; verify age before publishing.")
            return report, self.store.latest_location("trends")
        else:
            rows, collect_warnings, failed = collect_trends(region, llm=self.llm, root=root)
            warnings.extend(collect_warnings)
            report = build_trend_report(rows, region, warnings=collect_warnings, failed=failed)
            save(raw/"trends.json", rows)
        location = None
        if self.store:
            saved = self.store.save("trends", report)
            location = saved["latest"] or saved["history"]
        return report, location

    def run(self, market=None, root=ROOT, mode="live", region="KR", customer=None):
        demo = mode == "demo"
        warnings = []
        output = root/("outputs/demo" if demo else "outputs")
        scoring = load(root/"config/keyword_scoring.json")

        market_location = "provided"
        if market is None:
            if self.store is None:
                raise ValueError("Market result or storage is required")
            market = self.store.load_latest("market", required=True)
            market_location = self.store.latest_location("market")
        validate("market", market)
        if bool(market.get("demo")) != demo:
            raise ValueError("Do not mix demo and real reports")
        language = (load(root/"config/region_languages.json") or {}).get(region.upper())
        regional_doc, regional_location = None, None
        if language and self.store:
            namespace = f"market_{language}"
            try:
                regional_doc = self.store.load_latest(namespace)
                regional_location = self.store.latest_location(namespace) if regional_doc else None
            except StorageError as exc:
                warnings.append(f"Ignored {namespace} result: {exc}")
        regional = regional_market(market, language, regional_doc) if language else None
        if not language:
            warnings.append(f"No review language mapped for region {region}; regional market context skipped.")
        elif not regional:
            warnings.append(f"No {language} review analysis for region {region}; run --stage market --language {language}.")
        customer, customer_location = self._load_customer(root, demo, customer, warnings)
        if customer and bool(customer.get("demo")) != demo:
            raise ValueError("Do not mix synthetic customer data into live marketing")
        self.customer = customer

        trend_report, trends_location = self._load_trends(root, mode, region, warnings)
        trends = trend_report["metrics"]["candidates"]
        if not demo:
            fresh, max_age = [], 3600 * scoring.get("max_trend_age_hours", 48)
            for t in trends:
                try:
                    age = (datetime.now(timezone.utc) - datetime.fromisoformat(t["collected_at"])).total_seconds()
                    if 0 <= age <= max_age:
                        fresh.append(t)
                except (KeyError, ValueError, TypeError):
                    pass
            if len(fresh) != len(trends):
                warnings.append("Expired or undated trend candidates excluded.")
            trends = fresh

        game = load(root/"config/game_info.json")
        if not demo and (not game.get("game_name") or game.get("placeholder")):
            raise ValueError("Edit config/game_info.json with verified game facts first")

        pool = insight_pool([customer, market])
        llm_insights = [{k: v for k, v in item.items() if k != "evidence"} for item in pool.values()]
        if demo:
            assessments = [{"candidate_id":0,"keyword":"시간 순삭","safe":True,"relevance":90,"customer_fit":85,"reason":"가상의 몰입형 표현"},
                           {"candidate_id":1,"keyword":"전략게임","safe":True,"relevance":100,"customer_fit":90,"reason":"가상 장르 관련 표현"}]
        elif trends:
            assessments = self.llm.json(ASSESS_PROMPT, {"game": game, "insights": llm_insights,
                "candidates": [{"candidate_id": i, **{k: v for k, v in t.items() if k != "evidence"}}
                               for i, t in enumerate(trends)]})["assessments"]
        else:
            assessments = []
            warnings.append("No fresh trends available; do not label generic hashtags as trending.")
        ranked = rank_keywords(trends, assessments, threshold=scoring.get("threshold", 70),
                               weights=scoring.get("weights"), min_relevance=scoring.get("min_relevance", 60))
        ranked = ranked[:scoring.get("top_k", 5)]

        if demo:
            result = demo_content(pool)
        else:
            prompt = (root/"prompts/marketing_prompt.txt").read_text(encoding="utf-8")
            result = self.llm.json(prompt, {"game": game, "insights": llm_insights,
                "market_summary": market["summary"], "market_positioning": market_positioning(market),
                "regional_market": regional,
                "customer_summary": customer["summary"] if customer else None,
                "ranked_trends": ranked})
        result["posts"] = normalize_posts(result["posts"])
        used = resolve_used_insights(result, pool, game)

        report = {
            "schema_version": SCHEMA_VERSION, "agent_name": AGENT_NAME, "generated_at": now(),
            "status": "success", "review_status": "draft_requires_human_review", "demo": demo, "run_id": new_run_id(),
            "region": region,
            "inputs": {"market": input_ref(market, market_location),
                       "regional_market": input_ref(regional_doc, regional_location),
                       "customer": input_ref(customer, customer_location),
                       "trends": input_ref(trend_report, trends_location or "collected")},
            "data_sources": [{"name": "market_agent", "type": "agent_result", "uri": market_location},
                             *([{"name": f"market_agent_{language}", "type": "agent_result", "uri": regional_location}]
                               if regional_doc else []),
                             *([{"name": "customer_agent", "type": "agent_result", "uri": customer_location}] if customer else []),
                             {"name": "trend_collector", "type": "agent_result", "uri": trends_location,
                              "record_count": len(trends)},
                             {"name": "game_info", "type": "file", "uri": "config/game_info.json"}],
            "summary": str(result.get("summary", "")),
            "target_audience": result["target_audience"], "strategy": result["strategy"],
            "keyword_scoring": {k: scoring.get(k) for k in ("weights", "min_relevance", "threshold", "top_k")},
            "ranked_keywords": ranked, "posts": result["posts"], "used_insights": used,
            "warnings": warnings,
            "limitations": ["Draft for human review; do not auto-publish.",
                            "Competitor insights are hypotheses, not verified strengths of our game.",
                            "AI playtest results are not customer satisfaction.",
                            *(["Demo data is synthetic."] if demo else [])],
        }
        validate("marketing", report)
        save(output/"marketing_report.json", report)
        save(output/"sns_posts.json", report["posts"])
        if self.store:
            self.saved = self.store.save("marketing", report)
        return report
