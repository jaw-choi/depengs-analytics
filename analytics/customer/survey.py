"""Config-driven Forms answer normalization and deterministic aggregation."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from statistics import mean, median

from .forms_io import FormsError

DEFAULT_MAP = Path(__file__).parent / "config/survey_v2_map.json"
MISSING = ("not_shown", "unanswered", "not_experienced", "not_applicable", "unknown", "invalid")


def schema_fingerprint(schema):
    # Ignore ephemeral revisionId; preserve question wording, order, options and routing.
    body = json.dumps({"formId": schema["formId"], "items": schema.get("items", [])},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def load_mapping(path=DEFAULT_MAP):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def validate_mapping(schema, mapping):
    if schema.get("formId") != mapping["form_id"]:
        raise FormsError("survey mapping form ID mismatch")
    if schema_fingerprint(schema) != mapping["schema_fingerprint"]:
        raise FormsError("survey schema changed; review question mapping before aggregation")
    observed = []
    for item in schema.get("items", []):
        if "questionItem" in item:
            observed.append(item["questionItem"]["question"]["questionId"])
        observed.extend(q["questionId"] for q in item.get("questionGroupItem", {}).get("questions", []))
    # retired: 폼에서 지운 문항. 예전 응답의 답은 읽지만 현재 폼에는 없어야 한다.
    active = [f for f in mapping["fields"] if not f.get("retired")]
    mapped = [q for f in active for q in f["question_ids"]]
    retired_ids = {q for f in mapping["fields"] if f.get("retired") for q in f["question_ids"]}
    if retired_ids & set(observed):
        raise FormsError("retired question is still in the form; update the mapping")
    paths = [f["path"] for f in mapping["fields"]]
    if len(mapped) != len(set(mapped)) or set(observed) != set(mapped) or len(observed) != len(mapped):
        raise FormsError("survey question IDs must be mapped exactly once")
    if len(paths) != len(set(paths)):
        raise FormsError("duplicate normalized field paths")


def _values(answer):
    if answer is None:
        return []
    if not isinstance(answer, dict) or set(answer) - {"questionId", "textAnswers", "grade"}:
        raise ValueError("unsupported answer format")
    values = answer.get("textAnswers", {}).get("answers", [])
    if not isinstance(values, list) or any(not isinstance(v, dict) or not isinstance(v.get("value"), str) for v in values):
        raise ValueError("invalid text answers")
    return [v["value"].strip() for v in values if v["value"].strip()]


def _parse(field, values):
    unique = list(dict.fromkeys(values))
    if field["kind"] != "multi" and len(unique) != 1:
        raise ValueError("expected one answer")
    if len(unique) > 1 and set(unique).intersection(field.get("exclusive_values", [])):
        raise ValueError("exclusive option combined with another answer")
    if len(unique) == 1 and unique[0] in field.get("not_experienced_values", []):
        return "not_experienced", None, []
    if field["kind"] == "text":
        return "valid", unique[0], []
    if field["kind"] == "integer":
        if not re.fullmatch(r"[0-9]+", unique[0]) or len(unique[0]) > 8 or int(unique[0]) < 1:
            raise ValueError("expected a positive integer wave")
        return "valid", int(unique[0]), []
    if field["kind"] == "score":
        score = field["score_map"].get(unique[0])
        if score is None:
            raise ValueError("unrecognized score label")
        return "valid", score, []
    other = [v for v in unique if v not in field["options"]]
    if other and not field.get("allow_other", False):
        raise ValueError("unrecognized option")
    normalized = [v if v in field["options"] else "__other__" for v in unique]
    normalized = list(dict.fromkeys(normalized))
    return "valid", normalized if field["kind"] == "multi" else normalized[0], other


def _eligibility(field, answers):
    rule = field.get("eligibility")
    if not rule:
        return True
    try:
        values = _values(answers.get(rule["question_id"]))
    except (ValueError, TypeError, AttributeError):
        return None
    if len(values) != 1 or values[0] not in rule["known_values"]:
        return None
    return values[0] in rule["allowed_values"]


def _normalize_field(field, answers):
    raw = {qid: deepcopy(answers[qid]) for qid in field["question_ids"] if qid in answers}
    eligible = _eligibility(field, answers)
    result = {"state": None, "value": None, "eligible": eligible, "raw_answers": raw,
              "other_text": [], "issues": []}
    try:
        values = []
        for qid in field["question_ids"]:
            answer = answers.get(qid)
            if answer is not None and answer.get("questionId", qid) != qid:
                raise ValueError("answer question ID mismatch")
            values.extend(_values(answer))
        if not values:
            result["state"] = field.get("ineligible_missing_state", "not_shown") if eligible is False else "unknown" if eligible is None else "unanswered"
            return result
        if set(values).intersection(field.get("not_applicable_values", [])):
            if len(set(values)) != 1 or eligible is True:
                raise ValueError("not-applicable option conflicts with completion status or other reasons")
            result["state"] = "not_applicable" if eligible is False else "unknown"
            return result
        if eligible is False:
            raise ValueError("answer supplied outside declared eligibility")
        result["state"], result["value"], result["other_text"] = _parse(field, values)
        if eligible is None:
            result["issues"].append("eligibility_unknown")
            result["state"] = "unknown"
            result["value"] = None
        answered_aliases = sum(bool(_values(answers.get(q))) for q in field["question_ids"])
        if answered_aliases > 1:
            result["issues"].append("multiple_alias_answers_merged_once")
    except (ValueError, TypeError, AttributeError) as exc:
        result["state"] = "invalid"
        result["value"] = None
        result["issues"].append(str(exc))
    return result


def normalize_snapshot(snapshot, mapping, *, excluded_response_ids=()):
    validate_mapping(snapshot["schema"], mapping)
    if snapshot.get("form_id") != mapping["form_id"]:
        raise FormsError("snapshot form ID mismatch")
    records = {}
    for response in snapshot["responses"]:
        if response.get("formId", mapping["form_id"]) != mapping["form_id"]:
            raise FormsError("response belongs to another form")
        rid = response.get("responseId")
        if not isinstance(rid, str) or not rid:
            raise FormsError("response ID missing")
        try:
            stamp = datetime.fromisoformat(response["lastSubmittedTime"].replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise FormsError("response submission timestamp invalid") from None
        previous = records.get(rid)
        if previous and stamp == previous[0] and response != previous[1]:
            raise FormsError("conflicting response revisions at the same timestamp")
        if not previous or stamp > previous[0]:
            records[rid] = (stamp, response)
    rows = []
    excluded = set(excluded_response_ids)
    known_ids = {qid for f in mapping["fields"] for qid in f["question_ids"]}
    for rid, (_, response) in sorted(records.items()):
        if rid in excluded:
            continue
        answers = response.get("answers", {})
        if not isinstance(answers, dict):
            raise FormsError("response answers must be an object")
        if set(answers) - known_ids:
            raise FormsError("response has unmapped question IDs")
        rows.append({"response_id": rid, "last_submitted_at": response["lastSubmittedTime"],
                     "fields": {f["path"]: _normalize_field(f, answers) for f in mapping["fields"]}})
    return {"form_id": mapping["form_id"], "mapping_version": mapping["mapping_version"],
            "collected_at": snapshot["collected_at"], "responses_received": len(snapshot["responses"]),
            "responses_unique": len(records), "responses_excluded": len(set(records) & excluded),
            "responses_included": len(rows), "responses": rows}


def _set_path(target, path, value):
    parts = path.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value


def aggregate_responses(normalized, mapping):
    if normalized["form_id"] != mapping["form_id"] or normalized["mapping_version"] != mapping["mapping_version"]:
        raise FormsError("normalized response mapping mismatch")
    result = {"form_id": mapping["form_id"], "mapping_version": mapping["mapping_version"],
              "response_count": normalized["responses_included"], "player_feedback": {}, "metadata": {},
              "limitations": list(mapping["limitations"])}
    for field in mapping["fields"]:
        cells = [r["fields"][field["path"]] for r in normalized["responses"]]
        valid = [c["value"] for c in cells if c["state"] == "valid"]
        summary = {"kind": field["kind"], "total_n": len(cells), "valid_n": len(valid),
                   "eligible_n": sum(c["eligible"] is True for c in cells),
                   "eligibility_unknown_n": sum(c["eligible"] is None for c in cells),
                   "missing_counts": {state: sum(c["state"] == state for c in cells) for state in MISSING},
                   "question_ids": field["question_ids"]}
        if field["kind"] in {"score", "integer"}:
            summary.update(mean=mean(valid) if valid else None, median=median(valid) if valid else None)
            if field["kind"] == "score":
                summary.update(direction=field["direction"], distribution={str(i): valid.count(i) for i in range(1, 6)},
                               low_1_2_rate=sum(v <= 2 for v in valid) / len(valid) if valid else None,
                               high_4_5_rate=sum(v >= 4 for v in valid) / len(valid) if valid else None)
            else:
                summary["distribution"] = {str(k): v for k, v in sorted(Counter(valid).items())}
        elif field["kind"] in {"single", "multi"}:
            counts = Counter(v for value in valid for v in (value if isinstance(value, list) else [value]))
            options = [o for o in field["options"] if o not in field.get("not_applicable_values", [])]
            options += ["__other__"] if field.get("allow_other") else []
            summary["options"] = [{"value": option, "count": counts[option], "denominator": len(valid),
                                   "rate": counts[option] / len(valid) if valid else None} for option in options]
            summary["multiple_selection"] = field["kind"] == "multi"
        else:
            # Text stays in local normalized records for later AI analysis, never in aggregate reports.
            summary["analysis_status"] = "pending_ai_classification" if valid else "no_responses"
        _set_path(result, field["path"], summary)
    return result


def make_survey_report(snapshot, mapping, *, demo=False, excluded_response_ids=()):
    """Survey-only result is partial; gameplay and AI interpretation are not invented."""
    from .converter import convert_detail
    if snapshot.get("demo") is True and not demo:
        raise FormsError("synthetic snapshot requires mock mode")
    normalized = normalize_snapshot(snapshot, mapping, excluded_response_ids=excluded_response_ids)
    aggregate = aggregate_responses(normalized, mapping)
    template_path = Path(__file__).parents[1] / "marketing/marketing_brief.v1.1.json"
    detail = json.loads(template_path.read_text(encoding="utf-8"))
    detail["player_feedback"] = aggregate["player_feedback"]
    detail["analysis_context"]["survey_versions"] = [mapping["survey_version"]]
    detail["coverage"].update(
        survey_responses_received=normalized["responses_unique"],
        survey_responses_included=normalized["responses_included"],
        test_responses_excluded=normalized["responses_excluded"],
    )
    detail["evidence_index"] = [{"evidence_id": "survey-aggregate", "form_id": mapping["form_id"],
                                  "mapping_version": mapping["mapping_version"],
                                  "collected_at": snapshot["collected_at"]}]
    detail["limitations"] = list(mapping["limitations"]) + [
        "설문만 수집한 부분 결과이며 AWS 행동 데이터와 AI 해석은 아직 포함하지 않았습니다.",
        "자유 응답 원문은 로컬 정규화 파일에만 보관하며 주제 분류는 아직 수행하지 않았습니다.",
    ]
    report = convert_detail(detail, data_sources=[{
        "name": "human_playtest_survey", "type": "mock" if demo else "api",
        "uri": snapshot["schema"].get("responderUri"),
        "record_count": normalized["responses_included"], "collected_at": snapshot["collected_at"],
    }], summary=f"설문 응답 {normalized['responses_included']}건을 정규화·집계했습니다. 행동 데이터와 AI 해석은 미포함입니다.",
        demo=demo, status="partial")
    report["metrics"]["survey_collection"] = {
        k: normalized[k] for k in ("responses_received", "responses_unique", "responses_excluded", "responses_included", "mapping_version")
    }
    return normalized, aggregate, report
