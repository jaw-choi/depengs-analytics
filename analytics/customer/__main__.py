"""Customer tools: local validation/conversion and explicit AWS operations."""
import argparse
import json
import os
from pathlib import Path
import tempfile

from botocore.exceptions import BotoCoreError, ClientError
from google.auth.exceptions import GoogleAuthError
from requests.exceptions import RequestException

from .converter import convert_detail
from .validation import ContractError, validate_report


def main():
    parser = argparse.ArgumentParser(description="Customer contract tools; network actions require check/publish commands")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("validate")
    check.add_argument("input", type=Path)
    convert = commands.add_parser("convert")
    convert.add_argument("input", type=Path, help="envelope containing detail, data_sources, summary and status")
    convert.add_argument("--mode", choices=("mock", "production"), required=True)
    convert.add_argument("--output", type=Path, required=True)
    diagnose = commands.add_parser("check-aws", help="read-only AWS connection checks")
    diagnose.add_argument("--profile")
    diagnose.add_argument("--workgroup", default="ggd-readonly")
    publish = commands.add_parser("publish", help="explicit S3 upload after validation")
    publish.add_argument("input", type=Path)
    publish.add_argument("--profile")
    publish.add_argument("--prefix", default="")
    forms = commands.add_parser("check-forms", help="read-only form schema and response count check")
    forms.add_argument("--form-id", required=True)
    forms.add_argument("--credentials", type=Path)
    commands.add_parser("login-google", help="enter desktop client credentials locally and sign in")
    start = commands.add_parser("start-analysis", help="start the deployed AWS Customer workflow")
    start.add_argument("--start-date", required=True)
    start.add_argument("--end-date", required=True)
    start.add_argument("--publish", action="store_true", help="deliver validated results to shared S3")
    status = commands.add_parser("get-analysis", help="get AWS execution status and validated report")
    status.add_argument("--execution-arn", required=True)
    survey = commands.add_parser("collect-survey", help="collect, normalize and aggregate survey responses locally")
    survey.add_argument("--snapshot", type=Path, help="optional offline snapshot; omit for live Forms API")
    survey.add_argument("--mode", choices=("production", "mock"), required=True)
    survey.add_argument("--mapping", type=Path)
    survey.add_argument("--credentials", type=Path)
    survey.add_argument("--exclude-response-id", action="append", default=[])
    survey.add_argument("--output-root", type=Path, default=Path("analytics/customer/output/survey"))
    args = parser.parse_args()
    try:
        if args.command == "start-analysis":
            from .cloud_client import start_analysis
            print(json.dumps(start_analysis(args.start_date, args.end_date, publish=args.publish), indent=2))
            return
        if args.command == "get-analysis":
            from .cloud_client import get_analysis
            print(json.dumps(get_analysis(args.execution_arn), ensure_ascii=False, indent=2))
            return
        if args.command == "collect-survey":
            from .forms_io import FormsCollector, authorized_transport
            from .survey import DEFAULT_MAP, load_mapping, make_survey_report
            mapping = load_mapping(args.mapping or DEFAULT_MAP)
            if args.snapshot:
                snapshot = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
            else:
                if args.mode != "production":
                    raise ContractError("live Forms collection requires --mode production")
                snapshot = FormsCollector(authorized_transport(args.credentials), mapping["form_id"]).snapshot()
            normalized, aggregate, report = make_survey_report(
                snapshot, mapping, demo=args.mode == "mock", excluded_response_ids=args.exclude_response_id)
            folder = args.output_root / report["run_id"]
            folder.mkdir(parents=True, exist_ok=False)
            for name, value in (("snapshot.json", snapshot), ("normalized.json", normalized),
                                ("aggregates.json", aggregate), ("customer_insight.survey.json", report)):
                body = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
                (folder / name).write_text(body, encoding="utf-8")
            # Written last: consumers must only use runs with a complete manifest.
            (folder / "manifest.json").write_text(json.dumps({"status": "complete", "report_status": report["status"],
                "run_id": report["run_id"], "demo": report["demo"], "response_count": normalized["responses_included"],
                "mapping_version": mapping["mapping_version"]}, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "complete", "report_status": report["status"],
                              "response_count": normalized["responses_included"], "output": str(folder.resolve())}, indent=2))
            return
        if args.command == "login-google":
            from .google_login import login
            token_path = login()
            print(f"Google read token saved locally: {token_path}")
            print("check-forms will discover this token automatically; no environment variable is needed.")
            return
        if args.command == "check-forms":
            from .forms_io import FormsCollector, authorized_transport
            snapshot = FormsCollector(authorized_transport(args.credentials), args.form_id).snapshot()
            print(json.dumps({"status": "ok", "form_id": snapshot["form_id"],
                              "response_count": snapshot["response_count"],
                              "collected_at": snapshot["collected_at"]}, indent=2))
            return
        if args.command == "check-aws":
            from .aws_io import aws_session, check_aws_connections
            result = check_aws_connections(aws_session(args.profile), workgroup=args.workgroup)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if any(c["status"] != "ok" or c.get("expected_account") is False for c in result["checks"].values()):
                parser.exit(1)
            return
        document = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if args.command == "publish":
            from .aws_io import aws_session, publish_report
            validate_report(document)
            result = publish_report(document, aws_session(args.profile).client("s3"), prefix=args.prefix)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command == "validate":
            validate_report(document)
            print(f"VALID: {args.input}")
            return
        result = convert_detail(document["detail"], data_sources=document["data_sources"],
                                summary=document["summary"], status=document["status"],
                                demo=args.mode == "mock")
        body = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent,
                                             suffix=".tmp", delete=False) as handle:
                temp_path = Path(handle.name)
                handle.write(body)
            os.replace(temp_path, args.output)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        print(f"VALID {result['status']} demo={result['demo']}: {args.output}")
    except (BotoCoreError, ClientError, GoogleAuthError, RequestException) as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        parser.exit(1, f"ERROR: {type(exc).__name__} {code}; check credentials and service permissions\n")
    except (KeyboardInterrupt, EOFError):
        parser.exit(1, "Google login cancelled; no new token saved.\n")
    except (ContractError, ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f"ERROR: {exc}\n")


if __name__ == "__main__":
    main()
