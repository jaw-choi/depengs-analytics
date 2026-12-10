"""유행 표현 후보 추출: 근거 검증과 YouTube 수집을 네트워크 없이 확인합니다."""
import unittest
from unittest.mock import patch

from tools.expression_extractor import extract_expressions
from tools.schemas import validate
from tools.trend_collector import build_trend_report, collect_trends, get_all_category_videos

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
             patch("tools.trend_collector.get_all_category_videos", return_value=VIDEOS):
            rows, warnings, failed = collect_trends("KR", llm=llm)
            self.assertEqual([r["trend_type"] for r in rows], ["expression_candidate"])
            with patch("tools.trend_collector.get_all_category_videos", side_effect=RuntimeError("HTTP 403")):
                rows, warnings, failed = collect_trends("KR", llm=llm)
            self.assertEqual((rows, failed), ([], ["extract_expressions"]))
            rows, _, _ = collect_trends("KR")                              # LLM 없으면 추출 안 함
            self.assertEqual(rows, [])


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
