"""근거가 있는 트렌드 후보의 인기도와 우선순위를 계산합니다."""
import re

def popularity(row):
    value = row.get("popularity_raw")
    if value is None:
        return None
    m = re.fullmatch(r"([0-9,.]+)\s*([KMB]?)\+?", str(value).upper().strip())
    if not m:
        return None
    try:
        return float(m[1].replace(",", "")) * {"":1,"K":1000,"M":1000000,"B":1000000000}[m[2]]
    except ValueError:
        return None

DEFAULT_WEIGHTS = {"relevance": 0.5, "popularity": 0.3, "customer_fit": 0.2}


def check_weights(weights):
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    if set(weights) != set(DEFAULT_WEIGHTS) or any(float(v) < 0 for v in weights.values()):
        raise ValueError("weights must be non-negative relevance/popularity/customer_fit")
    if abs(sum(weights.values()) - 1) > 1e-6:
        raise ValueError("keyword weights must sum to 1")
    return {k: float(v) for k, v in weights.items()}


def rank_keywords(rows, assessments, threshold=70, weights=None, min_relevance=60):
    """Score = relevance*w_r + popularity*w_p + customer_fit*w_c (기본 0.5/0.3/0.2).

    인기도(popularity)는 출처별 최대값 대비 0-100으로 정규화한다. 인기도가 없으면 임의 값을 만들지 않고
    relevance/customer_fit 가중치만 합이 1이 되도록 재가중한다(score_note에 기록).
    """
    w = check_weights(weights)
    totals = {}
    for row in rows:
        p = popularity(row)
        if p is not None:
            totals[row["source"]] = max(p, totals.get(row["source"], 0))
    result = []
    for item in assessments:
        idx = item["candidate_id"]
        if type(idx) is not int or not 0 <= idx < len(rows):
            raise ValueError("Unknown trend candidate")
        row = rows[idx]
        if item.get("safe") is not True:
            continue
        r, c = float(item["relevance"]), float(item["customer_fit"])
        if not (0 <= r <= 100 and 0 <= c <= 100) or r < min_relevance:
            continue
        term = str(item["keyword"]).strip()
        if not term or term.casefold() not in row["keyword"].casefold():
            continue
        p = popularity(row)
        t = 100*p/totals[row["source"]] if p is not None and totals.get(row["source"],0)>0 else None
        if t is not None:
            score = w["relevance"]*r + w["popularity"]*t + w["customer_fit"]*c
        else:
            rest = w["relevance"] + w["customer_fit"]
            score = (w["relevance"]*r + w["customer_fit"]*c)/rest if rest else 0
        if score >= threshold:
            result.append({**row, "keyword": term, "original_candidate":row["keyword"], "candidate_id":idx,
                           "relevance":r, "customer_fit":c, "popularity_score":None if t is None else round(t,2),
                           "score":round(score,2), "reason":item.get("reason",""),
                           "score_note":"within-source normalized; missing popularity reweighted" if t is None else "within-source normalized"})
    unique = {}
    for row in sorted(result, key=lambda x:-x["score"]):
        unique.setdefault(row["keyword"].casefold(),row)
    return list(unique.values())
