"""언어별 시장 분석 비교 계산 테스트."""
import unittest

from tools.language_insights import compare_languages


def report(neg_content, n_reviews=100, rec=90.0):
    """게임 1의 비추천 리뷰 20건 중 neg_content건이 콘텐츠 불만, 추천 리뷰 30건 중 6건이 콘텐츠 긍정."""
    return {"metrics": {
        "review_count": n_reviews,
        "statistics": [{"app_id": 1, "n": n_reviews, "recommendation_pct": rec}],
        "sampling": {"by_game": {"1": {"sampled": 50, "negative_sampled": 20}}},
        "voc_by_game": {"1": [{"category": "Content", "sentiment": "negative", "review_count": neg_content},
                              {"category": "Content", "sentiment": "positive", "review_count": 6},
                              {"category": "Other", "sentiment": "negative", "review_count": 9}]}}}


class LanguageInsightTests(unittest.TestCase):
    def test_distinct_language_signal_uses_same_sentiment_base(self):
        reports = {"koreana": report(16, rec=70.0), "english": report(2), "japanese": report(3), "tchinese": report(2)}
        result = compare_languages(reports, {1: "G"}, {"Content": "콘텐츠"})
        korean = result["languages"]["koreana"]
        self.assertEqual(korean["weaknesses"][0], "G · 콘텐츠 (16/20, 80%)")      # 분모 = 비추천 표본 20
        self.assertEqual(korean["strengths"][0], "G · 콘텐츠 (6/30, 20%)")        # 분모 = 추천 표본 30
        self.assertTrue(any("불만을 더 많이 언급: 80%" in x for x in korean["distinct"]))
        self.assertTrue(any("추천율 70.0% (낮음" in x for x in korean["distinct"]))
        self.assertFalse(any("기타" in x or "Other" in x for x in korean["weaknesses"]))   # 기타는 제외
        self.assertIn("G 콘텐츠 긍정 (4/4개 언어)", result["common"])

    def test_small_bases_are_not_compared(self):
        small = report(5)
        small["metrics"]["sampling"]["by_game"]["1"] = {"sampled": 10, "negative_sampled": 5}
        result = compare_languages({"koreana": small, "english": report(2), "japanese": report(2)}, {1: "G"})
        self.assertEqual(result["languages"]["koreana"]["weaknesses"], [])
        self.assertFalse(any("불만" in x for x in result["languages"]["koreana"]["distinct"]))


if __name__ == "__main__":
    unittest.main()
