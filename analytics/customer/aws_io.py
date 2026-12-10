"""AWS read-only connection diagnostics and explicitly invoked report publishing."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re

import boto3
from botocore.config import Config

from .validation import ContractError, validate_report

BUCKET = "depengs-gamepulse-analysis-021151941081"
BUCKET_OWNER = "021151941081"
CUSTOMER_ACCOUNT = "137604529564"


def aws_session(profile: str | None = None, region: str = "ap-northeast-2"):
    return boto3.Session(profile_name=profile, region_name=region)


def check_aws_connections(session, *, workgroup="ggd-readonly") -> dict:
    """No PutObject, IAM changes or Athena query execution. Listing != write permission."""
    config = Config(connect_timeout=5, read_timeout=8, retries={"max_attempts": 0})
    checks = {}
    operations = {
        "identity": lambda: session.client("sts", config=config).get_caller_identity(),
        "customer_prefix": lambda: session.client("s3", config=config).list_objects_v2(
            Bucket=BUCKET, ExpectedBucketOwner=BUCKET_OWNER, Prefix="customer/", MaxKeys=1),
        "athena_workgroup": lambda: session.client("athena", config=config).get_work_group(WorkGroup=workgroup),
        "events_view": lambda: session.client("glue", config=config).get_table(
            DatabaseName="game_analytics", Name="events_live"),
    }
    for name, operation in operations.items():
        try:
            response = operation()
            check = {"status": "ok"}
            if name == "identity":
                check["account"] = response["Account"]
                check["expected_account"] = response["Account"] == CUSTOMER_ACCOUNT
            elif name == "customer_prefix":
                check["key_count"] = response["KeyCount"]
                check["write_permission"] = "not_verified"
            elif name == "athena_workgroup":
                check["name"] = response["WorkGroup"]["Name"]
                check["state"] = response["WorkGroup"]["State"]
            elif name == "events_view":
                check["table_type"] = response["Table"]["TableType"]
            checks[name] = check
        except Exception as exc:
            # Credentials and potentially sensitive response bodies are never printed.
            checks[name] = {
                "status": "error", "error_type": type(exc).__name__,
                "error_code": getattr(exc, "response", {}).get("Error", {}).get("Code"),
            }
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "checks": checks}


def publish_report(report: dict, s3, *, prefix="") -> dict:
    """Write history first; only a successful report may replace latest.

    Mock routing is derived from demo, never from caller-supplied object paths.
    Caller owns authorization and job concurrency. No ACLs or IAM mutation.
    """
    validate_report(report)
    run_id = report.get("run_id")
    if not run_id:
        raise ContractError("run_id required for history publication")
    if prefix and not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", prefix):
        raise ContractError("invalid shared prefix")
    root = f"{prefix}/" if prefix else ""
    root += "demo/customer" if report["demo"] else "customer"
    date = datetime.fromisoformat(report["generated_at"].replace("Z", "+00:00")).astimezone(timezone.utc).date().isoformat()
    history = f"{root}/history/{date}/{run_id}.json"
    latest = f"{root}/latest.json"
    body = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    common = {"Bucket": BUCKET, "ExpectedBucketOwner": BUCKET_OWNER,
              "Body": body, "ContentType": "application/json; charset=utf-8"}
    # Existing run history cannot be silently overwritten by accidental re-execution.
    s3.put_object(Key=history, IfNoneMatch="*", **common)
    keys = [history]
    if report["status"] == "success":
        s3.put_object(Key=latest, **common)
        keys.append(latest)
    return {"bucket": BUCKET, "keys": keys, "demo": report["demo"]}
