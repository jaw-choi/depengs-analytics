"""유행 표현 후보 추출: 근거 검증과 YouTube 수집을 네트워크 없이 확인합니다."""
import json
import unittest
from unittest.mock import patch

from tools.expression_extractor import extract_expressions
from tools.schemas import validate
from tools.trend_collector import (build_trend_report, collect_trends, expression_source_videos,
                                   get_all_category_videos, search_genre_videos, search_naver_titles)

VIDEOS = [
    {"video_id": "v1", "title": "셰프의 킥 넣어봤습니다", "comments": ["이게 바로 셰프의 킥", "ㄹㅇ 맛있겠다"]},
    {"video_id": "v2", "title": "오늘의 브이로그", "comments": ["편집에 셰프의 킥이 있네", "럭키비키잖아"]},
    {"video_id": "v3", "title": "럭키비키 챌린지", "comments": ["좋아요"]},
    {"video_id": "v4", "title": "뉴스 정리", "comments": ["혼자만 나온 말"]},
]


class StubLLM:
    def __init__(self, result):
        self.result, self.inputs = result, []

    def json(self, system, data):
        self.inputs.append(data)
        return self.result


class ExpressionExtractorTests(unittest.TestCase):
    def test_keeps_only_expressions_with_literal_evidence_in_enough_videos(self):
        llm = StubLLM({"expressions": [
            {"expression": "셰프의 킥", "meaning": "결정적 한 수", "video_ids": ["v1"]},
            {"expression": "럭키비키", "meaning": "긍정 마인드", "video_ids": ["v3", "v999"]},
            {"expression": "지어낸 표현", "meaning": "x", "video_ids": ["v1"]},       # 텍스트에 없음
            {"expression": "혼자만 나온 말", "meaning": "x", "video_ids": ["v4"]},    # 영상 1개뿐
            {"expression": "셰프의  킥", "meaning": "중복", "video_ids": ["v2"]},      # 중복
            {"expression": "ㄹㅇ", "meaning": "x", "video_ids": ["v999"]},           # 없는 영상
            "bad"]})
        rows, report = extract_expressions(VIDEOS, llm, "KR", {"min_videos": 2})
        self.assertEqual([r["keyword"] for r in rows], ["셰프의 킥", "럭키비키"])
        self.assertEqual(rows[0]["popularity_raw"], "2")                 # Python이 다시 센 영상 수
        self.assertEqual([e["video_id"] for e in rows[1]["evidence"]], ["v2", "v3"])
        self.assertEqual(rows[1]["evidence"][0]["matched_in"], ["comment"])
        self.assertEqual((report["proposed"], report["dropped"]), (7, 5))
        self.assertIn({"expression": "지어낸 표현", "reason": "not_in_cited_videos"}, report["dropped_items"])
        validate("trends", build_trend_report(rows, "KR"))

    def test_comments_are_truncated_for_llm(self):
        llm = StubLLM({"expressions": []})
        extract_expressions([{"video_id": "v", "title": "t", "comments": ["가" * 500]}], llm, "KR", {"comment_chars": 50})
        self.assertEqual(len(llm.inputs[0]["videos"][0]["comments"][0]), 50)

    def test_no_videos_skips_llm(self):
        llm = StubLLM({})
        self.assertEqual(extract_expressions([], llm)[0], [])
        self.assertEqual(llm.inputs, [])


class YouTubeCollectorTests(unittest.TestCase):
    def fake_get_json(self, url, params):
        self.calls.append((url, params))
        if url.endswith("/videos"):
            return {"items": [{"id": "a", "snippet": {"title": "A", "categoryId": "24"}, "statistics": {"viewCount": "10"}},
                              {"id": "b", "snippet": {"title": "B", "categoryId": "10"}, "statistics": {}}]}
        if params["videoId"] == "b":
            raise RuntimeError("HTTP 403")                                # 댓글 사용 중지 영상
        return {"items": [{"snippet": {"topLevelComment": {"snippet": {"textDisplay": "댓글", "authorDisplayName": "x"}}}}]}

    def test_all_categories_with_comments(self):
        self.calls = []
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}), \
             patch("tools.trend_collector.get_json", side_effect=self.fake_get_json):
            videos = get_all_category_videos("KR", 50, 5)
        self.assertNotIn("videoCategoryId", self.calls[0][1])
        self.assertEqual([v["comments"] for v in videos], [["댓글"], []])
        self.assertNotIn("author", str(videos))
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}),              patch("tools.trend_collector.get_json", side_effect=self.fake_get_json):
            get_all_category_videos("KR", 50, 0, category_id="24")
        self.assertEqual(self.calls[-1][1]["videoCategoryId"], "24")

    def fake_search_json(self, url, params):
        self.calls.append((url, params))
        if url.endswith("/search"):
            ids = {"타워 디펜스": ["a", "b", "e"], "디펜스 게임": ["b", "c", "d", "f"]}[params["q"]]   # b는 두 검색어에 중복
            return {"items": [{"id": {"videoId": i}} for i in ids]}
        if url.endswith("/videos"):
            return {"items": [{"id": "a", "snippet": {"title": "타워 디펜스 꿀잼", "categoryId": "20"}, "statistics": {"viewCount": "5"}},
                              {"id": "b", "snippet": {"title": "신작 디펜스 Trailer", "categoryId": "20"}, "statistics": {}},
                              {"id": "c", "snippet": {"title": "디펜스 운빨 레전드", "categoryId": "20", "channelId": "ch"}, "statistics": {}},
                              {"id": "e", "snippet": {"title": "TOILET TOWER DEFENSE", "categoryId": "20"}, "statistics": {}},
                              {"id": "d", "snippet": {"title": "가족 디펜스 2화", "categoryId": "20", "channelId": "ch"}, "statistics": {}},
                              {"id": "f", "snippet": {"title": "가족 디펜스 3화", "categoryId": "20", "channelId": "ch"}, "statistics": {}}]}
        return {"items": [{"snippet": {"topLevelComment": {"snippet": {"textDisplay": "운빨겜"}}}}]}

    def test_genre_search_dedupes_filters_official_and_fetches_comments(self):
        self.calls = []
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}), \
             patch("tools.trend_collector.get_json", side_effect=self.fake_search_json):
            videos = search_genre_videos("KR", ["타워 디펜스", "디펜스 게임"], per_query=10, comments_per_video=3,
                                         published_within_days=30, exclude_patterns=["trailer"],
                                         title_pattern="[가-힣]", max_per_channel=2)
        searches = [p for u, p in self.calls if u.endswith("/search")]
        self.assertEqual([p["q"] for p in searches], ["타워 디펜스", "디펜스 게임"])
        self.assertEqual((searches[0]["order"], searches[0]["type"], searches[0]["regionCode"]), ("viewCount", "video", "KR"))
        self.assertTrue(searches[0]["publishedAfter"].endswith("Z"))
        lookup = next(p for u, p in self.calls if u.endswith("/videos"))
        self.assertEqual(lookup["id"], "a,b,e,c,d,f")                     # 중복 제거, 순서 유지
        # 트레일러(b)·한글 없는 제목(e)·같은 채널 3번째 영상(f)은 빠지고 댓글도 받지 않음
        self.assertEqual([(v["video_id"], v["query"]) for v in videos],
                         [("a", "타워 디펜스"), ("c", "디펜스 게임"), ("d", "디펜스 게임")])
        self.assertEqual(videos[0]["comments"], ["운빨겜"])
        self.assertEqual(sum(u.endswith("/commentThreads") for u, _ in self.calls), 3)
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}), \
             patch("tools.trend_collector.get_json", side_effect=self.fake_search_json):
            self.assertEqual(len(search_genre_videos("KR", ["타워 디펜스", "디펜스 게임"], limit=2, comments_per_video=0)), 2)

    def test_genre_search_without_queries_or_key_makes_no_calls(self):
        with patch("tools.trend_collector.get_json") as get:
            with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}):
                self.assertEqual(search_genre_videos("KR", []), [])
            with patch.dict("os.environ", {"YOUTUBE_API_KEY": ""}):
                self.assertEqual(search_genre_videos("KR", ["타워 디펜스"]), [])
            get.assert_not_called()

    def test_expression_source_follows_config(self):
        with patch("tools.trend_collector.search_genre_videos", return_value=["s"]) as search, \
             patch("tools.trend_collector.get_all_category_videos", return_value=["p"]) as popular:
            self.assertEqual(expression_source_videos("KR", {"search_queries": ["타워 디펜스"]}), ["s"])   # 기본: 장르 검색
            self.assertEqual(search.call_args.args[1], ["타워 디펜스"])
            self.assertEqual(expression_source_videos("KR", {"video_source": "popular", "category_id": "20"}), ["p"])
            self.assertEqual(popular.call_args.kwargs["category_id"], "20")

    def test_google_trends_is_off_unless_enabled(self):
        import json, tempfile
        from pathlib import Path
        google = [{"keyword": "뉴스", "source": "google_trends"}]
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": ""}), \
             patch("tools.trend_collector.get_trending_searches", return_value=google) as searches, \
             patch("tools.trend_collector.get_popular_videos", return_value=[]):
            rows, _, _ = collect_trends("KR")                              # 기본 설정: Google 인기 검색어 끔
            searches.assert_not_called()
            self.assertEqual(rows, [])
            with tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "config").mkdir()
                (Path(directory) / "config/trend_sources.json").write_text(json.dumps({"google_trends": True}))
                rows, _, _ = collect_trends("KR", root=Path(directory))
            self.assertEqual(rows, google)

    def test_collect_trends_adds_expressions_and_survives_failure(self):
        llm = StubLLM({"expressions": [{"expression": "럭키비키", "meaning": "m", "video_ids": ["v3"]}]})
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}), \
             patch("tools.trend_collector.get_trending_searches", return_value=[]), \
             patch("tools.trend_collector.get_popular_videos", return_value=[]), \
             patch("tools.trend_collector.expression_source_videos", return_value=VIDEOS):
            rows, warnings, failed = collect_trends("KR", llm=llm)
            self.assertEqual([r["trend_type"] for r in rows], ["expression_candidate"])
            with patch("tools.trend_collector.expression_source_videos", side_effect=RuntimeError("HTTP 403")):
                rows, warnings, failed = collect_trends("KR", llm=llm)
            self.assertEqual((rows, failed), ([], ["extract_expressions"]))
            rows, _, _ = collect_trends("KR")                              # LLM 없으면 추출 안 함
            self.assertEqual(rows, [])


class NaverTitleTests(unittest.TestCase):
    def fake_http(self, url, params=None, headers=None, **_):
        import json
        self.calls.append((url, params, headers))
        items = {"cafearticle": [{"title": "<b>랜덤 디펜스</b> 운빨 &quot;갓겜&quot;", "link": "https://cafe.naver.com/x/1"},
                                 {"title": "Random Defense", "link": "https://cafe.naver.com/x/2"}],
                 "blog": [{"title": "<b>랜덤 디펜스</b> 운빨 &quot;갓겜&quot;", "link": "https://blog.naver.com/y/1", "postdate": "20261209"},
                          {"title": "시간순삭 디펜스 후기", "link": "https://blog.naver.com/y/2", "postdate": "20261208",
                           "bloggername": "작성자"}]}
        return json.dumps({"items": items[url.split("/")[-1].split(".")[0]]}).encode()

    def test_cleans_dedupes_filters_and_sends_keys_as_headers(self):
        self.calls = []
        with patch.dict("os.environ", {"NAVER_CLIENT_ID": "id", "NAVER_CLIENT_SECRET": "sec"}), \
             patch("tools.trend_collector.http", side_effect=self.fake_http):
            rows = search_naver_titles(["랜덤 디펜스"], per_query=500, title_pattern="[가-힣]")
        self.assertEqual([r["title"] for r in rows], ['랜덤 디펜스 운빨 "갓겜"', "시간순삭 디펜스 후기"])
        self.assertEqual([r["source"] for r in rows], ["naver_cafe", "naver_blog"])
        self.assertEqual(rows[1]["url"], "https://blog.naver.com/y/2")
        self.assertNotIn("작성자", str(rows))                              # 작성자 정보는 담지 않음
        url, params, headers = self.calls[0]
        self.assertEqual(url, "https://naverapihub.apigw.ntruss.com/search/v1/cafearticle")
        self.assertEqual((params["display"], params["sort"]), (100, "date"))  # 최대 100
        self.assertEqual(headers, {"X-NCP-APIGW-API-KEY-ID": "id", "X-NCP-APIGW-API-KEY": "sec"})
        self.assertNotIn("sec", str(params))                               # 키는 주소에 넣지 않음

    def test_no_keys_makes_no_calls(self):
        with patch.dict("os.environ", {"NAVER_CLIENT_ID": "", "NAVER_CLIENT_SECRET": ""}), \
             patch("tools.trend_collector.http") as http:
            self.assertEqual(search_naver_titles(["타워 디펜스"]), [])
            http.assert_not_called()

    def test_limit_takes_turns_across_queries_and_kinds(self):
        def fake_http(url, params=None, headers=None, **_):
            kind = url.split("/")[-1]
            return json.dumps({"items": [{"title": f"{params['query']} {kind} 글 {i}", "link": f"https://x/{i}"}
                                         for i in range(10)]}).encode()
        with patch.dict("os.environ", {"NAVER_CLIENT_ID": "id", "NAVER_CLIENT_SECRET": "sec"}), \
             patch("tools.trend_collector.http", side_effect=fake_http):
            rows = search_naver_titles(["가 후기", "나 추천"], per_query=10, limit=8)
        self.assertEqual(len(rows), 8)
        pairs = [(r["query"], r["source"]) for r in rows]
        for query in ("가 후기", "나 추천"):                               # 첫 검색어가 상한을 독차지하지 않음
            for source in ("naver_cafe", "naver_blog"):
                self.assertEqual(pairs.count((query, source)), 2)
        self.assertEqual([r["video_id"] for r in rows][:2], ["naver_cafe-1", "naver_cafe-2"])

    def test_collect_trends_no_longer_uses_naver(self):
        llm = StubLLM({"expressions": [{"expression": "셰프의 킥", "meaning": "m", "video_ids": ["v1"]}]})
        with patch.dict("os.environ", {"YOUTUBE_API_KEY": "k", "NAVER_CLIENT_ID": "id", "NAVER_CLIENT_SECRET": "sec"}), \
             patch("tools.trend_collector.get_popular_videos", return_value=[]), \
             patch("tools.trend_collector.expression_source_videos", return_value=VIDEOS), \
             patch("tools.trend_collector.search_naver_titles") as naver:
            collect_trends("KR", llm=llm)
        naver.assert_not_called()                                         # 네이버는 포스팅 참고 글 전용


class ReferencePostTests(unittest.TestCase):
    CONFIG = {"enabled": True, "search_queries": ["디펜스 게임 후기"], "kinds": ["cafearticle", "blog"],
              "per_query": 30, "sort": "sim", "limit": 150, "title_pattern": "[가-힣]", "snippet_chars": 40,
              "exclude_patterns": ["쳐|처들어|그만\\s*(쫌|좀)", "쿠폰", "\\[광고\\]", "방송 ?후기"]}
    ITEMS = [{"title": "<b>디펜스 게임</b> 후기", "description": "합성하는 재미가 좋아요 #디펜스게임 #추천",
              "link": "https://blog/1", "postdate": "20261201"},
             {"title": "디펜스게임추천 그만쫌쳐들어와", "description": "", "link": "https://cafe/2"},
             {"title": "[광고] 디펜스 게임 리뷰", "description": "협찬", "link": "https://blog/3"},
             {"title": "쿠폰 정리", "description": "", "link": "https://blog/4"},
             {"title": "12/8 방송 후기", "description": "", "link": "https://cafe/5"},
             {"title": "랜덤 디펜스 추천", "description": "개꿀잼 게임", "link": "https://cafe/6"},
             {"title": "시간 죽이기 좋은 게임 추천함", "description": "그만쫌처들어와라고 매일 함", "link": "https://cafe/7"}]

    def fake_http(self, url, params=None, headers=None, **_):
        return json.dumps({"items": self.ITEMS}).encode()

    def test_filters_rude_ads_coupons_streams_and_strips_hashtags(self):
        from tools.reference_posts import collect_reference_posts
        with patch.dict("os.environ", {"NAVER_CLIENT_ID": "id", "NAVER_CLIENT_SECRET": "sec"}), \
             patch("tools.trend_collector.http", side_effect=self.fake_http):
            posts, warnings, failed = collect_reference_posts(self.CONFIG)
        self.assertEqual([p["title"] for p in posts], ["디펜스 게임 후기"])   # 비속어('개-')·'쳐'·광고·쿠폰·방송 제외
        self.assertEqual(posts[0]["snippet"], "합성하는 재미가 좋아요")
        self.assertEqual((posts[0]["url"], posts[0]["published_at"]), ("https://blog/1", "20261201"))
        self.assertEqual((warnings, failed), ([], []))

    def test_off_no_keys_and_failure(self):
        from tools.reference_posts import collect_reference_posts
        with patch("tools.trend_collector.http") as http:
            self.assertEqual(collect_reference_posts({**self.CONFIG, "enabled": False}), ([], [], []))
            with patch.dict("os.environ", {"NAVER_CLIENT_ID": "", "NAVER_CLIENT_SECRET": ""}):
                posts, warnings, _ = collect_reference_posts(self.CONFIG)
            http.assert_not_called()
        self.assertEqual(posts, [])
        self.assertIn("NAVER_CLIENT_ID/SECRET not set", warnings[0])
        with patch.dict("os.environ", {"NAVER_CLIENT_ID": "id", "NAVER_CLIENT_SECRET": "sec"}), \
             patch("tools.trend_collector.http", side_effect=RuntimeError("HTTP 401")):
            posts, warnings, failed = collect_reference_posts(self.CONFIG)
        self.assertEqual((posts, failed), ([], ["search_naver_titles"]))
        self.assertEqual(warnings, ["reference posts failed: RuntimeError"])

    def test_copied_phrases_ignores_own_feature_text(self):
        from tools.reference_posts import copied_phrases
        refs = [{"title": "후기", "snippet": "몰려오는 적을 막아 내는 짜릿한 손맛이 최고예요"}]
        posts = {"x": {"text": "몰려오는 적을 막아 내는 짜릿한 손맛이 최고예요!"},
                 "steam": {"text": "같은 종류 펭귄 3마리를 합성해 최대 8등급까지"},
                 "instagram": {"text": "짧은 글"}}
        self.assertEqual(copied_phrases(posts, refs, 15), [("x", "몰려오는적을막아내는짜릿한손맛")])
        refs.append({"title": "같은 종류 펭귄 3마리를 합성해 최대 8등급까지", "snippet": ""})
        own = ["같은 종류 펭귄 3마리를 합성해 최대 8등급까지 키우는 확률 합성"]
        self.assertEqual([c for c, _ in copied_phrases(posts, refs, 15, own)], ["x"])
        self.assertEqual(copied_phrases(posts, [], 15), [])


class OfficialVideoFilterTests(unittest.TestCase):
    def test_config_patterns_exclude_official_promos_only(self):
        from tools.common import ROOT, load
        from tools.trend_collector import is_official_video
        config = load(ROOT / "config/trend_expressions.json")
        cats, pats = config["exclude_category_ids"], config["exclude_title_patterns"]
        def official(title, category="24"):
            return is_official_video({"snippet": {"title": title, "categoryId": category}}, cats, pats)
        for title in ("[MV] 노래", "그룹 M/V", "aespa Teaser", "컴백 티저", "런닝맨 예고편", "Dance Practice"):
            self.assertTrue(official(title), title)
        for title in ("MVP 수상 소감", "오늘 데이트 vlog", "SMV 아님"):
            self.assertFalse(official(title), title)
        self.assertTrue(official("노래 라이브", category="10"))

    def test_expression_step_uses_configured_model(self):
        from tools.llm import LLM
        from tools.trend_collector import _expression_llm
        with patch.dict("os.environ", {"LLM_MODEL": "gpt-4o-mini"}):
            base = LLM("openai")
        self.assertEqual(_expression_llm(base, {"llm_models": {"openai": "gpt-4.1"}}).model, "gpt-4.1")
        self.assertIs(_expression_llm(base, {}), base)
        stub = StubLLM({})
        self.assertIs(_expression_llm(stub, {"llm_models": {"openai": "gpt-4.1"}}), stub)


class ProfanityFilterTests(unittest.TestCase):
    def test_config_patterns_drop_vulgar_slang_but_keep_ordinary_words(self):
        from tools.common import ROOT, load
        config = load(ROOT / "config/trend_expressions.json")
        videos = [{"video_id": f"v{i}", "title": "개웃기네 개귀엽다 진짜 개추 존나 웃김 ㅅㅂ 존잘 존예 존재감 개그 개인기 도파민 개", "comments": []}
                  for i in range(2)]
        words = ["개웃기네", "진짜 개추", "존나 웃김", "ㅅㅂ", "존잘", "존예", "개그", "개인기", "도파민", "개", "존재감"]
        llm = StubLLM({"expressions": [{"expression": w, "meaning": "m", "video_ids": ["v0"]} for w in words]})
        rows, report = extract_expressions(videos, llm, "KR", config)
        self.assertEqual(sorted(r["keyword"] for r in rows), sorted(["개그", "개인기", "도파민", "존재감"]))
        self.assertIn({"expression": "개", "reason": "too_short"}, report["dropped_items"])
        self.assertEqual(sum(d["reason"] == "profanity" for d in report["dropped_items"]), 6)
