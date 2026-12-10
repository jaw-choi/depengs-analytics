from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from analytics.customer.converter import convert_detail
from analytics.customer.validation import CONTRACT_DIR, ContractError, validate_report

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]


@pytest.fixture
def envelope():
    return json.loads((HERE / "fixtures/detail.mock.json").read_text(encoding="utf-8"))


@pytest.fixture
def report(envelope):
    return convert_detail(envelope["detail"], data_sources=envelope["data_sources"],
                          summary=envelope["summary"], status=envelope["status"], demo=True)


def test_supplied_example_passes():
    validate_report(json.loads((CONTRACT_DIR / "customer_insight.example.json").read_text(encoding="utf-8")))


def test_conversion_preserves_metrics_and_sources(envelope, report):
    assert report["schema_version"] == "1.0"
    assert report["agent_name"] == "customer_agent"
    assert report["demo"] is True
    assert report["metrics"]["coverage"] == envelope["detail"]["coverage"]
    assert report["metrics"]["player_feedback"] == envelope["detail"]["player_feedback"]
    assert {i["source_type"] for i in report["insights"]} == {"human", "gameplay_telemetry"}
    assert "response_metadata_fields" not in report["metrics"]
    assert "marketing_hypotheses" not in report["metrics"]
    report["metrics"]["coverage"]["sessions"] = 999
    assert envelope["detail"]["coverage"]["sessions"] == 8


@pytest.mark.parametrize("change,match", [
    (lambda r: r.update(schema_version="1.1.0"), "schema_version"),
    (lambda r: r.update(generated_at="2026-12-09T00:00:00"), "generated_at"),
    (lambda r: r.update(run_id="../unsafe"), "run_id"),
    (lambda r: r.update(demo=False), "mock data source"),
    (lambda r: r.update(summary="  "), "summary"),
    (lambda r: r.update(data_sources=[]), "data source"),
    (lambda r: r["insights"].append(deepcopy(r["insights"][0])), "duplicate"),
    (lambda r: r["insights"][0].update(source_type="ai", marketing_eligible=True), "AI insights"),
    (lambda r: r["insights"][0].update(source_type="competitor_review"), "Customer contract source"),
    (lambda r: r["insights"][0].update(category="UX/UI"), "category"),
    (lambda r: r["insights"][0].update(finding=" "), "finding"),
    (lambda r: r["insights"][0].pop("marketing_eligible"), "explicit"),
    (lambda r: r["insights"][0].update(extra="not allowed"), "Additional properties"),
    (lambda r: r["insights"][0].update(evidence=[]), "evidence"),
    (lambda r: r["insights"][0]["evidence"].pop(), "sample_size evidence"),
    (lambda r: r["insights"][0]["evidence"][1].update(value=0), "positive integer"),
    (lambda r: r["insights"][0]["evidence"][0].update(value="83%"), "numeric"),
    (lambda r: r["insights"][0]["evidence"][0].update(value=0.2), "does not match"),
    (lambda r: r["insights"][0]["evidence"][0].update(description="metrics.missing"), "not found"),
    (lambda r: r["metrics"].update(bad=float("nan")), "non-finite"),
    (lambda r: r["data_sources"][0].update(collected_at="2026-12-09"), "collected_at"),
])
def test_invalid_reports_rejected(report, change, match):
    change(report)
    with pytest.raises(ContractError, match=match):
        validate_report(report)


@pytest.mark.parametrize("status", ["partial", "failed"])
def test_non_success_statuses_remain_non_success(envelope, status):
    result = convert_detail(envelope["detail"], data_sources=[], summary="Source unavailable",
                            demo=False, status=status)
    assert result["status"] == status


def test_ai_analyzing_human_feedback_does_not_change_source(report):
    assert report["insights"][0]["source_type"] == "human"
    report["insights"][0].update(source_type="ai", marketing_eligible=False)
    validate_report(report)


def test_blank_template_does_not_invent_insights():
    detail = json.loads((ROOT / "analytics/marketing/marketing_brief.v1.1.json").read_text(encoding="utf-8"))
    result = convert_detail(detail, data_sources=[], summary="No collection yet", status="partial", demo=False)
    assert result["insights"] == []
    assert result["metrics"]["coverage"]["events"] is None


def test_unsupported_input_version(envelope):
    envelope["detail"]["schema_version"] = "99"
    with pytest.raises(ContractError, match="unsupported"):
        convert_detail(envelope["detail"], data_sources=[], summary="test", status="failed", demo=True)


def test_cli_success_and_failed_conversion_preserves_output(tmp_path, envelope):
    output = tmp_path / "report.json"
    command = [sys.executable, "-m", "analytics.customer", "convert",
               str(HERE / "fixtures/detail.mock.json"), "--mode", "mock", "--output", str(output)]
    assert subprocess.run(command, cwd=ROOT, capture_output=True).returncode == 0
    original = output.read_bytes()
    validate_report(json.loads(original))
    envelope["detail"]["findings"][0]["evidence"][0]["value"] = -1
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(envelope), encoding="utf-8")
    command[4] = str(bad)
    assert subprocess.run(command, cwd=ROOT, capture_output=True).returncode != 0
    assert output.read_bytes() == original
