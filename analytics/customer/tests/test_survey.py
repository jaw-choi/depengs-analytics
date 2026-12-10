import pytest
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from analytics.customer.survey import (
    aggregate_responses, load_mapping, make_survey_report, normalize_snapshot,
    schema_fingerprint, validate_mapping,
)
from analytics.customer.forms_io import FormsError
from analytics.customer.validation import validate_report

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]


@pytest.fixture
def mapping():
    return load_mapping()


@pytest.fixture
def snapshot(mapping):
    return {"demo": True, "form_id": mapping["form_id"], "collected_at": "2026-12-09T07:00:00Z",
            "schema": json.loads((HERE / "fixtures/survey_v2.schema.json").read_text(encoding="utf-8")),
            "responses": []}


def field(mapping, suffix):
    return next(f for f in mapping["fields"] if f["path"].endswith(suffix))


def response(mapping, values, rid="r1", time="2026-12-09T07:00:00Z"):
    answers = {}
    for suffix, value in values.items():
        qid = field(mapping, suffix)["question_ids"][0]
        answers[qid] = {"questionId": qid, "textAnswers": {"answers": [
            {"value": v} for v in (value if isinstance(value, list) else [value])]}}
    return {"responseId": rid, "lastSubmittedTime": time, "answers": answers}


def cell(normalized, suffix, row=0):
    return next(v for k, v in normalized["responses"][row]["fields"].items() if k.endswith(suffix))


def test_mapping_is_complete_and_duplicate_removed(snapshot, mapping):
    validate_mapping(snapshot["schema"], mapping)
    assert len(mapping["fields"]) == 54
    assert mapping["question_blocks"] == 33
    assert mapping["physical_sections"] == 13
    assert field(mapping, "noncompletion_reasons")["question_ids"] == ["4e727548"]
    assert "1f398756" not in {q for f in mapping["fields"] for q in f["question_ids"]}


def test_wording_change_blocks_aggregation(snapshot, mapping):
    snapshot["schema"]["items"][0]["title"] += " changed"
    with pytest.raises(FormsError, match="schema changed"):
        normalize_snapshot(snapshot, mapping)


def test_revision_only_does_not_change_fingerprint(snapshot):
    before = schema_fingerprint(snapshot["schema"])
    snapshot["schema"]["revisionId"] = "later"
    assert schema_fingerprint(snapshot["schema"]) == before


def test_mapping_duplicate_ids_rejected(snapshot, mapping):
    mapping["fields"][1]["question_ids"] = mapping["fields"][0]["question_ids"]
    with pytest.raises(FormsError, match="exactly once"):
        normalize_snapshot(snapshot, mapping)


@pytest.mark.parametrize("status,eligible", [
    ("끝까지 완료했다", True), ("중간에 넘겼다", True),
    ("처음부터 건너뛰었다", False), ("튜토리얼을 시작하지 못했다", False),
])
def test_tutorial_branch_missing_states(snapshot, mapping, status, eligible):
    snapshot["responses"] = [response(mapping, {"completion_status": status})]
    normalized = normalize_snapshot(snapshot, mapping)
    assert cell(normalized, "rule_understanding_helpfulness")["state"] == ("unanswered" if eligible else "not_shown")


def test_completed_reason_is_not_applicable_not_dissatisfaction(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"completion_status": "끝까지 완료했다",
        "noncompletion_reasons": "해당 없음(튜토리얼 완료)"})]
    normalized = normalize_snapshot(snapshot, mapping)
    assert cell(normalized, "noncompletion_reasons")["state"] == "not_applicable"
    summary = aggregate_responses(normalized, mapping)["player_feedback"]["tutorial"]["noncompletion_reasons"]
    assert summary["valid_n"] == 0 and summary["eligible_n"] == 0
    assert summary["missing_counts"]["not_applicable"] == 1
    assert all(v["rate"] is None for v in summary["options"])
    assert "해당 없음(튜토리얼 완료)" not in [v["value"] for v in summary["options"]]


@pytest.mark.parametrize("status,values", [
    ("끝까지 완료했다", ["설명이 너무 길었다"]),
    ("중간에 넘겼다", ["해당 없음(튜토리얼 완료)"]),
    ("끝까지 완료했다", ["해당 없음(튜토리얼 완료)", "설명이 너무 길었다"]),
])
def test_inconsistent_completion_reason_invalid(snapshot, mapping, status, values):
    snapshot["responses"] = [response(mapping, {"completion_status": status,"noncompletion_reasons": values})]
    assert cell(normalize_snapshot(snapshot, mapping), "noncompletion_reasons")["state"] == "invalid"


def test_missing_branch_parent_is_unknown_even_with_child_answer(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"rule_understanding_helpfulness": "5점: 매우 그렇다"})]
    normalized = normalize_snapshot(snapshot, mapping)
    assert cell(normalized, "rule_understanding_helpfulness")["state"] == "unknown"
    assert cell(normalized, "rule_understanding_helpfulness")["value"] is None


def test_defeat_wave_optional_and_branch_conflict(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"last_normal_run_result": "패배"}),
                             response(mapping, {"last_normal_run_result": "클리어", "reported_defeat_wave": "15"}, "r2")]
    n = normalize_snapshot(snapshot, mapping)
    assert cell(n, "reported_defeat_wave")["state"] == "unanswered"
    assert cell(n, "reported_defeat_wave", 1)["state"] == "invalid"


@pytest.mark.parametrize("value,expected", [("15", "valid"), ("15웨이브", "invalid"),
    ("0", "invalid"), ("-1", "invalid"), ("3.5", "invalid"), ("", "unanswered")])
def test_wave_validation(snapshot, mapping, value, expected):
    snapshot["responses"] = [response(mapping, {"last_normal_run_result": "패배", "reported_defeat_wave": value})]
    assert cell(normalize_snapshot(snapshot, mapping), "reported_defeat_wave")["state"] == expected


def test_scores_not_experienced_and_exact_statistics(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"satisfaction.unit_merge": v}, f"r{i}")
                             for i, v in enumerate(["5", "4", "1", "미사용", "8"])]
    summary = aggregate_responses(normalize_snapshot(snapshot, mapping), mapping)["player_feedback"]["game_systems"]["satisfaction"]["unit_merge"]
    assert summary["valid_n"] == 3
    assert summary["mean"] == pytest.approx(10/3) and summary["median"] == 4
    assert summary["high_4_5_rate"] == pytest.approx(2/3)
    assert summary["missing_counts"]["not_experienced"] == 1
    assert summary["missing_counts"]["invalid"] == 1
    assert sum(summary["distribution"].values()) == 3


def test_multiple_choice_respondent_denominator_and_other(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"problem_selections": ["글씨가 작거나 읽기 어려웠다", "설정 메뉴를 찾기 어려웠다", "글씨가 작거나 읽기 어려웠다"]}),
        response(mapping, {"problem_selections": ["설정 메뉴를 찾기 어려웠다", "custom private text"]}, "r2")]
    n = normalize_snapshot(snapshot, mapping)
    summary = aggregate_responses(n, mapping)["player_feedback"]["ui_and_controls"]["problem_selections"]
    options = {v["value"]: v for v in summary["options"]}
    assert options["설정 메뉴를 찾기 어려웠다"]["rate"] == 1
    assert options["글씨가 작거나 읽기 어려웠다"]["count"] == 1
    assert options["__other__"]["count"] == 1
    assert cell(n, "problem_selections", 1)["other_text"] == ["custom private text"]
    assert "custom private text" not in json.dumps(summary)


def test_exclusive_checkbox_conflict(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"problem_selections": ["특별히 불편한 점은 없었다", "설정 메뉴를 찾기 어려웠다"]})]
    assert cell(normalize_snapshot(snapshot, mapping), "problem_selections")["state"] == "invalid"


def test_revision_dedup_and_explicit_test_exclusion(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"core_experience.enjoyment": "1"}, "r", "2026-12-09T01:00:00.900Z"),
        response(mapping, {"core_experience.enjoyment": "5"}, "r", "2026-12-09T01:00:00.950Z"),
        response(mapping, {"core_experience.enjoyment": "3"}, "test")]
    n = normalize_snapshot(snapshot, mapping, excluded_response_ids=["test"])
    assert n["responses_received"] == 3 and n["responses_unique"] == 2
    assert n["responses_included"] == 1 and n["responses_excluded"] == 1
    assert cell(n, "core_experience.enjoyment")["value"] == 5


def test_conflicting_revision_rejected(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"core_experience.enjoyment": v}) for v in ["1", "5"]]
    with pytest.raises(FormsError, match="conflicting"):
        normalize_snapshot(snapshot, mapping)


def test_unknown_question_or_wrong_form_rejected(snapshot, mapping):
    r = response(mapping, {})
    r["answers"]["unknown"] = {}
    snapshot["responses"] = [r]
    with pytest.raises(FormsError, match="unmapped"):
        normalize_snapshot(snapshot, mapping)
    r["answers"] = {}
    r["formId"] = "other"
    with pytest.raises(FormsError, match="another form"):
        normalize_snapshot(snapshot, mapping)


def test_zero_response_report_preserves_unknown_statistics(snapshot, mapping):
    normalized, aggregate, report = make_survey_report(snapshot, mapping, demo=True)
    validate_report(report)
    assert report["status"] == "partial" and report["demo"] is True
    assert report["insights"] == []
    assert aggregate["player_feedback"]["core_experience"]["enjoyment"]["mean"] is None
    assert report["metrics"]["coverage"]["survey_responses_included"] == 0
    assert report["metrics"]["coverage"]["events"] is None


def test_free_text_and_combined_metadata_are_local_only(snapshot, mapping):
    snapshot["responses"] = [response(mapping, {"fun_moment_themes": "PRIVATE TEXT", "test_id_and_build_raw": "id and version"})]
    normalized, aggregate, report = make_survey_report(snapshot, mapping, demo=True)
    assert cell(normalized, "test_id_and_build_raw")["value"] == "id and version"
    assert "PRIVATE TEXT" not in json.dumps(report)
    assert "id and version" not in json.dumps(report)


def test_mock_cannot_be_labelled_production(snapshot, mapping):
    with pytest.raises(FormsError, match="mock mode"):
        make_survey_report(snapshot, mapping, demo=False)


def test_cli_offline_collection_and_manifest(tmp_path, snapshot):
    source = tmp_path / "snapshot.json"
    source.write_text(json.dumps(snapshot), encoding="utf-8")
    output = tmp_path / "results"
    result = subprocess.run([sys.executable, "-m", "analytics.customer", "collect-survey", "--snapshot", str(source),
                             "--mode", "mock", "--output-root", str(output)], cwd=ROOT, capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    runs = list(output.iterdir())
    assert len(runs) == 1
    assert json.loads((runs[0] / "manifest.json").read_text())["status"] == "complete"
    validate_report(json.loads((runs[0] / "customer_insight.survey.json").read_text(encoding="utf-8")))


def test_retired_question_is_excluded_from_schema_check_but_old_answers_still_read():
    import copy
    from analytics.customer import survey as sv
    m = copy.deepcopy(sv.load_mapping())
    target = next(f for f in m["fields"] if f["path"].endswith("gaming_days_last_week"))
    assert target.get("retired") is True
    qid = target["question_ids"][0]
    # 현재 폼에는 없는 폐지 문항이 다시 폼에 나타나면 막는다
    schema_items = []
    for f in m["fields"]:
        if f.get("retired"):
            continue
        for q in f["question_ids"]:
            schema_items.append({"itemId": f["item_id"], "questionItem": {"question": {"questionId": q}}})
    schema = {"formId": m["form_id"], "items": schema_items}
    m["schema_fingerprint"] = sv.schema_fingerprint(schema)
    sv.validate_mapping(schema, m)
    bad = {"formId": m["form_id"], "items": schema_items + [{"itemId": "x", "questionItem": {"question": {"questionId": qid}}}]}
    m2 = dict(m, schema_fingerprint=sv.schema_fingerprint(bad))
    with pytest.raises(sv.FormsError):
        sv.validate_mapping(bad, m2)
    # 예전 응답(폐지 문항에 답함)은 그대로 정규화된다
    snapshot = {"form_id": m["form_id"], "collected_at": "2026-12-10T00:00:00+00:00", "schema": schema,
                "responses": [{"responseId": "r1", "lastSubmittedTime": "2026-12-09T10:00:00Z",
                               "answers": {qid: {"questionId": qid, "textAnswers": {"answers": [{"value": "3~4일"}]}}}}]}
    out = sv.normalize_snapshot(snapshot, m)
    assert out["responses"][0]["fields"][target["path"]]["value"] == "3~4일"
