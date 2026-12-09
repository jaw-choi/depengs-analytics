"""Steam 게임과 리뷰를 수집·분석해 공통 규격(market_insight)의 시장 인사이트를 생성하는 에이전트입니다.

흐름: 수집 -> Python 정량 지표 -> LLM VOC 분류 -> 규칙 기반 인사이트 + LLM 가설 -> 스키마 검증 -> 저장
"""
from collections import defaultdict

from tools.common import ROOT, load, save, now
from tools.s3_storage import market_namespace, new_run_id
from tools.schemas import SCHEMA_VERSION, validate
from tools.steam_collector import REVIEWS_URL, get_game_details, get_game_reviews
from tools.review_analyzer import clean_reviews, calculate_review_stats, sample_reviews, classify_review_voc, summarize_voc, write_csv

AGENT_NAME = "market_agent"
MIN_MENTIONS = 2      # 규칙 기반 인사이트로 올릴 최소 언급 리뷰 수
TOP_PER_SIDE = 3      # 게임별 강점/약점 각각 최대 개수


def _pct(part, whole):
    return round(100 * part / whole, 2) if whole else None


def build_voc_insights(games, rows, selected, labels, categories):
    """경쟁 게임별 VOC 강점(positive)/약점(negative)을 Python 수치로 계산해 공통 insight로 만든다."""
    names = {g["app_id"]: g.get("name", str(g["app_id"])) for g in games}
    recommended = {(r["app_id"], str(r["review_id"])): r["recommended"] for r in rows}
    sample_n = defaultdict(int)
    for r in selected:
        sample_n[r["app_id"]] += 1
    grouped = defaultdict(set)
    for label in labels:
        if label["sentiment"] in ("positive", "negative") and label["category"] != "Other":
            grouped[(label["app_id"], label["category"], label["sentiment"])].add(str(label["review_id"]))
    insights = []
    for app_id in sorted(sample_n):
        for sentiment in ("positive", "negative"):
            items = sorted(((cat, ids) for (a, cat, s), ids in grouped.items() if a == app_id and s == sentiment),
                           key=lambda item: (-len(item[1]), item[0]))
            for category, ids in [item for item in items if len(item[1]) >= MIN_MENTIONS][:TOP_PER_SIDE]:
                n, k = sample_n[app_id], len(ids)
                rec = [recommended[(app_id, rid)] for rid in ids if (app_id, rid) in recommended]
                label = categories.get(category, category) if isinstance(categories, dict) else category
                side = "강점" if sentiment == "positive" else "약점"
                insights.append({
                    "insight_id": f"mkt-{app_id}-{category.lower()}-{sentiment[:3]}",
                    "source_type": "competitor_review",
                    "category": category,
                    "sentiment": sentiment,
                    "finding": f"{names[app_id]}: VOC 표본 {n}건 중 {k}건({_pct(k, n)}%)이 {label}({category})을(를) "
                               f"{'긍정' if sentiment == 'positive' else '부정'}적으로 언급 (경쟁작 {side} 후보)",
                    "evidence": [
                        {"type": "metric", "value": k, "description": "mention_review_count", "app_id": app_id},
                        {"type": "sample_size", "value": n, "description": "voc_sample_reviews", "app_id": app_id},
                        {"type": "metric", "value": _pct(sum(rec), len(rec)),
                         "description": "recommendation_pct_among_mentioning_reviews", "app_id": app_id},
                        *({"type": "review_id", "value": rid, "app_id": app_id} for rid in sorted(ids)[:5]),
                    ],
                    "recommendation": (f"자사 게임의 {label} 요소를 메시지 가설로 두고 플레이테스트로 검증"
                                       if sentiment == "positive" else
                                       f"{label} 불만을 자사 플레이테스트에서 점검(해결했다고 단정해 홍보하지 않음)"),
                    "marketing_eligible": False,
                })
    return insights


def convert_llm_hypotheses(result, selected, categories, report=None):
    """LLM이 제시한 시장 가설을 공통 insight로 변환한다.

    표본에 없는 근거 리뷰 ID는 버리고, 유효한 근거가 하나도 없거나 목록 밖 카테고리를 쓴 가설은
    통째로 버린다. 버린 건수는 report(dict)에 남긴다.
    """
    report = {} if report is None else report
    report.update(dropped_evidence=0, dropped_hypotheses=0)
    valid = {(r["app_id"], str(r["review_id"])) for r in selected}
    insights = []
    for item in result.get("hypotheses") or []:
        if not isinstance(item, dict):
            report["dropped_hypotheses"] += 1
            continue
        evidence = []
        for ev in item.get("evidence") or []:
            try:
                pair = (int(ev["app_id"]), str(ev["review_id"]))
            except (KeyError, TypeError, ValueError):
                pair = None
            if pair not in valid:
                report["dropped_evidence"] += 1
                continue
            evidence.append({"type": "review_id", "value": pair[1], "app_id": pair[0]})
        if not evidence or item.get("category") not in categories or not item.get("finding"):
            report["dropped_hypotheses"] += 1
            continue
        n = len(insights) + 1
        insights.append({"insight_id": f"mkt-hyp-{n:02d}", "source_type": "competitor_review",
                         "category": item["category"], "sentiment": item.get("sentiment", "neutral"),
                         "finding": str(item["finding"]), "evidence": evidence,
                         "recommendation": str(item.get("recommendation", "")), "marketing_eligible": False})
    return insights


class MarketIntelligenceAgent:
    """Bounded orchestration: collection -> metrics -> LLM classification -> synthesis."""
    def __init__(self, llm=None, store=None):
        self.llm = llm
        self.store = store
        self.saved = None

    def run(self, root=ROOT, mode="live", limit=200, sample=50, language="all"):
        demo = mode == "demo"
        # A single-language run keeps its own files and storage namespace (e.g. *_koreana, market_koreana).
        suffix = "" if language in (None, "", "all") else f"_{language}"
        raw, processed, output = root/"data/raw", root/"data/processed", root/"outputs"
        if demo:
            raw, processed, output = root/"data/demo/raw", root/"data/demo/processed", root/"outputs/demo"
            from tools.demo import fixtures
            games, reviews, _ = fixtures()
            save(raw/"steam_games.json",games)
            save(raw/"steam_reviews.json",reviews)
        elif mode == "cache":
            games, reviews = load(raw/f"steam_games{suffix}.json"), load(raw/f"steam_reviews{suffix}.json")
            if not games or any(g.get("demo") for g in games):
                raise ValueError("Cache must contain real game data")
        else:
            games, reviews = [], []
            for config in load(root/"config/competitors.json"):
                game = get_game_details(config["app_id"], config.get("fallback"))
                game["selection_reason"] = config.get("selection_reason")
                games.append(game)
                batch = get_game_reviews(config["app_id"], limit, language)
                if not batch and not suffix:
                    raise ValueError(f"No reviews for app {config['app_id']}")
                reviews.extend(batch)
            save(raw/f"steam_games{suffix}.json", games)
            save(raw/f"steam_reviews{suffix}.json", reviews)
        rows = clean_reviews(reviews)
        if not rows:
            raise ValueError("No usable reviews")
        categories = load(root/"config/voc_categories.json")
        statistics = calculate_review_stats(rows)
        sampling = load(root/"config/review_sampling.json") or {}
        sampling_report = {}
        selected = sample_reviews(rows, sample, min_chars=int(sampling.get("min_text_chars", 0)),
                                  min_chars_by_language=sampling.get("min_text_chars_by_language") or {},
                                  min_negative=int(sampling.get("min_negative_per_game", 0)), report=sampling_report)
        if not selected:
            raise ValueError(f"No reviews left for VOC sampling (min_text_chars={sampling.get('min_text_chars')})")
        label_quality = {}
        labels = classify_review_voc(selected, categories, self.llm, demo, label_quality)
        write_csv(processed/f"reviews{suffix}.csv", rows, ["app_id","review_id","text","recommended","playtime_minutes","created_at","language","votes_up","source_url"])
        write_csv(processed/f"classified_reviews{suffix}.csv",labels,["app_id","review_id","category","sentiment"])

        language_analysis = []
        for app_id, game_rows in sorted({g["app_id"]: [r for r in rows if r["app_id"] == g["app_id"]] for g in games}.items()):
            game_labels = [label for label in labels if label["app_id"] == app_id]
            for language_code in sorted({r.get("language") or "unknown" for r in game_rows}):
                language_rows = [r for r in game_rows if (r.get("language") or "unknown") == language_code]
                language_ids = {str(r["review_id"]) for r in language_rows}
                language_labels = [label for label in game_labels if str(label["review_id"]) in language_ids]
                language_analysis.append({"app_id": app_id, "language": language_code,
                    "review_count": len(language_rows),
                    "recommendation_pct": round(100 * sum(r["recommended"] for r in language_rows) / len(language_rows), 2),
                    "voc_sample_count": len({str(label["review_id"]) for label in language_labels}),
                    "voc_summary": summarize_voc(language_labels)})

        raw_ids = [(r.get("app_id"), r.get("review_id")) for r in reviews]
        metrics = {
            "games": games,
            "review_count": len(rows),
            "collected_review_count": len(reviews),
            "duplicate_rate_pct": _pct(len(raw_ids) - len(set(raw_ids)), len(raw_ids)),
            "excluded_review_count": len(reviews) - len(rows),
            "statistics": statistics,
            "review_language_filter": language or "all",
            "sampling_method": "recent reviews across all languages; reviews shorter than min_chars letters/digits skipped; seeded random VOC subset per game and language; positive picks swapped for negatives up to min_negative (max half the game sample)",
            "sampling": sampling_report,
            "voc_sample_n": len(selected),
            "voc_sample_by_game": {str(g["app_id"]): sum(r["app_id"]==g["app_id"] for r in selected) for g in games},
            "voc_label_count": len(labels),
            "voc_label_quality": label_quality,
            "voc_summary": summarize_voc(labels),
            "voc_by_game": {str(g["app_id"]): summarize_voc([l for l in labels if l["app_id"] == g["app_id"]]) for g in games},
            "review_language": sorted({r.get("language") or "unknown" for r in rows}),
            "language_analysis": language_analysis,
            "language_analysis_note": "Steam exposes review language, not reviewer country. Language is only a rough proxy for region; group sizes and recent-review sampling can differ.",
        }
        insights = build_voc_insights(games, rows, selected, labels, categories)
        with_reviews = {r["app_id"] for r in rows}
        no_reviews = [g.get("name", str(g["app_id"])) for g in games if g["app_id"] not in with_reviews]
        limitations = ["Recent review sample, not representative of all Steam users.",
                       "VOC sample is not proportional: short reviews are skipped and negative reviews may be over-sampled, so VOC counts are not recommendation rates.",
                       "Multiple aspect labels per review; category counts may exceed sample size.",
                       "Playtime/recommendation association is not causal.",
                       "Competitor findings are marketing hypotheses, not verified strengths of our game.",
                       "Demo data is synthetic." if demo else "Sentiment labels require human validation."]
        if no_reviews:
            limitations.append(f"No {language} reviews for: {', '.join(no_reviews)}.")
        if demo:
            summary = "[DEMO] 전략과 성장 요소에 긍정, 난이도에 부정 반응이 반복되는 가상 사례."
            metrics["positioning"] = []
        else:
            prompt = (root/"prompts/market_prompt.txt").read_text(encoding="utf-8")
            result = self.llm.json(prompt, {
                "categories": categories,
                "games": [{k: g.get(k) for k in ("app_id", "name", "description", "genres", "price", "release_date")} for g in games],
                "statistics": statistics, "voc_summary": metrics["voc_summary"], "voc_by_game": metrics["voc_by_game"],
                "language_analysis": language_analysis, "computed_insights": insights,
                "review_evidence": [{"app_id": r["app_id"], "review_id": r["review_id"], "text": r["text"][:500]} for r in selected[:20]]})
            summary = str(result.get("summary", ""))
            metrics["positioning"] = result.get("positioning", [])
            hypothesis_quality = {}
            insights += convert_llm_hypotheses(result, selected, categories, hypothesis_quality)
            metrics["hypothesis_quality"] = hypothesis_quality
            limitations += [str(x) for x in result.get("limitations", [])]

        report = {
            "schema_version": SCHEMA_VERSION, "agent_name": AGENT_NAME, "generated_at": now(),
            "status": "success", "demo": demo, "run_id": new_run_id(),
            "data_sources": [
                {"name": "steam_store_appdetails", "type": "mock" if demo else "api",
                 "uri": None if demo else "https://store.steampowered.com/api/appdetails", "record_count": len(games)},
                {"name": "steam_user_reviews", "type": "mock" if demo else "api",
                 "uri": None if demo else REVIEWS_URL, "record_count": len(rows)},
            ],
            "summary": summary, "metrics": metrics, "insights": insights, "limitations": limitations,
        }
        validate("market", report)
        save(output/f"market_insight{suffix}.json", report)
        if self.store:
            self.saved = self.store.save(market_namespace(language), report)
        return report
