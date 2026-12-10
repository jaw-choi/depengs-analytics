"""네이버 카페·블로그 검색 결과(제목 + 본문 요약)를 포스팅 초안의 참고 자료로 모은다.

유행 표현 추출에는 쓰지 않는다. 초안 LLM은 사람들이 디펜스 게임을 소개·추천할 때 무엇을 강조하고 어떤
구성과 말투로 쓰는지만 참고하며, 문장을 베끼거나 다른 게임의 이름·내용을 가져오지 않는다(prompts/marketing_prompt.txt).
설정: config/reference_posts.json. 작성자·카페 이름은 담지 않는다.
"""
import os
import re

from .common import ROOT, load
from .trend_collector import NAVER_KINDS, _clean_naver_text, search_naver_titles

HASHTAG = re.compile(r"#\S+")
SPACES = re.compile(r"\s+")


def load_config(root=None):
    path = (root or ROOT)/"config/reference_posts.json"
    return load(path) if path.exists() else {}


def exclude_patterns(config, root=None):
    """참고 글을 거를 패턴: 설정의 exclude_patterns + 유행 표현용 비속어 패턴(config/trend_expressions.json).
    참고 자료는 몇 개 빠져도 괜찮으므로 초안 검사보다 넓게 거른다(예: '쳐-')."""
    path = (root or ROOT)/"config/trend_expressions.json"
    slang = (load(path) or {}).get("exclude_expression_patterns") or [] if path.exists() else []
    return [re.compile(p, re.IGNORECASE) for p in [*(config.get("exclude_patterns") or []), *slang]]


def snippet(description, chars=160):
    """본문 요약에서 강조 태그·HTML 엔티티와 해시태그를 걷어 내고 chars자로 줄인다."""
    text = SPACES.sub(" ", HASHTAG.sub(" ", _clean_naver_text(description))).strip()
    return text if len(text) <= chars else text[:chars].rstrip() + "…"


def collect_reference_posts(config, root=None):
    """반환: (참고 글 목록, 경고 목록, 실패한 수집기 목록). 꺼져 있으면 아무것도 호출하지 않는다.

    참고 글: {id, source, query, title, snippet, url, published_at}. 거르는 패턴에 걸린 글은 제외한 뒤
    검색어·종류별로 번갈아 담아 limit개까지 쓴다(search_naver_titles)."""
    if not config.get("enabled"):
        return [], [], []
    if not (os.getenv("NAVER_CLIENT_ID") and os.getenv("NAVER_CLIENT_SECRET")):
        return [], ["NAVER_CLIENT_ID/SECRET not set; reference posts skipped."], []
    patterns = exclude_patterns(config, root)
    chars = int(config.get("snippet_chars", 160))

    def keep(item):
        text = f"{_clean_naver_text(item.get('title'))} {_clean_naver_text(item.get('description'))}"
        return not any(p.search(text) for p in patterns)

    try:
        rows = search_naver_titles(config.get("search_queries") or (), config.get("kinds") or tuple(NAVER_KINDS),
                                   config.get("per_query", 30), config.get("sort", "sim"),
                                   config.get("title_pattern"), config.get("limit"), keep=keep)
    except (RuntimeError, ValueError, KeyError) as exc:
        return [], [f"reference posts failed: {type(exc).__name__}"], ["search_naver_titles"]
    posts = [{"id": r["video_id"], "source": r["source"], "query": r["query"], "title": r["title"],
              "snippet": snippet(r.get("description"), chars), "url": r["url"], "published_at": r["published_at"]}
             for r in rows]
    warnings = [] if posts else ["No reference posts collected; drafts written without them."]
    return posts, warnings, []


def build_reference_report(posts, config, warnings=(), failed=(), demo=False):
    """references/latest.json용 공통 규격 문서. 참고 글이 없으면 status failed(저장소 latest를 바꾸지 않음)."""
    from .common import now
    from .s3_storage import new_run_id
    from .schemas import SCHEMA_VERSION
    status = "failed" if not posts else "partial" if failed else "success"
    sources = sorted({p["source"] for p in posts})
    return {
        "schema_version": SCHEMA_VERSION, "agent_name": "reference_collector", "generated_at": now(),
        "status": status, "demo": demo, "run_id": new_run_id(),
        "data_sources": [{"name": s, "type": "mock" if demo else "api", "uri": "https://naverapihub.apigw.ntruss.com/search/v1",
                          "record_count": sum(p["source"] == s for p in posts)} for s in sources],
        "summary": f"Naver reference posts for drafting: {len(posts)} ({', '.join(sources) or 'no source'})",
        "metrics": {"search_queries": list(config.get("search_queries") or []), "sort": config.get("sort", "sim"),
                    "post_count": len(posts), "failed_collectors": list(failed), "posts": posts},
        "insights": [],
        "limitations": ["Titles and short snippets only (no full text); used for draft angles and tone, not as facts.",
                        "Cafe posts have no date; search results are ordered by relevance, not popularity.",
                        *warnings],
    }


def _squash(text):
    return SPACES.sub("", text or "")


def copied_phrases(posts, references, min_chars=15, allowed=()):
    """초안이 참고 글을 그대로 옮긴 부분. 공백을 뺀 min_chars자 이상 연속 일치를 찾는다.
    allowed(예: 검증된 기능 문장)에 들어 있는 부분은 우리 게임의 문장이므로 제외한다. 반환: [(채널, 일치 문구)]."""
    if not references or min_chars <= 0:
        return []
    grams = set()
    for ref in references:
        for text in (ref.get("title"), ref.get("snippet")):
            squashed = _squash(text).rstrip("…")
            grams.update(squashed[i:i + min_chars] for i in range(len(squashed) - min_chars + 1))
    own = [_squash(a) for a in allowed]
    hits = []
    for channel, post in posts.items():
        text = _squash(post.get("text"))
        for i in range(len(text) - min_chars + 1):
            gram = text[i:i + min_chars]
            if gram in grams and not any(gram in a for a in own):
                hits.append((channel, gram))
                break
    return hits
