from unittest.mock import Mock
import json

import pytest

from analytics.customer import cloud, cloud_client
from analytics.customer.infra.build_template import build_template


def test_failure_uses_prepared_job_and_always_releases(monkeypatch):
    job = {"run_id": "20261209T000000Z-12345678", "scope": {}, "root": "runs/test", "publish": False}
    write, release = Mock(), Mock()
    monkeypatch.setattr(cloud, "write_json", write)
    monkeypatch.setattr(cloud, "release", release)
    result = cloud.failure({"prepared": {"value": job}, "error": {"Error": "AthenaQueryFailed", "Cause": "private content"}})
    assert result["status"] == "failed"
    assert "private content" not in json.dumps(write.call_args.args[1])
    release.assert_called_once_with(job)


def test_publish_false_validates_and_does_not_deliver(monkeypatch):
    from pathlib import Path
    report = json.loads((Path(__file__).resolve().parents[1] / "contracts/customer_insight.example.json").read_text(encoding="utf-8-sig"))
    report["demo"] = False
    report["run_id"] = "example-customer-0001"
    report["data_sources"] = [{"name": "real", "type": "athena"}]
    job = {"run_id": report["run_id"], "root": "runs/run", "publish": False}
    monkeypatch.setenv("WORKSPACE_BUCKET", "private-workspace")
    monkeypatch.setattr(cloud, "read_json", lambda key: report)
    monkeypatch.setattr(cloud, "write_json", Mock())
    monkeypatch.setattr(cloud, "release", Mock())
    publish = Mock()
    monkeypatch.setattr(cloud, "publish_report", publish)
    result = cloud.publish(job, {"key": "runs/run/customer_insight.json"})
    assert result["delivery"] == {"published": False}
    publish.assert_not_called()


def test_handler_hides_sensitive_provider_errors(monkeypatch):
    monkeypatch.setattr(cloud, "prepare", Mock(side_effect=ValueError("secret content")))
    with pytest.raises(RuntimeError, match="ValueError") as exc:
        cloud.handler({"action": "prepare", "request": {}}, None)
    assert "secret content" not in str(exc.value)


def test_client_rejects_other_workflows(monkeypatch):
    monkeypatch.setattr(cloud_client, "settings", lambda: {"machine": "arn:aws:states:r:a:stateMachine:expected"})
    with pytest.raises(ValueError, match="configured"):
        cloud_client.get_analysis("arn:aws:states:r:a:execution:other:id")


def test_template_has_no_eks_or_credentials_and_bounds_execution():
    template = build_template()
    resources = template["Resources"]
    assert not any(r["Type"].startswith(("AWS::EKS", "AWS::EC2")) for r in resources.values())
    assert "SecretString" not in json.dumps(template)
    assert resources["Workflow"]["Properties"]["Definition"]["TimeoutSeconds"] == 900
    assert resources["Workgroup"]["Properties"]["WorkGroupConfiguration"]["EnforceWorkGroupConfiguration"] is True


def test_hourly_schedule_is_scoped_and_publishes_cumulative_window():
    template = build_template()
    resources = template["Resources"]
    schedule = resources["HourlySchedule"]["Properties"]
    assert schedule["ScheduleExpression"] == "cron(5 * * * ? *)"
    assert schedule["ScheduleExpressionTimezone"] == "Asia/Seoul"
    assert schedule["State"] == {"Ref": "ScheduleState"}
    body = schedule["Target"]["Input"]["Fn::Sub"].replace("${ScheduleStartDate}", "2026-12-09")
    assert json.loads(body) == {"start_date": "2026-12-09", "end_date": "today", "publish": True}
    assert schedule["Target"]["Arn"] == {"Ref": "Workflow"}
    statements = resources["SchedulerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    assert statements == [{"Effect": "Allow", "Action": ["states:StartExecution"], "Resource": [{"Ref": "Workflow"}]}]
    assert template["Parameters"]["ScheduleState"]["AllowedValues"] == ["ENABLED", "DISABLED"]


def test_today_token_resolves_in_kst_and_keeps_31_day_limit():
    from datetime import datetime, timezone
    # 2026-12-10 23:30 KST == 14:30 UTC
    now = datetime(2026, 12, 10, 14, 30, tzinfo=timezone.utc)
    assert cloud.resolve_request({"start_date": "2026-12-09", "end_date": "today", "publish": True}, now) == \
        {"start_date": "2026-12-09", "end_date": "2026-12-10", "publish": True}
    # 15:30 UTC is already 2026-12-11 in KST
    later = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
    assert cloud.resolve_request({"start_date": "2026-12-09", "end_date": "today"}, later)["end_date"] == "2026-12-11"
    # Long-running schedule keeps the most recent 31 days instead of failing.
    far = datetime(2027, 2, 1, 3, 0, tzinfo=timezone.utc)
    resolved = cloud.resolve_request({"start_date": "2026-12-09", "end_date": "today"}, far)
    assert resolved == {"start_date": "2027-01-02", "end_date": "2027-02-01"}
    # Explicit manual dates are never changed.
    manual = {"start_date": "2026-12-09", "end_date": "2026-12-10"}
    assert cloud.resolve_request(manual, far) == manual


def test_forms_error_message_is_kept_but_other_errors_are_hidden(monkeypatch):
    from analytics.customer.forms_io import FormsError
    monkeypatch.setattr(cloud, "prepare", Mock(side_effect=FormsError("survey schema changed; review question mapping before aggregation")))
    with pytest.raises(RuntimeError, match="survey schema changed"):
        cloud.handler({"action": "prepare", "request": {}}, None)
    monkeypatch.setattr(cloud, "prepare", Mock(side_effect=ValueError("secret provider body")))
    with pytest.raises(RuntimeError) as err:
        cloud.handler({"action": "prepare", "request": {}}, None)
    assert "secret provider body" not in str(err.value)
