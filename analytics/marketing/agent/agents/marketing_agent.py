"""고객·시장 분석 결과와 트렌드로 마케팅 전략 및 채널별 홍보 초안을 생성하는 에이전트입니다.

입력: 저장소(local/S3)의 customer/latest.json, market/latest.json, trends(실시간 수집 또는 latest.json),
      네이버 카페·블로그 참고 글(포스팅 구성·말투 참고용, tools/reference_posts.py)
참고 글 수집 결과는 저장소 references/에 따로 저장한다(유행 표현 자료인 trends/와 구분).
출력: 공통 규격 marketing_report (사용한 인사이트 ID·출처 기록) -> marketing/latest.json
모든 결과는 관리자 검토용 초안이며 자동 게시하지 않는다.
"""
import copy
import re
from datetime import datetime, timezone

from tools.common import ROOT, load, save, now
from tools.keyword_ranker import rank_keywords
from tools.s3_storage import StorageError, new_run_id
from tools.schemas import NON_CLAIM_SOURCES, SCHEMA_VERSION, validate
from tools.reference_posts import (build_reference_report, collect_reference_posts, copied_phrases,
                                   load_config as reference_config)
from tools.trend_collector import build_trend_report, collect_trends

AGENT_NAME = "marketing_agent"
CHANNELS = ("instagram", "x", "steam")
ASSESS_PROMPT = (
    "Assess each trend candidate for promoting the given game. Extract ONLY a literal substring of its keyword/title. "
    "Return {'assessments':[{'candidate_id':integer,'keyword':string,'safe':boolean,'relevance':0-100,'customer_fit':0-100,'reason':string}]}. Write reason in Korean. "
    "Reject unrelated, controversial, tragedy, political, harassment or misleading trends (safe=false). "
    "Video title candidates are not proven memes. expression_candidate rows are slang/meme candidates found in "
    "several popular videos (popularity_raw = number of videos); judge whether the expression fits a game post "
    "naturally and is safe for all ages. customer_fit means fit with the supplied customer/market insights "
    "(needs observed in reviews and playtests), NOT measured preference.")


EXPRESSION_PROMPT = (
    "Review slang/expression candidates collected from titles and comments of Korean YouTube videos "
    "(genre-search videos or popular videos), for use in a promotional post for the given upcoming game. "
    "The candidates are not claims about this game; judge only "
    "whether each expression can be used naturally and safely in a positive game promo sentence. "
    "Return {'reviews':[{'candidate_id':integer,'keyword':string,'safe':boolean,'usable':0-100,'tone_fit':0-100,"
    "'duplicate_of':string|null,'meaning_check':string,'reason':string}]} with one review per candidate. "
    "keyword must be the candidate keyword exactly. safe=false for offensive, mocking, sexual, political, "
    "negative-meaning or age-inappropriate expressions. usable = how naturally it fits a positive promo sentence "
    "about a game. tone_fit = fit with the game's tone and target players. duplicate_of = the keyword of another "
    "candidate in this list that is the same expression (e.g. a transliteration or spelling variant), choosing the "
    "more recognizable one as the original; otherwise null. meaning_check: Korean, one sentence, whether the given "
    "meaning looks right or needs caution. reason: Korean, one sentence.")


def review_expressions(trends, reviews, config=None, preferred=(), weights=None):
    """유행 표현 후보를 '게임 홍보 문장에 자연스럽고 안전하게 쓸 수 있는가'로 고른다.

    reviews: EXPRESSION_PROMPT 응답. config: keyword_scoring.json의 expressions 항목.
    preferred: 사람이 고른 표현(marketing_draft.json의 preferred_expressions). 이번 수집에 실제로 있고
    안전하다고 평가된 경우에만 선택하고 초안에 반드시 쓰게 한다. 없으면 쓰지 않고 경고만 남긴다.
    반환: (ranked, review_rows, required, warnings)
    """
    config = {"min_usable": 60, "threshold": 60, "top_k": 5, **(config or {})}
    ids = {i for i, t in enumerate(trends) if t.get("trend_type") == "expression_candidate"}
    by_id = {}
    for item in reviews or []:
        if isinstance(item, dict) and item.get("candidate_id") in ids:
            by_id.setdefault(item["candidate_id"], item)
    # 같은 말 묶기: 서로를 같은 말로 지목하면(GOAT <-> 고트) 등장 영상이 많은 쪽, 같으면 먼저 수집된 쪽을 남긴다.
    keyword_id = {trends[i]["keyword"].casefold(): i for i in ids}
    def videos(i):
        try:
            return int(trends[i].get("popularity_raw") or 0)
        except ValueError:
            return 0
    duplicate = {}
    for i, item in by_id.items():
        target = keyword_id.get(str(item.get("duplicate_of") or "").casefold())
        if target is None or target == i:
            continue
        mutual = keyword_id.get(str(by_id.get(target, {}).get("duplicate_of") or "").casefold()) == i
        if mutual and (videos(i), -i) > (videos(target), -target):
            continue
        duplicate[i] = trends[target]["keyword"]
    assessments = []
    for i, item in by_id.items():
        try:
            usable, tone = float(item.get("usable", 0)), float(item.get("tone_fit", 0))
        except (TypeError, ValueError):
            continue
        assessments.append({"candidate_id": i, "keyword": trends[i]["keyword"],
                            "safe": item.get("safe") is True and i not in duplicate,
                            "relevance": max(0.0, min(100.0, usable)), "customer_fit": max(0.0, min(100.0, tone)),
                            "reason": str(item.get("reason", ""))})
    ranked = rank_keywords(trends, assessments, threshold=config["threshold"], weights=weights,
                           min_relevance=config["min_usable"])[:config["top_k"]]
    chosen = {r["candidate_id"] for r in ranked}
    warnings, required = [], []
    for wanted in preferred or ():
        match = next((i for i in sorted(ids) if trends[i]["keyword"].casefold() == str(wanted).casefold()), None)
        if match is None:
            warnings.append(f"Preferred expression '{wanted}' was not collected this run; not used.")
            continue
        if by_id.get(match, {}).get("safe") is not True:
            warnings.append(f"Preferred expression '{wanted}' was judged unsafe or not reviewed; not used.")
            continue
        if match not in chosen:
            forced = rank_keywords(trends, [{**a, "safe": True} for a in assessments if a["candidate_id"] == match],
                                   threshold=0, weights=weights, min_relevance=0)
            ranked = [*forced, *ranked]
            chosen.add(match)
        required.append(trends[match]["keyword"])
    for row in ranked:
        row["preferred"] = row["keyword"] in required
    rows = []
    for i in sorted(ids):
        item, t = by_id.get(i, {}), trends[i]
        rows.append({"candidate_id": i, "keyword": t["keyword"], "meaning": t.get("meaning"),
                     "videos": t.get("popularity_raw"), "evidence_urls": [e.get("url") for e in (t.get("evidence") or [])][:2],
                     "safe": item.get("safe"), "usable": item.get("usable"), "tone_fit": item.get("tone_fit"),
                     "duplicate_of": duplicate.get(i), "meaning_check": item.get("meaning_check"),
                     "reason": item.get("reason"), "selected": i in chosen, "preferred": t["keyword"] in required})
    rows.sort(key=lambda r: (not r["selected"], -(float(r["usable"]) if isinstance(r["usable"], (int, float)) else -1)))
    return ranked, rows, required, warnings


def _sample_size(item):
    for ev in item.get("evidence") or []:
        if ev.get("type") == "sample_size":
            try:
                return int(float(ev.get("value")))
            except (TypeError, ValueError):
                return None
    return None


def insight_pool(documents, min_quote_sample=30):
    """customer/market 문서의 인사이트를 '<agent>:<insight_id>' 참조로 평탄화한다.

    quote_numbers_allowed: 표본이 min_quote_sample 이상일 때만 점수·비율 같은 수치를 홍보 문구에 옮겨 쓸 수 있다.
    """
    pool = {}
    for doc in documents:
        if not doc:
            continue
        for item in doc["insights"]:
            ref = f"{doc['agent_name']}:{item['insight_id']}"
            claim_ok = item["marketing_eligible"] and item["source_type"] not in NON_CLAIM_SOURCES
            size = _sample_size(item)
            pool[ref] = {"ref": ref, "source_agent": doc["agent_name"], **item,
                         "allowed_usage": ["claim", "hypothesis", "targeting"] if claim_ok else ["hypothesis", "targeting"],
                         "sample_size": size, "quote_numbers_allowed": bool(claim_ok and size is not None and size >= min_quote_sample)}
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


INLINE_HASHTAG = re.compile(r"(?<![\w&])#([^\s#]+)")
TRAILING_HASHTAGS = re.compile(r"(?:\s*(?<![\w&])#[^\s#]+)+\s*$")
# 사행성으로 읽힐 수 있는 표현. 게시물에 나오면 담당자 검토 경고를 남긴다(자동으로 지우지는 않음).
SENSITIVE_TERMS = ("카지노", "도박", "베팅", "배팅", "잭팟", "올인", "티켓을 걸", "골드를 불리", "🎲", "🎰")
MIN_FEATURES_PER_POST = 2
X_LIMIT = 280
PRE_RELEASE = re.compile(r"출시\s*(될|할)?\s*예정|곧\s*(\S+\s*){0,2}?(만나|만날|출시|찾아)|출시를\s*(앞|기대)|coming soon")
# 설문·평가 수치나 '유저 평가'처럼 고객 반응을 공개적으로 주장하는 표현
SURVEY_NUMBER = re.compile(r"\d+(\.\d+)?\s*점|\d+(\.\d+)?\s*%")
# 응답 수와 관계없이 내부 테스트를 공개 평가처럼 부풀리는 표현(프롬프트에서 금지).
INFLATED_CLAIM = re.compile(r"실제\s*(플레이어|유저|이용자)|많은\s*(플레이어|유저)|긍정적(인)?\s*평가|호평|극찬|입증|검증된\s*재미")
SURVEY_CLAIM = re.compile(r"\d+(\.\d+)?\s*(점|%|퍼센트)|만족도|설문|플레이어\s*평가|유저\s*평가|높은\s*평가|호평")
RELEASED_WORDS = ("지금 플레이", "지금 구매", "지금 다운로드", "지금 바로 플레이", "구매하세요")


# 채널별 최소 분량. instagram/steam은 글자 수, x는 X 가중 글자 수(본문+해시태그).
MIN_LENGTH = {"instagram": 300, "x": 180, "steam": 500}


def post_length(channel, post):
    return x_length(" ".join([post["text"], *post["hashtags"]])) if channel == "x" else len(post["text"])


MAX_REVISIONS = 2


def _banned_patterns():
    path = ROOT/"config/trend_expressions.json"
    patterns = (load(path) or {}).get("exclude_expression_patterns") or [] if path.exists() else []
    return [re.compile(p) for p in patterns]


def fixable_issues(posts, game=None, required=(), quote_ok=True, references=(), min_copy_chars=15):
    """LLM에게 다시 쓰게 할 수 있는 문제 목록(한국어 지시문). 비어 있으면 고칠 것이 없다.
    quote_ok=False면 표본이 충분한 고객 인사이트가 없으므로 설문 수치·평가 주장을 쓰면 안 된다."""
    issues = []
    for channel in CHANNELS:
        if posts[channel].get("llm_slang"):
            issues.append(f"{channel}: 수집되지 않은 유행어({', '.join(posts[channel]['llm_slang'])}) 삭제. "
                          "유행어는 ranked_trends에 있는 표현만 쓸 것")
        hit = next((m.group(0) for p in _banned_patterns() for m in [p.search(posts[channel]["text"])] if m), None)
        if hit:
            issues.append(f"{channel}: 비속어로 읽힐 수 있는 표현('{hit}') 삭제")
    for channel in CHANNELS if quote_ok else ():
        number = SURVEY_NUMBER.search(posts[channel]["text"])
        if number and "테스트" not in posts[channel]["text"]:
            issues.append(f"{channel}: 설문 수치('{number.group(0)}')를 쓸 때는 '내부 테스트에서'처럼 출처를 밝히고, "
                          "'이미 인정받은'처럼 공개 평가로 부풀리지 말 것")
    for channel in CHANNELS if not quote_ok else ():
        found = SURVEY_CLAIM.search(posts[channel]["text"])
        if found:
            issues.append(f"{channel}: 설문 수치나 '평가·만족도' 주장('{found.group(0)}') 삭제. 응답 수가 적은 내부 테스트 결과라 "
                          "공개 홍보에 수치나 평가로 쓸 수 없음. 기능 설명으로 바꿀 것")
    social = " ".join(posts[c]["text"] + " " + " ".join(posts[c]["hashtags"]) for c in ("instagram", "x")).casefold()
    for expression in required or ():
        if expression.casefold() not in social:
            issues.append(f"instagram 또는 x: 지정된 유행 표현 '{expression}'을 본문에 자연스럽게 넣고 trend_candidate_ids에 기록할 것")
    for channel in CHANNELS:
        found = INFLATED_CLAIM.search(posts[channel]["text"])
        if found:
            issues.append(f"{channel}: 내부 테스트를 공개 평가처럼 부풀리는 표현('{found.group(0)}') 삭제. "
                          "평가·반응 대신 검증된 기능 설명으로 바꿀 것")
    for channel, phrase in copied_phrases(posts, references, min_copy_chars, (game or {}).get("verified_features") or ()):
        issues.append(f"{channel}: 참고 글(reference_posts)의 문장을 그대로 옮긴 부분('{phrase}')을 우리 게임에 맞게 새로 쓸 것")
    pre_release = (game or {}).get("release_status") == "pre-release"
    for channel in CHANNELS:
        post = posts[channel]
        length, lowered = post_length(channel, post), post["text"].lower()
        if length < MIN_LENGTH.get(channel, 0):
            issues.append(f"{channel}: 분량 부족(지금 {length}자, {MIN_LENGTH[channel]}자 이상)")
        if channel == "x" and length > X_LIMIT:
            issues.append(f"x: X 가중 글자 수 초과(지금 {length}, 해시태그 포함 {X_LIMIT} 이하로 줄일 것)")
        found = [t for t in SENSITIVE_TERMS if t in post["text"] or any(t in h for h in post["hashtags"])]
        if found:
            issues.append(f"{channel}: 사행성으로 읽힐 수 있는 표현({', '.join(found)}) 삭제. 카드 미니게임은 빼거나 '카드 미니게임'이라고만 쓸 것")
        if pre_release and not PRE_RELEASE.search(lowered):
            issues.append(f"{channel}: 출시 예정 게임임을 알리는 문구 추가")
        if pre_release and any(w in lowered for w in RELEASED_WORDS):
            issues.append(f"{channel}: 이미 출시된 것처럼 읽히는 문구 삭제")
    return issues


def resolve_takeaways(result, references):
    """LLM이 적은 reference_takeaways와 post_angles를 검증한다. 참고 글에 없는 id는 버리고, 근거가 남지 않은 점은
    통째로 버린다. post_angles는 남은 점의 번호만 인정한다. 반환: (takeaways, angles, 경고 목록)."""
    known = {r["id"] for r in references}
    raw = result.get("reference_takeaways") or []
    kept, index_map, warnings = [], {}, []
    for i, item in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(item, dict) or not str(item.get("point", "")).strip():
            continue
        ids = [x for x in dict.fromkeys(str(r) for r in item.get("reference_ids") or []) if x in known]
        if ids:
            index_map[i] = len(kept)
            kept.append({"point": str(item["point"]).strip(), "reference_ids": ids})
    if references and len(kept) < len(raw if isinstance(raw, list) else []):
        warnings.append(f"Dropped {len(raw) - len(kept)} reference takeaway(s) without valid reference ids.")
    angles = {}
    for channel, value in (result.get("post_angles") or {}).items() if isinstance(result.get("post_angles"), dict) else ():
        if channel in ("instagram", "x") and isinstance(value, int) and value in index_map:
            angles[channel] = index_map[value]
    if references and set(angles) != {"instagram", "x"}:
        warnings.append("Instagram/X drafts did not record a reference takeaway angle (post_angles).")
    return kept, angles, warnings


def drop_unused_trends(posts, ranked):
    """게시물이 쓴다고 표시한 트렌드가 본문에 실제로 없으면 표시를 지우고 경고를 돌려준다."""
    keywords = {k["candidate_id"]: str(k["keyword"]) for k in ranked}
    warnings = []
    for channel in CHANNELS:
        post = posts[channel]
        kept = [i for i in post["trend_candidate_ids"]
                if i in keywords and keywords[i].lower() in (post["text"] + " " + " ".join(post["hashtags"])).lower()]
        removed = [keywords.get(i, str(i)) for i in post["trend_candidate_ids"] if i not in kept]
        if removed:
            warnings.append(f"{channel} draft listed trends not found in its text ({', '.join(removed)}); removed from trend_candidate_ids.")
        post["trend_candidate_ids"] = kept
    return warnings


def x_length(text):
    """X(트위터)의 가중 글자 수 근사치: 라틴 문자 등은 1, 한글·한자·이모지 등은 2. 이모지 변형 선택자는 세지 않는다."""
    total = 0
    for ch in text:
        cp = ord(ch)
        if cp == 0xFE0F:
            continue
        light = cp <= 0x10FF or 0x2000 <= cp <= 0x200D or 0x2010 <= cp <= 0x201F or 0x2032 <= cp <= 0x2037
        total += 1 if light else 2
    return total


def normalize_posts(posts):
    """해시태그를 hashtags 목록으로만 관리한다. 본문에 섞인 #태그는 목록으로 옮기고,
    Steam 설명에는 해시태그를 쓰지 않으므로 모두 뺀다."""
    clean = {}
    for channel in CHANNELS:
        post = dict(posts[channel])
        text = str(post.get("text", "")).rstrip()
        # 끝에 몰아 붙인 해시태그만 목록으로 옮긴다. 문장 중간의 #단어는 문장이 깨지지 않게 #만 뗀다.
        trailing = TRAILING_HASHTAGS.search(text)
        inline = INLINE_HASHTAG.findall(trailing.group(0)) if trailing else []
        if trailing:
            text = text[:trailing.start()]
        text = INLINE_HASHTAG.sub(r"\1", text)
        post["text"] = "\n".join(re.sub(r"[ \t]{2,}", " ", line).rstrip() for line in text.strip().splitlines()).strip()
        tags = []
        for h in [*post.get("hashtags", []), *inline]:
            tag = "#" + str(h).strip().lstrip("#").replace(" ", "")
            if tag != "#" and tag not in tags:
                tags.append(tag)
        post["hashtags"] = [] if channel == "steam" else tags
        for key in ("trend_candidate_ids", "insight_refs", "feature_refs"):
            post[key] = list(post.get(key, []))
        body = (post["text"] + " " + " ".join(post["hashtags"])).casefold()
        post["llm_slang"] = [w for w in dict.fromkeys(str(x).strip() for x in post.get("llm_slang") or [])
                             if w and w.casefold().lstrip("#") in body]
        clean[channel] = post
    return clean


def draft_warnings(posts, ranked, game=None, quote_ok=True, references=(), min_copy_chars=15):
    """초안 품질 점검. 규칙 위반은 아니지만 담당자가 봐야 할 점을 경고로 남긴다."""
    warnings = [f"{channel} draft copies a reference post ('{phrase}'); rewrite before use."
                for channel, phrase in copied_phrases(posts, references, min_copy_chars,
                                                      (game or {}).get("verified_features") or ())]
    for channel in CHANNELS if not quote_ok else ():
        found = SURVEY_CLAIM.search(posts[channel]["text"])
        if found:
            warnings.append(f"{channel} draft quotes survey results ('{found.group(0)}') but no customer insight "
                            "has a large enough sample; remove before use.")
    pre_release = (game or {}).get("release_status") == "pre-release"
    for channel in CHANNELS:
        post = posts[channel]
        lowered = post["text"].lower()
        if pre_release and not PRE_RELEASE.search(lowered):
            warnings.append(f"{channel} draft does not say the game is upcoming (pre-release).")
        if pre_release and any(w in lowered for w in RELEASED_WORDS):
            warnings.append(f"{channel} draft reads as if the game is already released.")
        length = post_length(channel, post)
        if channel == "x" and length > X_LIMIT:
            warnings.append(f"x draft is about {length}/{X_LIMIT} weighted characters; shorten before posting.")
        if length < MIN_LENGTH.get(channel, 0):
            warnings.append(f"{channel} draft is short ({length} < {MIN_LENGTH[channel]}{' weighted' if channel == 'x' else ''} characters).")
        if len(set(post["feature_refs"])) < MIN_FEATURES_PER_POST:
            warnings.append(f"{channel} draft uses fewer than {MIN_FEATURES_PER_POST} verified features.")
        found = [t for t in SENSITIVE_TERMS if t in post["text"] or any(t in h for h in post["hashtags"])]
        if found:
            warnings.append(f"{channel} draft contains gambling-like wording ({', '.join(found)}); review before use.")
    if ranked and not any(post["trend_candidate_ids"] for post in posts.values()):
        warnings.append("Ranked trends were not used in any draft.")
    return warnings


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

    def _load_references(self, root, mode, warnings):
        """포스팅 참고 글. live는 새로 수집해 저장소 references/(local 또는 S3)와 data/raw/reference_posts.json에
        저장하고, cache는 저장소 references/latest.json(저장소가 없으면 로컬 파일)을 쓴다. 데모에서는 쓰지 않는다.
        반환: (참고 글 목록, 설정, references 문서, 위치)."""
        config = reference_config(root)
        path = root/"data/raw/reference_posts.json"
        if mode == "demo" or not config.get("enabled"):
            return [], config, None, None
        if mode == "cache":
            if self.store:
                report = self.store.load_latest("references")
                if report:
                    return report["metrics"]["posts"], config, report, self.store.latest_location("references")
            elif path.exists():
                return load(path) or [], config, None, None
            warnings.append("No cached reference posts; drafts written without them.")
            return [], config, None, None
        posts, collect_warnings, failed = collect_reference_posts(config, root)
        warnings.extend(collect_warnings)
        report = build_reference_report(posts, config, collect_warnings, failed)
        location = None
        if posts:
            save(path, posts)
        if self.store:
            saved = self.store.save("references", report)
            location = saved["latest"] or saved["history"]
        return posts, config, (report if posts else None), location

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
        references, reference_settings, reference_doc, reference_location = self._load_references(root, mode, warnings)
        copy_chars = int(reference_settings.get("min_copy_chars", 15))

        draft_config = load(root/"config/marketing_draft.json") if (root/"config/marketing_draft.json").exists() else {}
        pool = insight_pool([customer, market], int(draft_config.get("min_sample_to_quote_numbers", 30)))
        quote_ok = any(item["quote_numbers_allowed"] for item in pool.values())
        llm_insights = [{k: v for k, v in item.items() if k != "evidence"} for item in pool.values()]
        # 영상 제목 등 주제형 후보는 '게임과 관련 있나'로, 유행 표현은 '홍보 문장에 쓸 수 있나'로 따로 평가한다.
        topic_ids = [i for i, t in enumerate(trends) if t.get("trend_type") != "expression_candidate"]
        expression_ids = [i for i, t in enumerate(trends) if t.get("trend_type") == "expression_candidate"]
        assessments, expression_reviews = [], []
        if not demo and topic_ids:
            assessments = self.llm.json(ASSESS_PROMPT, {"game": game, "insights": llm_insights,
                "candidates": [{"candidate_id": i, **{k: v for k, v in trends[i].items() if k != "evidence"}}
                               for i in topic_ids]})["assessments"]
        if not demo and expression_ids:
            expression_reviews = self.llm.json(EXPRESSION_PROMPT, {"game": game,
                "candidates": [{"candidate_id": i, "keyword": trends[i]["keyword"], "meaning": trends[i].get("meaning"),
                                "videos_containing": trends[i].get("popularity_raw")} for i in expression_ids]}).get("reviews", [])
        if not demo and not trends:
            warnings.append("No fresh trends available; do not label generic hashtags as trending.")
        if demo:
            assessments = [{"candidate_id":0,"keyword":"시간 순삭","safe":True,"relevance":90,"customer_fit":85,"reason":"가상의 몰입형 표현"},
                           {"candidate_id":1,"keyword":"전략게임","safe":True,"relevance":100,"customer_fit":90,"reason":"가상 장르 관련 표현"}]
        ranked = rank_keywords(trends, [a for a in assessments if a.get("candidate_id") not in expression_ids],
                               threshold=scoring.get("threshold", 70),
                               weights=scoring.get("weights"), min_relevance=scoring.get("min_relevance", 60))
        ranked = ranked[:scoring.get("top_k", 5)]
        expression_ranked, expression_rows, required, expression_warnings = review_expressions(
            trends, expression_reviews, scoring.get("expressions"),
            () if demo else draft_config.get("preferred_expressions") or (),
            scoring.get("weights"))
        ranked = [*ranked, *expression_ranked]
        warnings.extend(expression_warnings)
        if expression_ids and len([r for r in expression_rows if r["selected"]]) < 3:
            warnings.append(f"Only {sum(r['selected'] for r in expression_rows)} usable expression(s) out of "
                            f"{len(expression_ids)} collected; see expression_review.")

        if demo:
            result = demo_content(pool)
        else:
            prompt = (root/"prompts/marketing_prompt.txt").read_text(encoding="utf-8")
            # 초안 작성 단계만 config/marketing_draft.json의 모델을 쓴다(트렌드 평가는 기본 모델).
            from tools.llm import step_llm
            draft_llm = step_llm(self.llm, draft_config.get("llm_models"))
            payload = {"game": game, "insights": llm_insights,
                "market_summary": market["summary"], "market_positioning": market_positioning(market),
                "regional_market": regional,
                "customer_summary": customer["summary"] if customer else None,
                "ranked_trends": ranked, "required_expressions": required,
                "reference_posts": [{k: r[k] for k in ("id", "title", "snippet")} for r in references]}
            result = draft_llm.json(prompt, payload)
            result["posts"] = normalize_posts(result["posts"])
            # 분량이 모자란 채널이 있으면 부족한 정도를 알려 주고 한 번만 다시 쓰게 한다.
            # 고친 초안이 규칙 검증을 통과하지 못하면 처음 초안을 쓴다.
            # 분량·X 글자 수·사행성 표현·출시 예정 안내 문제가 있으면 문제를 알려 주고 다시 쓰게 한다(최대 2번).
            # 다시 쓴 초안이 규칙 검증을 통과하고 문제가 줄었을 때만 바꾼다. 남은 문제는 경고로 남는다.
            issues = fixable_issues(result["posts"], game, required, quote_ok, references, copy_chars)
            for attempt in range(MAX_REVISIONS):
                if not issues:
                    break
                try:
                    revised = draft_llm.json(prompt, {**payload, "previous_draft": result,
                        "revision_request": "이전 초안(previous_draft)의 아래 문제를 고쳐 전체 JSON을 다시 작성하라. "
                                            "다른 규칙과 잘 된 부분은 그대로 유지하고, 분량은 검증된 기능 설명을 더 구체적으로 풀어 채운다: "
                                            + "; ".join(issues)})
                    revised["posts"] = normalize_posts(revised["posts"])
                    resolve_used_insights(copy.deepcopy(revised), pool, game)
                except (KeyError, TypeError, ValueError, RuntimeError) as exc:
                    warnings.append(f"Draft revision {attempt + 1} failed and was skipped: {type(exc).__name__}")
                    continue
                remaining = fixable_issues(revised["posts"], game, required, quote_ok, references, copy_chars)
                warnings.append(f"Draft revision {attempt + 1}: {len(issues)} issue(s) -> {len(remaining)}.")
                if len(remaining) <= len(issues):
                    result, issues = revised, remaining
        result["posts"] = normalize_posts(result["posts"])
        if not demo:
            warnings.extend(drop_unused_trends(result["posts"], ranked))
        used = resolve_used_insights(result, pool, game)
        takeaways, angles, takeaway_warnings = resolve_takeaways(result, references)
        warnings.extend(takeaway_warnings)
        if not demo:
            warnings.extend(draft_warnings(result["posts"], ranked, game, quote_ok, references, copy_chars))

        report = {
            "schema_version": SCHEMA_VERSION, "agent_name": AGENT_NAME, "generated_at": now(),
            "status": "success", "review_status": "draft_requires_human_review", "demo": demo, "run_id": new_run_id(),
            "region": region,
            "inputs": {"market": input_ref(market, market_location),
                       "regional_market": input_ref(regional_doc, regional_location),
                       "customer": input_ref(customer, customer_location),
                       "trends": input_ref(trend_report, trends_location or "collected"),
                       "references": input_ref(reference_doc, reference_location or "collected")},
            "data_sources": [{"name": "market_agent", "type": "agent_result", "uri": market_location},
                             *([{"name": f"market_agent_{language}", "type": "agent_result", "uri": regional_location}]
                               if regional_doc else []),
                             *([{"name": "customer_agent", "type": "agent_result", "uri": customer_location}] if customer else []),
                             {"name": "trend_collector", "type": "agent_result", "uri": trends_location,
                              "record_count": len(trends)},
                             *([{"name": "naver_reference_posts", "type": "agent_result" if reference_location else "api",
                                 "uri": reference_location or "https://naverapihub.apigw.ntruss.com/search/v1",
                                 "record_count": len(references)}] if references else []),
                             {"name": "game_info", "type": "file", "uri": "config/game_info.json"}],
            "summary": str(result.get("summary", "")),
            "target_audience": result["target_audience"], "strategy": result["strategy"],
            "keyword_scoring": {k: scoring.get(k) for k in ("weights", "min_relevance", "threshold", "top_k", "expressions")},
            "expression_review": expression_rows, "required_expressions": required,
            "ranked_keywords": ranked, "posts": result["posts"], "used_insights": used,
            "reference_posts": [{k: r.get(k) for k in ("id", "source", "query", "title", "url")} for r in references],
            "reference_takeaways": takeaways, "post_angles": angles,
            "warnings": warnings,
            "limitations": ["Draft for human review; do not auto-publish.",
                            "Competitor insights are hypotheses, not verified strengths of our game.",
                            "AI playtest results are not customer satisfaction.",
                            *(["Reference posts (Naver) only guide structure and tone; check drafts for copied wording."]
                              if references else []),
                            *(["Demo data is synthetic."] if demo else [])],
        }
        validate("marketing", report)
        save(output/"marketing_report.json", report)
        save(output/"sns_posts.json", report["posts"])
        if self.store:
            self.saved = self.store.save("marketing", report)
        return report
