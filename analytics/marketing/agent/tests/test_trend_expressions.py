"""유행 표현 후보 추출: 근거 검증과 YouTube 수집을 네트워크 없이 확인합니다."""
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
        self.assertTrue(url.endswith("/v1/search/cafearticle.json"))
        self.assertEqual((params["display"], params["sort"]), (100, "date"))  # 최대 100
        self.assertEqual(headers, {"X-Naver-Client-Id": "id", "X-Naver-Client-Secret": "sec"})
        self.assertNotIn("sec", str(params))                               # 키는 주소에 넣지 않음

    def test_no_keys_makes_no_calls(self):
        with patch.dict("os.environ", {"NAVER_CLIENT_ID": "", "NAVER_CLIENT_SECRET": ""}), \
             patch("tools.trend_collector.http") as http:
            self.assertEqual(search_naver_titles(["타워 디펜스"]), [])
            http.assert_not_called()

    def test_naver_titles_join_extraction_and_failure_keeps_youtube(self):
        naver = [{"video_id": "naver_cafe-1", "title": "럭키비키 디펜스", "source": "naver_cafe",
                  "url": "https://cafe.naver.com/x/1", "comments": []}]
        llm = StubLLM({"expressions": [{"expression": "럭키비키", "meaning": "m", "video_ids": ["v3"]}]})
        import json, tempfile
        from pathlib import Path
        from tools.common import ROOT, load
        env = {"YOUTUBE_API_KEY": "k", "NAVER_CLIENT_ID": "id", "NAVER_CLIENT_SECRET": "sec"}
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "config").mkdir()
        config = load(ROOT / "config/trend_expressions.json")
        config["naver"] = {**config.get("naver", {}), "enabled": True}       # 기본은 꺼짐, 여기서만 켬
        (root / "config/trend_expressions.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        with patch.dict("os.environ", env), \
             patch("tools.trend_collector.get_popular_videos", return_value=[]), \
             patch("tools.trend_collector.expression_source_videos", return_value=VIDEOS), \
             patch("tools.trend_collector.naver_source_titles", return_value=naver):
            rows, _, failed = collect_trends("KR", llm=llm, root=root)
            evidence = rows[0]["evidence"]
            self.assertEqual([(e["source"], e["url"]) for e in evidence],
                             [("youtube", "https://www.youtube.com/watch?v=v2"), ("youtube", "https://www.youtube.com/watch?v=v3"),
                              ("naver_cafe", "https://cafe.naver.com/x/1")])
            self.assertEqual(rows[0]["evidence_sources"], {"naver_cafe": 1, "youtube": 2})
            self.assertEqual(rows[0]["source"], "youtube_expression")        # Discord 구분용 이름 유지
            self.assertEqual(failed, [])
            with patch("tools.trend_collector.naver_source_titles", side_effect=RuntimeError("HTTP 401")):
                rows, warnings, failed = collect_trends("KR", llm=llm, root=root)
            self.assertEqual(rows[0]["evidence_sources"], {"youtube": 2})    # 네이버 실패해도 YouTube로 계속
            self.assertEqual(failed, ["search_naver_titles"])
            self.assertIn("search_naver_titles failed: RuntimeError", warnings)
            rows, warnings, _ = collect_trends("KR", llm=llm)               # 실제 설정(꺼짐): 네이버 호출 안 함
            self.assertEqual(rows[0]["evidence_sources"], {"youtube": 2})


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
