"""Lambda entry point used by the serverless Customer workflow.

Secrets never enter Step Functions payloads, images, local manifests or logs.
Only S3 references and aggregate query IDs move between states.
"""
from datetime import date, datetime, timedelta, timezone
import json
import os
import time
from uuid import uuid4

import boto3
from botocore.config import Config
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

from .aws_io import BUCKET, BUCKET_OWNER, publish_report
from . import play_digest
from .forms_io import FormsCollector, FormsError, SCOPES
from .insight_ai import BedrockAnalyzer
from .pipeline import generate_report
from .survey import load_mapping
from .telemetry import KST, analysis_scope, assemble_telemetry, build_queries, read_query_result
from .validation import validate_report


def s3_client():
    return boto3.client("s3")


def write_json(key, value):
    s3_client().put_object(Bucket=os.environ["WORKSPACE_BUCKET"], Key=key,
        Body=(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode("utf-8"),
        ContentType="application/json; charset=utf-8")


def read_json(key):
    return json.loads(s3_client().get_object(Bucket=os.environ["WORKSPACE_BUCKET"], Key=key)["Body"].read())


def release(job):
    boto3.client("dynamodb").delete_item(TableName=os.environ["LOCK_TABLE"],
        Key={"lock_id": {"S": "customer-production"}},
        ConditionExpression="run_id = :r", ExpressionAttributeValues={":r": {"S": job["run_id"]}})


def resolve_request(request, now=None):
    """Hourly schedule sends end_date "today" (KST). Only for that token, a window longer than the
    31-day limit keeps the most recent 31 days instead of failing every hour."""
    request = dict(request)
    if request.get("end_date") == "today":
        today = (now or datetime.now(timezone.utc)).astimezone(KST).date()
        start = date.fromisoformat(request["start_date"])
        request["end_date"] = today.isoformat()
        request["start_date"] = max(start, today - timedelta(days=30)).isoformat()
    return request


def prepare(request):
    request = resolve_request(request)
    scope = analysis_scope(request["start_date"], request["end_date"])
    if type(request.get("publish", False)) is not bool:
        raise ValueError("publish must be a boolean")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8]
    job = {"run_id": run_id, "scope": scope, "publish": request.get("publish", False),
           "root": f"runs/{run_id}", "workgroup": os.environ["ATHENA_WORKGROUP"],
           "queries": build_queries(scope)}
    boto3.client("dynamodb").put_item(TableName=os.environ["LOCK_TABLE"],
        Item={"lock_id": {"S": "customer-production"}, "run_id": {"S": run_id},
              "expires_at": {"N": str(int(time.time())+1200)}},
        ConditionExpression="attribute_not_exists(lock_id) OR expires_at < :now",
        ExpressionAttributeValues={":now": {"N": str(int(time.time()))}})
    try:
        write_json(job["root"]+"/job.json", job)
    except Exception:
        release(job)
        raise
    return job


def collect(job, executions):
    expected = {q["name"] for q in job["queries"]}
    if {e["name"] for e in executions} != expected or len(executions) != len(expected):
        raise ValueError("query execution set mismatch")
    athena = boto3.client("athena")
    results = {e["name"]: read_query_result(athena, e["query_id"]) for e in executions}
    telemetry = assemble_telemetry(results)
    secret = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["GOOGLE_SECRET_ARN"])
    info = json.loads(secret["SecretString"])
    if info.get("type") != "authorized_user" or info.get("token_uri") != "https://oauth2.googleapis.com/token":
        raise ValueError("invalid Google read token configuration")
    credentials = Credentials.from_authorized_user_info(info, scopes=SCOPES)
    mapping = load_mapping()
    snapshot = FormsCollector(AuthorizedSession(credentials), mapping["form_id"]).snapshot()
    write_json(job["root"]+"/forms_snapshot.json", snapshot)
    write_json(job["root"]+"/telemetry.json", telemetry)
    write_json(job["root"]+"/queries.json", {q["name"]: q for q in job["queries"]})
    return {"root": job["root"]}


def analyze(job, input_ref):
    if input_ref["root"] != job["root"]:
        raise ValueError("input reference mismatch")
    runtime = boto3.client("bedrock-runtime", config=Config(read_timeout=180, retries={"max_attempts": 1}))
    report, artifacts = generate_report(read_json(job["root"]+"/forms_snapshot.json"), load_mapping(),
        read_json(job["root"]+"/telemetry.json"), job["scope"],
        BedrockAnalyzer(runtime, os.environ["BEDROCK_MODEL_ID"]), run_id=job["run_id"])
    key = job["root"]+"/customer_insight.json"
    write_json(key, report)
    write_json(job["root"]+"/artifacts.json", artifacts)
    return {"key": key, "status": report["status"], "run_id": job["run_id"]}


def publish(job, report_ref):
    if report_ref["key"] != job["root"]+"/customer_insight.json":
        raise ValueError("report reference mismatch")
    report = read_json(report_ref["key"])
    validate_report(report)
    if report.get("run_id") != job["run_id"] or report["demo"]:
        raise ValueError("cloud report identity or production mode mismatch")
    delivery = publish_report(report, s3_client()) if job["publish"] else {"published": False}
    result = {"run_id": job["run_id"], "report_status": report["status"],
              "workspace_bucket": os.environ["WORKSPACE_BUCKET"], "report_key": report_ref["key"], "delivery": delivery}
    write_json(job["root"]+"/manifest.json", {"status": "complete", **result})
    release(job)
    return result


def failure(event):
    job = event.get("job") or event.get("prepared", {}).get("value")
    if not job:
        return {"status": "failed", "stage": "prepare"}
    report = {"schema_version": "1.0", "agent_name": "customer_agent", "run_id": job["run_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(), "status": "failed", "demo": False,
        "data_sources": [], "summary": "필수 데이터 수집 또는 실행 단계가 실패하여 분석을 완료하지 못했습니다.",
        "metrics": {"analysis_context": job["scope"], "failure_stage": event.get("error", {}).get("Error", "unknown")},
        "insights": [], "limitations": ["실패 실행이며 최신 정상 보고서를 대체하지 않습니다."]}
    try:
        validate_report(report)
        write_json(job["root"]+"/failed.json", report)
        if job["publish"]:
            publish_report(report, s3_client())
    finally:
        release(job)
    return {"status": "failed", "run_id": job["run_id"]}


def digest(event):
    """개발팀 하루 요약. 판이 부족하면 올리지 않는다."""
    w = play_digest.window()
    results = play_digest.run_queries(boto3.client("athena"), os.environ["ATHENA_WORKGROUP"], play_digest.build_queries(w))
    s3 = s3_client()
    survey = play_digest.read_previous(s3, BUCKET, BUCKET_OWNER, key="customer/latest.json")
    writer = play_digest.bedrock_headline_writer(
        boto3.client("bedrock-runtime", config=Config(read_timeout=60, retries={"max_attempts": 1})),
        os.environ["BEDROCK_MODEL_ID"]) if os.environ.get("BEDROCK_MODEL_ID") else None
    report = play_digest.build_digest(results, w, previous=play_digest.read_previous(s3, BUCKET, BUCKET_OWNER),
                                      survey=survey, headline_writer=writer)
    if report is None:
        return {"status": "skipped", "reason": f"runs < {play_digest.MIN_RUNS}", "window": w}
    if not event.get("publish", True):
        return {"status": "dry_run", "digest": report}
    delivery = play_digest.publish_digest(report, s3, BUCKET, BUCKET_OWNER)
    return {"status": "published", **delivery, "discord": notify_discord(report)}


def notify_discord(report):
    """개발 에이전트 알림. 시크릿이 없거나 비어 있으면 S3만 남기고 건너뛴다."""
    secret_arn = os.environ.get("DISCORD_SECRET_ARN")
    if not secret_arn:
        return "not_configured"
    try:
        url = boto3.client("secretsmanager").get_secret_value(SecretId=secret_arn).get("SecretString", "").strip()
    except Exception as exc:
        return f"secret_unavailable:{type(exc).__name__}"
    if not url.startswith("https://"):   # 아직 웹훅을 넣지 않음(CloudFormation이 만든 임의 값)
        return "not_configured"
    play_digest.send_discord(url, report["discord"]["content"])
    return "sent"


def handler(event, context):
    try:
        action = event["action"]
        if action == "prepare":
            return prepare(event["request"])
        if action == "collect":
            return collect(event["job"], event["executions"])
        if action == "analyze":
            return analyze(event["job"], event["input_ref"])
        if action == "publish":
            return publish(event["job"], event["report_ref"])
        if action == "failure":
            return failure(event["event"])
        if action == "digest":
            return digest(event)
        raise ValueError("unknown pipeline action")
    except Exception as exc:
        # Do not leak provider response bodies, OAuth data or survey text to execution logs.
        # FormsError messages are fixed strings written in this package (no provider bodies or
        # tokens), so they are kept: e.g. "survey schema changed" tells the operator what to fix.
        if isinstance(exc, FormsError):
            raise RuntimeError(f"customer stage failed: FormsError: {exc}"[:300]) from None
        raise RuntimeError(f"customer stage failed: {type(exc).__name__}") from None
