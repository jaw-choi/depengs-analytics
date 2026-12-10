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


def _expression_llm(llm, config):
    """유행 표현 추출에만 config.llm_models[provider] 모델을 쓴다. 지정이 없으면 기본 LLM 그대로."""
    from .llm import step_llm
    return step_llm(llm, config.get("llm_models"))


def collect_trends(region="KR", llm=None, root=None):
    """모든 트렌드 수집기를 실행한다. 실패한 수집기는 경고로 남기고 나머지 결과는 유지한다.

    llm이 있으면 전체 카테고리 인기 영상 제목·댓글에서 유행 표현 후보도 추출한다(tools/expression_extractor.py).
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
                videos = get_all_category_videos(region, config.get("video_limit", 50),
                                                 config.get("comments_per_video", 10), config.get("category_id"),
                                                 config.get("exclude_category_ids") or (),
                                                 config.get("exclude_title_patterns") or ())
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
