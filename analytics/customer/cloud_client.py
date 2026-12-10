"""MCP-facing start/status/report access for the deployed Step Functions workflow."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

import boto3

from .telemetry import analysis_scope
from .validation import validate_report


def settings():
    path = Path(__file__).parent / "output/deployment.json"
    deployed = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    machine = os.environ.get("GGD_CUSTOMER_STATE_MACHINE_ARN") or deployed.get("WorkflowArn")
    if not machine:
        raise ValueError("Customer AWS workflow not configured; deploy first")
    return {"machine": machine, "region": deployed.get("region", "ap-northeast-2"),
            "profile": os.environ.get("GGD_AWS_PROFILE") or deployed.get("profile")}


def clients(config):
    session = boto3.Session(profile_name=config["profile"], region_name=config["region"])
    return session.client("stepfunctions"), session.client("s3")


def start_analysis(start_date, end_date, *, publish=False):
    analysis_scope(start_date, end_date)
    if type(publish) is not bool:
        raise ValueError("publish must be a boolean")
    config = settings()
    states, _ = clients(config)
    name = datetime.now(timezone.utc).strftime("customer-%Y%m%dT%H%M%SZ-")+uuid4().hex[:8]
    result = states.start_execution(stateMachineArn=config["machine"], name=name,
        input=json.dumps({"start_date": start_date, "end_date": end_date, "publish": publish}))
    return {"execution_arn": result["executionArn"], "status": "RUNNING", "publish": publish}


def get_analysis(execution_arn, *, include_report=True):
    config = settings()
    expected = config["machine"].replace(":stateMachine:", ":execution:")+":"
    if not execution_arn.startswith(expected):
        raise ValueError("execution must belong to configured Customer workflow")
    states, s3 = clients(config)
    result = states.describe_execution(executionArn=execution_arn)
    response = {"execution_arn": execution_arn, "status": result["status"]}
    if result["status"] == "SUCCEEDED":
        output = json.loads(result["output"])
        response["result"] = output
        if include_report:
            report = json.loads(s3.get_object(Bucket=output["workspace_bucket"], Key=output["report_key"])["Body"].read())
            validate_report(report)
            response["report"] = report
    elif result["status"] in {"FAILED", "TIMED_OUT", "ABORTED"}:
        response["error"] = result.get("error", result["status"])
    return response
