from copy import deepcopy
import json
from pathlib import Path

import pytest

from analytics.customer.aws_io import BUCKET, BUCKET_OWNER, check_aws_connections, publish_report
from analytics.customer.validation import ContractError


@pytest.fixture
def report():
    p = Path(__file__).resolve().parents[1] / "contracts/customer_insight.example.json"
    return json.loads(p.read_text(encoding="utf-8"))


class FakeS3:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    def put_object(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == self.fail_at:
            raise RuntimeError("simulated storage failure")
        return {}


def test_mock_never_published_to_production(report):
    client = FakeS3()
    result = publish_report(report, client)
    assert result["keys"] == [
        "demo/customer/history/2026-12-09/example-customer-0001.json",
        "demo/customer/latest.json",
    ]
    for call in client.calls:
        assert call["Bucket"] == BUCKET and call["ExpectedBucketOwner"] == BUCKET_OWNER
        assert "ACL" not in call
        assert json.loads(call["Body"]) == report
    assert client.calls[0]["IfNoneMatch"] == "*"


@pytest.mark.parametrize("status", ["partial", "failed"])
def test_non_success_does_not_replace_latest(report, status):
    report["status"] = status
    client = FakeS3()
    publish_report(report, client)
    assert len(client.calls) == 1
    assert "/history/" in client.calls[0]["Key"]


def test_history_failure_never_writes_latest(report):
    client = FakeS3(fail_at=1)
    with pytest.raises(RuntimeError):
        publish_report(report, client)
    assert len(client.calls) == 1


def test_latest_failure_propagates(report):
    client = FakeS3(fail_at=2)
    with pytest.raises(RuntimeError):
        publish_report(report, client)
    assert len(client.calls) == 2


def test_invalid_report_not_uploaded(report):
    report["insights"][2]["marketing_eligible"] = True
    client = FakeS3()
    with pytest.raises(ContractError):
        publish_report(report, client)
    assert client.calls == []


def test_production_routing_and_utc_history_date(report):
    report["demo"] = False
    report["data_sources"] = [{"name": "real", "type": "athena"}]
    report["generated_at"] = "2026-12-10T01:00:00+09:00"
    client = FakeS3()
    result = publish_report(report, client, prefix="gamepulse")
    assert result["keys"][0] == "gamepulse/customer/history/2026-12-09/example-customer-0001.json"
    assert result["keys"][1] == "gamepulse/customer/latest.json"


@pytest.mark.parametrize("prefix", ["../bad", "/bad", "demo/../customer", "bad/"])
def test_invalid_prefix_rejected(report, prefix):
    client = FakeS3()
    with pytest.raises(ContractError):
        publish_report(report, client, prefix=prefix)
    assert client.calls == []


def test_missing_run_id_rejected(report):
    report.pop("run_id")
    with pytest.raises(ContractError):
        publish_report(report, FakeS3())


def test_check_only_uses_read_calls():
    class ReadClient:
        def get_caller_identity(self):
            return {"Account": "137604529564"}

        def list_objects_v2(self, **kw):
            assert kw["Prefix"] == "customer/" and kw["MaxKeys"] == 1
            return {"KeyCount": 0}

        def get_work_group(self, **kw):
            return {"WorkGroup": {"Name": kw["WorkGroup"], "State": "ENABLED"}}

        def get_table(self, **kw):
            return {"Table": {"TableType": "VIRTUAL_VIEW"}}

    class Session:
        def client(self, *args, **kwargs):
            return ReadClient()

    result = check_aws_connections(Session())
    assert all(c["status"] == "ok" for c in result["checks"].values())
    assert result["checks"]["customer_prefix"]["write_permission"] == "not_verified"
