"""리뷰를 정제하고 통계, VOC 범주 및 감성 분석 결과를 계산합니다."""
import csv
import re
import random
from collections import Counter, defaultdict
from statistics import median
from pathlib import Path

def clean_reviews(rows):
    unique = {}
    for row in rows:
        if not row.get("text", "").strip() or not isinstance(row.get("recommended"), bool):
            continue
        unique[(row["app_id"], row["review_id"])] = row
    return list(unique.values())

PLAYTIME_MIN_GROUP = 10


def calculate_review_stats(rows):
    by_game = defaultdict(list)
    for row in rows:
        by_game[row["app_id"]].append(row)
    result = []
    for app_id, group in sorted(by_game.items()):
        times = [r["playtime_minutes"] for r in group if isinstance(r.get("playtime_minutes"), (int, float)) and r["playtime_minutes"] >= 0]
        bins = defaultdict(list)
        for r in group:
            t = r.get("playtime_minutes")
            if not isinstance(t, (int, float)) or t < 0:
                continue
            label = "<1h" if t < 60 else "1-5h" if t < 300 else "5-20h" if t < 1200 else "20h+"
            bins[label].append(r["recommended"])
        result.append({"app_id": app_id, "n": len(group), "recommended_n": sum(r["recommended"] for r in group),
            "recommendation_pct": round(100 * sum(r["recommended"] for r in group)/len(group), 2),
            "median_playtime_minutes": median(times) if times else None,
            "playtime_known_n": len(times),
            "playtime_missing_n": len(group) - len(times),
            # small_sample: fewer than PLAYTIME_MIN_GROUP reviews, too few to compare against other groups.
            "playtime_groups": [{"group": b, "n": len(bins[b]), "recommendation_pct": round(100*sum(bins[b])/len(bins[b]), 2),
                                 "small_sample": len(bins[b]) < PLAYTIME_MIN_GROUP}
                                for b in ["<1h", "1-5h", "5-20h", "20h+"] if bins[b]]})
    return result

def text_length(text):
    """Count letters and digits only, so punctuation, emoji and spaces do not make a review look longer."""
    return len(re.sub(r"[\W_]", "", text or ""))

def _allocate(language_groups, target):
    quotas = {language: 0 for language, _ in language_groups}
    # Give each language a seat when possible, then distribute remaining seats by size.
    if target >= len(language_groups):
        for language, _ in language_groups:
            quotas[language] = 1
    remaining = target - sum(quotas.values())
    capacities = {language: len(group) - quotas[language] for language, group in language_groups}
    while remaining > 0:
        eligible = [(language, group) for language, group in language_groups if capacities[language] > 0]
        if not eligible:
            break
        total_weight = sum(len(group) for _, group in eligible)
        allocations = {language: min(capacities[language], int(remaining * len(group) / total_weight)) for language, group in eligible}
        for language, amount in allocations.items():
            quotas[language] += amount
            capacities[language] -= amount
        remaining -= sum(allocations.values())
        if remaining:
            for language, _ in sorted(eligible, key=lambda item: (-len(item[1]), item[0])):
                if remaining == 0:
                    break
                if capacities[language] > 0:
                    quotas[language] += 1
                    capacities[language] -= 1
                    remaining -= 1
    return quotas

def sample_reviews(rows, per_game=50, seed=42, min_chars=0, min_negative=0, report=None, min_chars_by_language=None):
    """Pick a VOC subset per game.

    Reviews shorter than min_chars (letters/digits) are skipped; min_chars_by_language overrides
    it per Steam language code (CJK text says more in fewer characters). Seats are split across
    languages, then positive picks are swapped for unpicked negative reviews until each game
    has min_negative negatives, capped at half the game's sample and at what exists.
    """
    rng = random.Random(seed)
    by_game = defaultdict(lambda: defaultdict(list))
    short = Counter()
    for r in rows:
        limit = (min_chars_by_language or {}).get(r.get("language"), min_chars)
        if text_length(r.get("text")) < limit:
            short[r["app_id"]] += 1
            continue
        by_game[r["app_id"]][r.get("language") or "unknown"].append(r)
    sampled, per_game_report = [], {}
    for app_id in sorted(set(by_game) | set(short)):
        language_groups = sorted(by_game[app_id].items())
        pool = [r for _, group in language_groups for r in group]
        target = min(per_game, len(pool))
        quotas = _allocate(language_groups, target)
        picked = []
        for language, group in language_groups:
            picked.extend(rng.sample(group, quotas[language]))
        negatives = [r for r in pool if not r["recommended"]]
        need = min(min_negative, len(negatives), target // 2)
        picked_ids = {id(r) for r in picked}
        spare = [r for r in negatives if id(r) not in picked_ids]
        rng.shuffle(spare)
        swapped = 0
        while sum(not r["recommended"] for r in picked) < need and spare:
            neg = spare.pop()
            positives = [i for i, r in enumerate(picked) if r["recommended"]]
            # Prefer a positive review in the same language so the language mix stays close.
            same = [i for i in positives if (picked[i].get("language") or "unknown") == (neg.get("language") or "unknown")]
            picked[rng.choice(same or positives)] = neg
            swapped += 1
        sampled.extend(picked)
        per_game_report[str(app_id)] = {"eligible": len(pool), "excluded_short": short[app_id],
            "sampled": len(picked), "negative_sampled": sum(not r["recommended"] for r in picked),
            "negative_available": len(negatives), "negative_target": need, "swapped_in_negative": swapped}
    if report is not None:
        report.update({"min_chars": min_chars, "min_chars_by_language": dict(min_chars_by_language or {}),
                       "min_negative": min_negative, "by_game": per_game_report})
    return sampled

def _processed(data):
    ids = set()
    for item in (data or {}).get("processed_ids") or []:
        try:
            ids.add((int(item[0]), str(item[1])))
        except (IndexError, TypeError, ValueError):
            continue
    return ids

def classify_review_voc(rows, categories, llm=None, demo=False, quality=None):
    """quality(dict)를 주면 목록 밖 카테고리를 Other로 바꾼 건수 등 라벨 품질 지표를 기록한다."""
    quality = {} if quality is None else quality
    quality.update(remapped_to_other=0, dropped_invalid_sentiment=0, remapped_categories={},
                   retried_batches=0, dropped_unknown_id_labels=0, unclassified_review_ids=[])
    results = []
    if demo:
        mapping = {"difficult": ("Difficulty", "negative"), "tutorial": ("UX_UI", "negative"),
                   "strategy": ("Strategy", "positive"), "upgrade": ("Progression", "positive"),
                   "crash": ("Performance", "negative"), "repetitive": ("Replayability", "negative")}
        for r in rows:
            for keyword, (category, sentiment) in mapping.items():
                if keyword in r["text"].lower():
                    results.append({"app_id": r["app_id"], "review_id": r["review_id"], "category": category, "sentiment": sentiment})
        return results
    for start in range(0, len(rows), 8):
        batch = rows[start:start+8]
        allowed = {(r["app_id"], str(r["review_id"])) for r in batch}
        prompt = ("Classify each review by aspects. category MUST be one of these exact codes: " + ", ".join(categories) + ". Use Other when no code fits; never invent new category names. Use exactly ONE code per label object; add separate label objects for multiple aspects. sentiment MUST be positive, negative or neutral. Multiple aspects allowed; do not invent IDs. Return {'labels':[{'app_id':integer,'review_id':string,'category':string,'sentiment':string}],'processed_ids':[[app_id,review_id],...]} including all input IDs in processed_ids, even if no labels.")
        payload = {"categories": categories, "reviews": [{"app_id":r["app_id"], "review_id":r["review_id"], "text":r["text"][:3500]} for r in batch]}
        # LLM이 ID를 빠뜨리거나 지어내면 한 번 다시 요청한다. 그래도 맞지 않으면 아는 ID의 라벨만 쓰고,
        # 지어낸 ID의 라벨은 버리며, 처리되지 않은 리뷰 ID를 품질 지표에 남긴다.
        data = llm.json(prompt, payload)
        if _processed(data) != allowed:
            quality["retried_batches"] += 1
            data = llm.json(prompt, payload)
        missing = allowed - _processed(data)
        quality["unclassified_review_ids"] += sorted(f"{a}:{b}" for a, b in missing)
        for item in data.get("labels") or []:
            try:
                pair = (int(item["app_id"]), str(item["review_id"]))
            except (KeyError, TypeError, ValueError):
                pair = None
            if pair not in allowed or pair in missing:
                quality["dropped_unknown_id_labels"] += 1
                continue
            if item["sentiment"] not in {"positive","negative","neutral"}:
                quality["dropped_invalid_sentiment"] += 1
                continue
            # LLM이 "Difficulty, Balance"처럼 여러 코드를 한 라벨에 묶는 경우 각각의 라벨로 나눈다.
            parts = [c.strip() for c in re.split(r"[,;]", str(item["category"])) if c.strip()] or ["Other"]
            if len(parts) > 1:
                quality["split_multi_category"] = quality.get("split_multi_category", 0) + 1
            for category in parts:
                category = {"UX/UI": "UX_UI", "UX UI": "UX_UI"}.get(category, category)
                if category not in categories:
                    quality["remapped_to_other"] += 1
                    name = category[:40]
                    quality["remapped_categories"][name] = quality["remapped_categories"].get(name, 0) + 1
                    category = "Other"
                results.append({"app_id":pair[0], "review_id":pair[1], "category":category, "sentiment":item["sentiment"]})
    return list({tuple(x.values()):x for x in results}.values())

def summarize_voc(labels):
    """Category x sentiment counts of distinct reviews (a review labelled twice the same way counts once)."""
    reviews = defaultdict(dict)
    for r in labels:
        reviews[(r["category"], r["sentiment"])].setdefault((r["app_id"], str(r["review_id"])), r)
    ordered = sorted(reviews.items(), key=lambda item: (-len(item[1]), item[0]))
    return [{"category": c, "sentiment": s, "review_count": len(rows),
             "evidence": [{"app_id": r["app_id"], "review_id": r["review_id"]} for r in list(rows.values())[:5]]}
            for (c, s), rows in ordered]

def write_csv(path, rows, fields):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            # Prevent spreadsheet formula execution from untrusted input.
            writer.writerow({k: ("'"+v if isinstance(v,str) and v.lstrip().startswith(("=", "+", "-", "@")) else v) for k,v in row.items()})
