from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from analytics.customer.pipeline import generate_report, filter_survey_period
from analytics.customer.telemetry import analysis_scope, build_queries, assemble_telemetry, result_rows
from analytics.customer.survey import load_mapping
from analytics.customer.insight_ai import scrub_text
from analytics.mcp.backends import DuckDBBackend
from analytics.mcp.sample_data import generate_events


@pytest.fixture
def scope():
    return analysis_scope("2026-12-09", "2026-12-09", now=datetime(2026, 12, 10, tzinfo=timezone.utc))


@pytest.fixture
def telemetry(scope):
    events = generate_events(day="2026-12-09")
    # Remove an ending, add a duplicate starting, and add excluded dev data.
    ending = next(e for e in events if e["event_name"] == "run_summary")
    events.remove(ending)
    starting = next(e for e in events if e["event_name"] == "run_start")
    events += [deepcopy(starting), {**starting, "app_version": "test", "run_id": "ignored"}]
    backend = DuckDBBackend(events)
    results = {}
    for query in build_queries(scope):
        result = backend.run(query["sql"], 1001)
        results[query["name"]] = {"rows": result_rows(result.columns, result.rows), "query_execution_id": query["name"]}
    data = assemble_telemetry(results)
    assert data["coverage"]["runs_started"] == len({e["run_id"] for e in events if e["event_name"] == "run_start" and e["app_version"] != "test" and not e["app_version"].endswith("-dev")})
    assert data["coverage"]["runs_without_summary"] == 1
    assert data["coverage"]["summary_without_start_count"] == 0
    return data


@pytest.fixture
def snapshot():
    root = Path(__file__).resolve().parents[1]
    return {"form_id": load_mapping()["form_id"], "collected_at": "2026-12-10T00:00:00Z",
            "schema": json.loads((root / "fixtures/survey_v2.schema.json").read_text(encoding="utf-8")), "responses": []}


class Analyzer:
    """Theme-only model stub (current output contract)."""
    def __init__(self, unknown=False, numeric=False):
        self.unknown, self.numeric = unknown, numeric

    def analyze(self, packet):
        themes = [{"text_ids": ["invented" if self.unknown else t["text_id"]], "label": "증강 선택",
                   "category": "Strategy", "sentiment": "positive",
                   "recommendation": "고객 999명이 원합니다." if self.numeric else "선택지 설명을 확인하세요."}
                  for t in packet["texts"][:1]]
        return {"summary": "제한적인 관찰입니다.", "themes": themes, "limitations": []}, {"model_id": "test"}


def test_merged_report_without_survey_is_grounded(snapshot, telemetry, scope):
    report, _ = generate_report(snapshot, load_mapping(), telemetry, scope, Analyzer(), run_id="20261210T000000Z-12345678", demo=True)
    assert report["status"] == "success"
    assert report["metrics"]["coverage"]["survey_responses_included"] == 0
    assert report["metrics"]["analysis_context"]["exclude_test_responses"] is False
    assert report["metrics"]["analysis_context"]["period_start"] == scope["start_utc"]
    assert {i["source_type"] for i in report["insights"]} == {"gameplay_telemetry"}
    assert all(not i["marketing_eligible"] for i in report["insights"])
    assert any("설문 응답이 없어" in s for s in report["limitations"])


def test_ai_is_not_needed_for_code_insights(snapshot, telemetry, scope, monkeypatch):
    # No free-text answers -> the model is not called and code-written insights are still delivered.
    # Pin the playtest start so the test does not depend on config/depengs.json.
    from datetime import date
    from analytics.customer import insight_ai
    monkeypatch.setattr(insight_ai, "playtest_start", lambda: date(2026, 12, 10))
    report, _ = generate_report(snapshot, load_mapping(), telemetry, scope, Analyzer(unknown=True), run_id="20261210T000000Z-12345678", demo=True)
    assert report["status"] == "success"
    assert report["metrics"]["analysis"]["ai_status"] == "skipped"
    assert report["metrics"]["analysis_context"]["data_origin"] == "internal_test"
    assert all(i["finding"].startswith("[내부 테스트]") for i in report["insights"])


def test_scope_and_submission_cohort(scope, snapshot):
    tampered = {**scope, "start_utc": "injected"}
    with pytest.raises(ValueError):
        build_queries(tampered)
    with pytest.raises(ValueError):
        analysis_scope("2026-01-01", "2026-12-09")
    snapshot["responses"] = [
        {"createTime": "2026-12-08T14:59:59Z", "lastSubmittedTime": "2026-12-09T01:00:00Z"},
        {"createTime": "2026-12-08T15:00:00Z", "lastSubmittedTime": "2026-12-09T01:00:00Z"}]
    assert len(filter_survey_period(snapshot, scope)["responses"]) == 1


def test_redaction():
    assert "test@example.com" not in scrub_text("email test@example.com phone 010-1234-5678 https://example.com")
    assert "010-1234" not in scrub_text("010-1234-5678")
