"""장르 검색(또는 인기 차트) 영상과 네이버 카페·블로그 글의 제목(·댓글)에서 유행 표현 후보를 뽑고, 근거를 Python으로 검증합니다.

LLM은 표현과 근거 영상 ID를 제안만 한다. 수집한 영상에 없는 ID, 그 영상 제목·댓글에 글자 그대로
나오지 않는 표현은 버린다. 등장 영상 수는 LLM 답이 아니라 Python이 전체 자료에서 다시 센다.
결과는 '유행 표현 후보'이며 유행어로 확정하지 않는다.
"""
import re
from collections import Counter

from .common import now

EXTRACT_PROMPT = (
    "You find Korean internet slang, buzzwords, catchphrases and meme expressions that are trending right now, "
    "using ONLY the supplied titles (YouTube videos and Naver cafe/blog posts about the game genre, or popular videos) "
    "and any top comments. "
    "Pick short expressions (a word or short phrase) that are reused across several videos or are clearly a meme/"
    "catchphrase. Copy each expression EXACTLY as it appears in the text (a literal substring). "
    "Exclude: people/celebrity/channel names, game titles, brand or product names, news events, politics, tragedies, "
    "profanity and vulgar slang (including the intensifier prefixes '개-' as in 개웃기네 and '존-' as in 존잘/존예, and 존나/ㅈㄴ), "
    "hate or harassment, and ordinary words that are not slang. "
    "Aim for about {target} candidates when the text supports it, ordered from most to least widely used; "
    "an expression seen in only one video is acceptable if it is clearly slang or a meme. Never pad the list "
    "with ordinary words, and return fewer if there are not enough real candidates. "
    "For each expression cite the video_ids whose title or comments contain it. "
    "Return {'expressions':[{'expression':string,'meaning':string (Korean, one sentence),"
    "'video_ids':[string]}]}.")


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _texts(video):
    return [("title", video.get("title", ""))] + [("comment", c) for c in video.get("comments") or []]


def _drop(report, expression, reason):
    report["dropped"] += 1
    report["dropped_items"].append({"expression": expression[:30], "reason": reason})


def extract_expressions(videos, llm, region="KR", config=None):
    """videos: expression_source_videos·naver_source_titles 결과(video_id, title, comments, 선택: source, url). 반환: (트렌드 후보 행 목록, {'proposed','dropped'})."""
    config = config or {}
    report = {"proposed": 0, "dropped": 0, "dropped_items": []}
    if not videos:
        return [], report
    chars = int(config.get("comment_chars", 200))
    min_videos = int(config.get("min_videos", 2))
    banned = [re.compile(p) for p in config.get("exclude_expression_patterns") or []]
    prompt = EXTRACT_PROMPT.replace("{target}", str(int(config.get("target_expressions", 10))))
    result = llm.json(prompt, {"region": region, "videos": [
        {"video_id": v["video_id"], "title": v["title"], "comments": [c[:chars] for c in v.get("comments") or []]}
        for v in videos]})
    by_id = {v["video_id"]: v for v in videos}
    collected_at, rows, seen = now(), [], set()
    for item in result.get("expressions") or []:
        report["proposed"] += 1
        expression = str(item.get("expression", "")).strip() if isinstance(item, dict) else ""
        key = _norm(expression)
        if len(key.replace(" ", "")) < int(config.get("min_expression_chars", 2)):
            _drop(report, expression, "too_short")     # 한 글자는 다른 단어 속 부분 일치가 많음(짬 → 짬뽕)
            continue
        if len(expression) > 30 or key in seen:
            _drop(report, expression, "empty_long_or_duplicate")
            continue
        if any(p.search(expression) for p in banned):
            _drop(report, expression, "profanity")
            continue
        cited = [str(i) for i in item.get("video_ids") or [] if str(i) in by_id]
        if not any(key in _norm(t) for vid in cited for _, t in _texts(by_id[vid])):
            _drop(report, expression, "not_in_cited_videos")   # 근거로 든 영상 어디에도 글자 그대로 없음
            continue
        evidence = []
        for video in videos:                # 등장 영상(글) 수는 전체 자료에서 다시 센다
            where = sorted({kind for kind, t in _texts(video) if key in _norm(t)})
            if where:
                evidence.append({"video_id": video["video_id"], "title": video["title"], "matched_in": where,
                                 "source": video.get("source", "youtube"),
                                 "url": video.get("url") or f"https://www.youtube.com/watch?v={video['video_id']}"})
        if len(evidence) < min_videos:
            _drop(report, expression, f"in_{len(evidence)}_videos")
            continue
        seen.add(key)
        rows.append({"keyword": expression, "source": "youtube_expression", "trend_type": "expression_candidate",
                     "region": region, "collected_at": collected_at, "published_at": None,
                     "popularity_raw": str(len(evidence)), "popularity_unit": "videos_containing",
                     "source_url": evidence[0]["url"], "meaning": str(item.get("meaning", "")),
                     "extracted_by_model": getattr(llm, "model", None),
                     # source 이름은 표현 후보 구분용(Discord 등)으로 유지하고, 실제 근거 출처는 여기에 남긴다
                     "evidence_sources": dict(sorted(Counter(e["source"] for e in evidence).items())),
                     "evidence": evidence[:5]})
    rows.sort(key=lambda r: -int(r["popularity_raw"]))
    return rows[:int(config.get("max_expressions", 20))], report
