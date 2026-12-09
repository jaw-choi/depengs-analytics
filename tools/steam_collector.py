"""Steam에서 게임 상세 정보와 사용자 리뷰를 가져오는 기능을 제공합니다."""
import time
from html.parser import HTMLParser
from datetime import datetime, timezone
from .common import get_json, now

class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
    def handle_data(self, data):
        self.parts.append(data)

def strip_html(value):
    parser = PlainText()
    parser.feed(value or "")
    return " ".join(" ".join(parser.parts).split())

def get_game_details(app_id, fallback=None):
    app_id = int(app_id)
    url = "https://store.steampowered.com/api/appdetails"
    try:
        result = get_json(url, {"appids": app_id, "l": "english", "cc": "us"})[str(app_id)]
        if not result.get("success"):
            raise ValueError("Store details unavailable")
        d = result["data"]
        return {"app_id": app_id, "name": d["name"], "description": strip_html(d.get("about_the_game") or d.get("short_description")),
                "genres": [g["description"] for g in d.get("genres", [])],
                "price": d.get("price_overview", {}).get("final_formatted"),
                "is_free": d.get("is_free"), "release_date": d.get("release_date", {}).get("date"),
                "source_url": f"https://store.steampowered.com/app/{app_id}/", "collected_at": now()}
    except (RuntimeError, KeyError, ValueError):
        if not fallback or not fallback.get("description"):
            raise
        return {"app_id": app_id, **fallback, "source_url": f"https://store.steampowered.com/app/{app_id}/", "collected_at": now(), "source": "manual"}

REVIEWS_URL = "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/"
# IUserReviewsService enum 값 (2026-12 실측): filter 0=Helpful(기본, 최근 30일), 1=Recent, 2=Updated, 3=Funny
# purchase_type 0=Steam(기본), 1=All, 2=Non-Steam
FILTER_RECENT = 1
PURCHASE_ALL = 1


def get_game_reviews(app_id, limit=200, language="all"):
    """Recent sample, not a random sample or all-time rating. No Steam user ID retained.

    기존 store.steampowered.com/appreviews 엔드포인트는 폐기되어(홈으로 302) IUserReviewsService를 사용한다.
    """
    cursor = "*"
    seen = set()
    rows = []
    for _ in range(max(5, (limit + 99) // 100 + 5)):
        result = get_json(REVIEWS_URL, {
            "appid": int(app_id), "filter": FILTER_RECENT, "languages[0]": language or "all",
            "review_type": 0, "purchase_type": PURCHASE_ALL, "num_per_page": min(100, limit),
            "cursor": cursor, "filter_offtopic_activity": 1})
        if not isinstance(result.get("response"), dict):
            raise ValueError("Steam review API returned unexpected response")
        result = result["response"]
        for review in result.get("reviews", []):
            rid = str(review["recommendationid"])
            if rid in seen or not review.get("review", "").strip():
                continue
            seen.add(rid)
            rows.append({"app_id": int(app_id), "review_id": rid,
                         "text": review["review"], "recommended": review["voted_up"],
                         "playtime_minutes": review.get("author", {}).get("playtime_at_review"),
                         "created_at": datetime.fromtimestamp(review["timestamp_created"], timezone.utc).isoformat(),
                         "language": review.get("language"), "votes_up": review.get("votes_up", 0),
                         "source_url": f"https://store.steampowered.com/app/{int(app_id)}/#app_reviews"})
            if len(rows) >= limit:
                return rows
        next_cursor = result.get("cursor")
        if not result.get("reviews") or not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
        time.sleep(0.6)
    return rows
