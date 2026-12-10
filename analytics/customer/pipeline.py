"""Shared merge and AI-analysis logic, independent of Lambda or local execution."""
from copy import deepcopy
from datetime import datetime

from .insight_ai import interpret
from .survey import make_survey_report
from .validation import validate_report


def filter_survey_period(snapshot, scope):
    result = deepcopy(snapshot)
    lower = datetime.fromisoformat(scope["start_utc"])
    upper = datetime.fromisoformat(scope["end_utc_exclusive"])
    as_of = datetime.fromisoformat(scope["as_of"])
    selected = []
    for response in result["responses"]:
        # Cohort by original submission, latest revision observed at collection time.
        submitted = datetime.fromisoformat(response.get("createTime", response["lastSubmittedTime"]).replace("Z", "+00:00"))
        edited = datetime.fromisoformat(response["lastSubmittedTime"].replace("Z", "+00:00"))
        if submitted.utcoffset() is None or edited.utcoffset() is None:
            raise ValueError("survey timestamps require timezones")
        if lower <= submitted < upper and edited <= as_of:
            selected.append(response)
    result["responses"] = selected
    result["response_count"] = len(selected)
    return result


def generate_report(snapshot, mapping, telemetry, scope, analyzer, *, run_id, demo=False):
    selected = filter_survey_period(snapshot, scope)
    normalized, aggregates, report = make_survey_report(selected, mapping, demo=demo)
    report["run_id"] = run_id
    report["metrics"]["analysis_context"].update(scope)
    report["metrics"]["analysis_context"].update(
        period_start=scope["start_utc"], period_end=scope["end_utc_exclusive"],
        collection_context="gameplay_and_survey", exclude_test_responses=False)
    report["metrics"]["analysis_context"]["app_versions"] = [v["app_version"] for v in telemetry["versions"]]
    report["metrics"]["telemetry"] = deepcopy(telemetry)
    report["metrics"]["coverage"].update(telemetry["coverage"])
    report["metrics"]["coverage"]["matched_survey_responses"] = None
    report["metrics"]["coverage"]["survey_match_rate"] = None
    report["metrics"]["common_metrics"] = {
        "run_outcomes": telemetry["outcomes"], "tutorial_progress": telemetry["tutorial"],
        "language_usage": telemetry["languages"],
        "crashes": {"reported_events": telemetry["coverage"]["crash_events"],
                    "affected_sessions": telemetry["coverage"]["crash_sessions"]},
        "participant_retry_rate": None, "retention": None,
    }
    report["metrics"]["game_specific_metrics"] = {
        "performance_by_mode": telemetry["outcomes"], "wave_end_distribution": telemetry["waves"],
        "feature_totals": telemetry["features"],
    }
    report["metrics"]["evidence_index"] += [{"evidence_id": "athena-" + q["name"], **q} for q in telemetry["queries"]]
    report["data_sources"].append({"name": "athena_gameplay_events", "type": "mock" if demo else "athena",
                                   "uri": "athena://game_analytics/events_live",
                                   "record_count": telemetry["coverage"]["events"], "collected_at": scope["as_of"]})
    report["limitations"] = list(mapping["limitations"]) + [
        "플레이 로그와 설문은 개인별 식별자가 없어 별도로 분석했습니다.",
        "판 결과는 기간 내 시작한 판과 같은 기간에 도착·관측된 종료 요약을 연결한 결과입니다.",
        "종료 요약 누락은 기간 경계·지연 전송·구버전 등일 수 있으며 이탈로 확정하지 않습니다.",
        "OS 지역과 선택 언어로 국적·거주 국가를 확정하지 않습니다.",
        "위시리스트·구매·광고 전환 데이터는 이번 분석에 포함하지 않습니다.",
        "설문은 최초 제출 시각으로 기간을 선택하고 수집 시점까지의 수정 내용을 사용합니다.",
        "설문에는 자동 테스트 응답 표식이 없어 테스트 응답을 자동 제외하지 않았습니다.",
    ]
    if not normalized["responses_included"]:
        report["limitations"].append("분석 기간의 설문 응답이 없어 고객 만족도와 의향을 평가할 수 없습니다.")
    if demo:
        report["limitations"].append("Mock data for development only; not real customer findings.")
    artifacts = {"normalized": normalized, "survey_aggregates": aggregates}
    try:
        artifacts["ai"] = interpret(report, normalized, analyzer)
        report["status"] = "success"
    except Exception as exc:
        report["status"] = "partial"
        report["summary"] = "플레이 로그와 설문 집계는 완료했지만 해석 규칙 또는 근거 검증에 실패했습니다. 인사이트는 전달하지 않습니다."
        report["insights"] = []
        report["metrics"]["analysis"] = {"status": "failed", "error_type": type(exc).__name__}
        report["limitations"].append("해석 규칙 또는 근거 검증 실패로 부분 결과만 생성했습니다.")
    if demo:
        report["summary"] = "[MOCK] " + report["summary"].removeprefix("[MOCK] ")
    validate_report(report)
    return report, artifacts
