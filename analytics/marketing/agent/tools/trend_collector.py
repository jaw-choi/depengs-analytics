"""YouTube 인기 영상과 유행 표현 등 트렌드 정보를 수집합니다.

어떤 수집기를 쓸지는 config/trend_sources.json에서 정한다. Google 인기 검색어(google_trends)는
뉴스·사건 키워드 위주라 게임 홍보에 맞지 않아 기본으로 끈다(코드는 남겨 두어 다시 켤 수 있다).
"""
import os
import re
import xml.etree.ElementTree as ET
from .common import http, get_json, now

def get_trending_searches(region="KR", limit=20):
    region = region.upper()
    url = f"https://trends.google.com/trending/rss?geo={region}"
    root = ET.fromstring(http(url))
    rows = []
    for item in root.findall("./channel/item")[:limit]:
        term = item.findtext("title", "").strip()
        if term:
            rows.append({"keyword": term, "source": "google_trends", "trend_type": "search_keyword",
                         "region": region, "collected_at": now(), "published_at": item.findtext("pubDate"),
                         "popularity_raw": next((x.text for x in item if x.tag.endswith("}approx_traffic")), None),
                         "source_url": f"https://trends.google.com/trending?geo={region}"})
    if not rows:
        raise ValueError("Google Trends returned no items")
    return rows

def get_popular_videos(region="KR", limit=20):
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        return []
    data = get_json("https://www.googleapis.com/youtube/v3/videos", {
        "part": "snippet,statistics", "chart": "mostPopular", "regionCode": region,
        "videoCategoryId": "20", "maxResults": min(50, limit), "key": key})
    return [{"keyword": item["snippet"]["title"], "source": "youtube",
             "trend_type": "video_title_candidate", "region": region, "collected_at": now(),
             "published_at": item["snippet"].get("publishedAt"), "popularity_raw": item.get("statistics", {}).get("viewCount"),
             "source_url": f"https://www.youtube.com/watch?v={item['id']}"} for item in data.get("items", [])]


def get_top_comments(video_id, limit=10, key=None):
    """영상의 관련성 상위 댓글 본문만 가져온다(작성자 정보는 받지 않음). 댓글이 막힌 영상은 빈 목록."""
    key = key or os.getenv("YOUTUBE_API_KEY")
    try:
        data = get_json("https://www.googleapis.com/youtube/v3/commentThreads", {
            "part": "snippet", "videoId": video_id, "order": "relevance", "textFormat": "plainText",
            "maxResults": min(100, limit), "key": key})
    except RuntimeError:
        return []
    return [item["snippet"]["topLevelComment"]["snippet"].get("textDisplay", "") for item in data.get("items", [])]


def is_official_video(item, exclude_categories=(), exclude_patterns=()):
    """MV·티저·예고편 같은 공식 홍보 영상인지 (제목 패턴, 또는 음악 등 제외 카테고리)."""
    snippet = item.get("snippet", {})
    if str(snippet.get("categoryId")) in {str(c) for c in exclude_categories}:
        return True
    return any(re.search(p, snippet.get("title", ""), re.IGNORECASE) for p in exclude_patterns)


def get_all_category_videos(region="KR", limit=50, comments_per_video=10, category_id=None,
                            exclude_categories=(), exclude_patterns=()):
    """인기 영상의 제목과 상위 댓글. category_id가 없으면 전체 카테고리(예: "24" 엔터테인먼트).
    공식 영상(is_official_video)은 댓글을 받기 전에 뺀다. 유행 표현 추출의 원자료이며 그대로 후보가 되지 않는다."""
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        return []
    data = get_json("https://www.googleapis.com/youtube/v3/videos", {
        "part": "snippet,statistics", "chart": "mostPopular", "regionCode": region,
        "maxResults": min(50, limit), "key": key, **({"videoCategoryId": str(category_id)} if category_id else {})})
    return [{"video_id": item["id"], "title": item["snippet"]["title"],
             "category_id": item["snippet"].get("categoryId"),
             "view_count": item.get("statistics", {}).get("viewCount"),
             "published_at": item["snippet"].get("publishedAt"),
             "comments": get_top_comments(item["id"], comments_per_video, key) if comments_per_video else []}
            for item in data.get("items", [])
            if not is_official_video(item, exclude_categories, exclude_patterns)]


def search_genre_videos(region="KR", queries=(), per_query=15, limit=50, comments_per_video=10,
                        published_within_days=30, exclude_categories=(), exclude_patterns=(), language="ko",
                        title_pattern=None, max_per_channel=None):
    """장르 검색어(예: "타워 디펜스")로 찾은 최근 영상의 제목과 상위 댓글. 우리 게임을 살 만한 사람들이
    실제로 쓰는 말을 모으기 위한 유행 표현 추출 원자료이며, 그대로 후보가 되지 않는다.

    검색어마다 search.list(할당량 100)로 최근 published_within_days일 안의 조회수 순 영상을 찾고,
    중복을 뺀 뒤 videos.list로 조회수·카테고리를 받아 공식 영상(트레일러 등)을 뺀다.
    regionCode·relevanceLanguage는 순위만 바꿀 뿐 걸러 주지 않으므로(타워 디펜스 → 영어 Roblox 영상),
    제목이 title_pattern(예: 한글 "[가-힣]")에 맞지 않는 영상과 채널당 max_per_channel개를 넘는 연재 영상을
    뺀 뒤 limit개까지만 댓글을 받는다."""
    from datetime import datetime, timedelta, timezone
    key = os.getenv("YOUTUBE_API_KEY")
    if not key or not queries:
        return []
    after = (datetime.now(timezone.utc) - timedelta(days=int(published_within_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = {}                                   # video_id -> 처음 찾은 검색어 (순서 유지)
    for query in queries:
        data = get_json("https://www.googleapis.com/youtube/v3/search", {
            "part": "snippet", "q": query, "type": "video", "order": "viewCount", "regionCode": region,
            "relevanceLanguage": language, "publishedAfter": after, "maxResults": min(50, int(per_query)), "key": key})
        for item in data.get("items", []):
            video_id = (item.get("id") or {}).get("videoId")
            if video_id and video_id not in found:
                found[video_id] = query
    ids, items = list(found), []
    for start in range(0, len(ids), 50):                      # videos.list는 한 번에 50개까지
        data = get_json("https://www.googleapis.com/youtube/v3/videos", {
            "part": "snippet,statistics", "id": ",".join(ids[start:start + 50]), "maxResults": 50, "key": key})
        items.extend(data.get("items", []))
    kept, per_channel = [], {}
    for item in items:
        snippet = item["snippet"]
        if is_official_video(item, exclude_categories, exclude_patterns):
            continue
        if title_pattern and not re.search(title_pattern, snippet.get("title", "")):
            continue
        channel = snippet.get("channelId")
        if max_per_channel and channel and per_channel.get(channel, 0) >= int(max_per_channel):
            continue
        per_channel[channel] = per_channel.get(channel, 0) + 1
        kept.append(item)
        if len(kept) >= int(limit):
            break
    return [{"video_id": item["id"], "title": item["snippet"]["title"], "query": found[item["id"]],
             "category_id": item["snippet"].get("categoryId"),
             "view_count": item.get("statistics", {}).get("viewCount"),
             "published_at": item["snippet"].get("publishedAt"),
             "comments": get_top_comments(item["id"], comments_per_video, key) if comments_per_video else []}
            for item in kept]


NAVER_KINDS = {"cafearticle": "naver_cafe", "blog": "naver_blog"}


def _clean_naver_text(text):
    """네이버 검색 결과의 <b> 강조 태그와 HTML 엔티티(&quot; 등)를 걷어 낸 원문."""
    import html
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text or ""))).strip()


def search_naver_titles(queries=(), kinds=("cafearticle", "blog"), per_query=100, sort="date",
                        title_pattern=None, limit=None):
    """네이버 카페·블로그 검색 결과의 글 제목. 한국 게이머가 직접 쓴 글이라 유행 표현 추출의 원자료로 쓴다
    (그대로 후보가 되지 않는다). 키(NAVER_CLIENT_ID/SECRET)가 없으면 호출하지 않는다.

    반환 형식은 expression_source_videos와 같다(video_id, title, comments=[]). 본문 요약은 쓰지 않고,
    작성자·카페 이름도 담지 않는다. 같은 제목은 한 번만, title_pattern(예: 한글)에 맞는 제목만 남긴다."""
    import json
    client_id, secret = os.getenv("NAVER_CLIENT_ID"), os.getenv("NAVER_CLIENT_SECRET")
    if not client_id or not secret or not queries:
        return []
    headers = {"X-Naver-Client-Id": client_id, "X-Naver-Client-Secret": secret}
    rows, seen = [], set()
    for kind in kinds:
        if kind not in NAVER_KINDS:
            raise ValueError(f"unknown naver kind: {kind}")
        for query in queries:
            data = json.loads(http(f"https://openapi.naver.com/v1/search/{kind}.json",
                                   params={"query": query, "display": min(100, int(per_query)), "sort": sort},
                                   headers=headers))
            for item in data.get("items", []):
                title = _clean_naver_text(item.get("title"))
                if not title or title in seen or (title_pattern and not re.search(title_pattern, title)):
                    continue
                seen.add(title)
                rows.append({"video_id": f"{NAVER_KINDS[kind]}-{len(rows) + 1}", "title": title, "query": query,
                             "source": NAVER_KINDS[kind], "url": item.get("link"),
                             "published_at": item.get("postdate"), "comments": []})
    return rows[:int(limit)] if limit else rows


def naver_source_titles(config):
    """설정의 naver 항목(enabled, kinds, per_query, sort, limit)으로 네이버 제목을 모은다. 검색어는 YouTube와 같다."""
    naver = config.get("naver") or {}
    if not naver.get("enabled"):
        return []
    return search_naver_titles(config.get("search_queries") or (), naver.get("kinds") or ("cafearticle", "blog"),
                               naver.get("per_query", 100), naver.get("sort", "date"),
                               config.get("title_pattern"), naver.get("limit"))


def expression_source_videos(region, config):
    """유행 표현 원자료 영상. video_source: "genre_search"(기본, 장르 검색) 또는 "popular"(인기 차트)."""
    common = dict(comments_per_video=config.get("comments_per_video", 10),
                  exclude_categories=config.get("exclude_category_ids") or (),
                  exclude_patterns=config.get("exclude_title_patterns") or ())
    if config.get("video_source", "genre_search") == "popular":
        return get_all_category_videos(region, config.get("video_limit", 50), category_id=config.get("category_id"),
                                       **common)
    return search_genre_videos(region, config.get("search_queries") or (), config.get("videos_per_query", 15),
                               config.get("video_limit", 50), published_within_days=config.get("published_within_days", 30),
                               language=config.get("search_language", "ko"), title_pattern=config.get("title_pattern"),
                               max_per_channel=config.get("max_per_channel"), **common)


def _expression_llm(llm, config):
    """유행 표현 추출에만 config.llm_models[provider] 모델을 쓴다. 지정이 없으면 기본 LLM 그대로."""
    from .llm import step_llm
    return step_llm(llm, config.get("llm_models"))


def collect_trends(region="KR", llm=None, root=None):
    """모든 트렌드 수집기를 실행한다. 실패한 수집기는 경고로 남기고 나머지 결과는 유지한다.

    llm이 있으면 장르 검색 영상(또는 설정에 따라 인기 차트 영상)의 제목·댓글과, 켜져 있으면 네이버
    카페·블로그 글 제목에서 유행 표현 후보도 추출한다(expression_source_videos, naver_source_titles,
    tools/expression_extractor.py).
    """
    from .common import ROOT, load
    rows, warnings, failed = [], [], []
    sources_path = (root or ROOT)/"config/trend_sources.json"
    sources = load(sources_path) if sources_path.exists() else {}
    collectors = [c for name, c in (("google_trends", get_trending_searches), ("youtube_popular", get_popular_videos))
                  if sources.get(name, name != "google_trends")]
    for collector in collectors:
        try:
            rows.extend(collector(region))
        except (RuntimeError, ValueError, KeyError, SyntaxError, ET.ParseError) as exc:
            failed.append(collector.__name__)
            warnings.append(f"{collector.__name__} failed: {type(exc).__name__}")
    if not os.getenv("YOUTUBE_API_KEY"):
        warnings.append("YOUTUBE_API_KEY not set; YouTube trends skipped.")
    elif llm is not None:
        from .expression_extractor import extract_expressions
        config = load((root or ROOT)/"config/trend_expressions.json") or {}
        if config.get("enabled", True):
            try:
                videos = expression_source_videos(region, config)
                if (config.get("naver") or {}).get("enabled"):
                    if not (os.getenv("NAVER_CLIENT_ID") and os.getenv("NAVER_CLIENT_SECRET")):
                        warnings.append("NAVER_CLIENT_ID/SECRET not set; Naver titles skipped.")
                    else:
                        try:                       # 네이버가 실패해도 YouTube 제목으로 계속
                            videos = videos + naver_source_titles(config)
                        except (RuntimeError, ValueError, KeyError) as exc:
                            failed.append("search_naver_titles")
                            warnings.append(f"search_naver_titles failed: {type(exc).__name__}")
                if not videos:
                    warnings.append("No source videos for expression extraction; check search_queries.")
                expressions, report = extract_expressions(videos, _expression_llm(llm, config), region, config)
                rows.extend(expressions)
                if report["dropped"]:
                    warnings.append(f"Expression candidates dropped by evidence check: {report['dropped']}")
            except (RuntimeError, ValueError, KeyError, TypeError) as exc:
                failed.append("extract_expressions")
                warnings.append(f"extract_expressions failed: {type(exc).__name__}")
    return rows, warnings, failed


def build_trend_report(rows, region, demo=False, warnings=(), failed=()):
    """trends/latest.json용 공통 규격 문서. 수집된 후보만 담고 인기도 등 값을 만들어내지 않는다."""
    from .schemas import SCHEMA_VERSION
    from .s3_storage import new_run_id
    status = "failed" if not rows else "partial" if failed else "success"
    sources = sorted({r["source"] for r in rows})
    return {
        "schema_version": SCHEMA_VERSION, "agent_name": "trend_collector", "generated_at": now(),
        "status": status, "demo": demo, "run_id": new_run_id(),
        "data_sources": [{"name": s, "type": "mock" if demo else "api",
                          "record_count": sum(r["source"] == s for r in rows)} for s in sources],
        "summary": f"{region} trend candidates: {len(rows)} from {', '.join(sources) or 'no source'}",
        "metrics": {"region": region, "candidate_count": len(rows), "failed_collectors": list(failed),
                    "candidates": rows},
        "insights": [],
        "limitations": ["Candidates are raw collected titles/keywords; relevance and safety are assessed later.",
                        "Popular-video titles and expressions from comments are different signals; neither measures search demand.",
                        *warnings],
    }
