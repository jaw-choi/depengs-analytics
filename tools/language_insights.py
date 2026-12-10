"""언어별 Market 분석 결과(market_<언어>/latest.json)를 서로 비교해 언어권별 인사이트를 계산합니다.

LLM을 쓰지 않고 저장된 VOC 집계만으로 계산한다.

- 표본에서 비추천 리뷰를 일부러 더 뽑기 때문에(config/review_sampling.json), 언급 비율의 분모는
  표본 전체가 아니라 같은 반응의 리뷰 수다: 긍정 언급은 추천 리뷰 수, 부정 언급은 비추천 리뷰 수로 나눈다.
- 분모가 작으면 비율이 크게 흔들리므로 MIN_BASE 미만은 비교하지 않는다.
- 결과는 경쟁작 리뷰에 대한 관찰이며, 언어는 국가의 대략적 대리 지표일 뿐이다.
"""
from collections import defaultdict

MIN_BASE = 8            # 비율을 계산할 최소 분모(추천 또는 비추천 리뷰 수)
MIN_MENTIONS = 3        # 두드러진 점으로 볼 최소 언급 수
MIN_DIFF = 0.15         # 다른 언어 평균과의 최소 차이(15%p)
MIN_REC_REVIEWS = 30    # 추천율을 비교할 최소 리뷰 수
MIN_REC_GAP = 5.0       # 추천율 차이 기준(%p)
COMMON_LANGUAGES = 4    # 공통 신호로 볼 최소 언어 수


def _cells(doc):
    """{(app_id, category, sentiment): (mentions, base)}. base는 같은 반응의 표본 리뷰 수."""
    metrics = doc.get("metrics", {})
    sampling = (metrics.get("sampling") or {}).get("by_game") or {}
    cells = {}
    for app_id, rows in (metrics.get("voc_by_game") or {}).items():
        game = sampling.get(str(app_id)) or {}
        sampled, negative = game.get("sampled"), game.get("negative_sampled")
        if sampled is None or negative is None:
            continue
        bases = {"positive": sampled - negative, "negative": negative}
        for row in rows:
            sentiment, category = row.get("sentiment"), row.get("category")
            if sentiment in bases and category and category != "Other":
                cells[(int(app_id), category, sentiment)] = (int(row.get("review_count", 0)), bases[sentiment])
    return cells


def _recommendation(doc):
    return {s["app_id"]: (s["recommendation_pct"], s["n"]) for s in doc.get("metrics", {}).get("statistics", [])}


def compare_languages(reports, names=None, labels=None):
    """reports: {언어: market 문서}. names: {app_id: 게임명}. labels: {카테고리 코드: 한국어 이름}.

    반환: {"languages": {언어: {"reviews", "strengths", "weaknesses", "distinct"}}, "common": [...]}
    각 항목은 바로 보여 줄 수 있는 한국어 문장이다.
    """
    names, labels = names or {}, labels or {}
    cells = {language: _cells(doc) for language, doc in reports.items()}
    recs = {language: _recommendation(doc) for language, doc in reports.items()}

    def game(app_id):
        return names.get(app_id, str(app_id))

    def topic(category, sentiment):
        return f"{labels.get(category, category)} {'긍정' if sentiment == 'positive' else '불만'}"

    result = {"languages": {}, "common": []}
    for language, doc in reports.items():
        mine = cells[language]
        ranked = sorted(((count / base, key, count, base) for key, (count, base) in mine.items()
                         if base >= MIN_BASE and count >= 2), reverse=True)
        strengths = [f"{game(k[0])} · {labels.get(k[1], k[1])} ({c}/{b}, {r:.0%})"
                     for r, k, c, b in ranked if k[2] == "positive"][:3]
        weaknesses = [f"{game(k[0])} · {labels.get(k[1], k[1])} ({c}/{b}, {r:.0%})"
                      for r, k, c, b in ranked if k[2] == "negative"][:3]

        distinct = []
        for key, (count, base) in mine.items():
            if base < MIN_BASE:
                continue
            other_count = other_base = 0
            for other, other_cells in cells.items():
                if other == language:
                    continue
                c, b = other_cells.get(key, (0, 0))
                if b == 0:   # 그 언어 표본에 이 반응이 아예 없으면 분모를 표본의 같은 반응 수로 본다
                    b = next((ob for (a, _, s), (_, ob) in other_cells.items() if a == key[0] and s == key[2]), 0)
                if b >= MIN_BASE:
                    other_count, other_base = other_count + c, other_base + b
            if other_base < 2 * MIN_BASE:
                continue
            share, other_share = count / base, other_count / other_base
            diff = share - other_share
            if diff >= MIN_DIFF and count >= MIN_MENTIONS:
                distinct.append((diff, f"{game(key[0])} {topic(key[1], key[2])}을 더 많이 언급: "
                                       f"{share:.0%} ({count}/{base}) vs 다른 언어 {other_share:.0%}"))
            elif -diff >= MIN_DIFF and other_count >= MIN_MENTIONS * 2:
                distinct.append((-diff, f"{game(key[0])} {topic(key[1], key[2])}을 덜 언급: "
                                        f"{share:.0%} ({count}/{base}) vs 다른 언어 {other_share:.0%}"))
        for app_id, (pct, n) in recs[language].items():
            others = [(p, m) for other, rec in recs.items() if other != language
                      for a, (p, m) in rec.items() if a == app_id and m >= MIN_REC_REVIEWS]
            if n >= MIN_REC_REVIEWS and others:
                average = sum(p * m for p, m in others) / sum(m for _, m in others)
                gap = pct - average
                if abs(gap) >= MIN_REC_GAP:
                    distinct.append((abs(gap) / 100 + MIN_DIFF, f"{game(app_id)} 추천율 {pct:.1f}% "
                                     f"({'높음' if gap > 0 else '낮음'}, 다른 언어 평균 {average:.1f}%, 리뷰 {n}건)"))
        distinct.sort(key=lambda item: -item[0])
        result["languages"][language] = {
            "reviews": doc.get("metrics", {}).get("review_count"),
            "strengths": strengths, "weaknesses": weaknesses, "distinct": [text for _, text in distinct[:4]]}

    seen = defaultdict(list)
    for language, mine in cells.items():
        for key, (count, base) in mine.items():
            if base >= 5 and count >= 2:
                seen[key].append(language)
    for key, languages in sorted(seen.items(), key=lambda item: -len(item[1])):
        if len(languages) >= COMMON_LANGUAGES:
            result["common"].append(f"{game(key[0])} {topic(key[1], key[2])} ({len(languages)}/{len(reports)}개 언어)")
    return result
