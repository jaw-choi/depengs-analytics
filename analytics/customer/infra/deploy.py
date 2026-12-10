"""Explicit CloudFormation/container deployment. Never print credential values."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time

import boto3
from botocore.exceptions import ClientError

from analytics.customer.google_login import default_token_path
from analytics.customer.infra.build_template import build_template

ROOT = Path(__file__).resolve().parents[3]
STACK = "depengs-customer-agent"


def outputs(cf):
    return {i["OutputKey"]: i["OutputValue"] for i in cf.describe_stacks(StackName=STACK)["Stacks"][0].get("Outputs", [])}


def wait_stack(cf):
    previous = None
    deadline = time.monotonic()+1200
    while time.monotonic() < deadline:
        status = cf.describe_stacks(StackName=STACK)["Stacks"][0]["StackStatus"]
        if status != previous:
            print("CloudFormation:", status, flush=True)
            previous = status
        if status in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}:
            return outputs(cf)
        if not status.endswith("IN_PROGRESS"):
            events = cf.describe_stack_events(StackName=STACK)["StackEvents"]
            failures = [{"resource": e["LogicalResourceId"], "status": e["ResourceStatus"],
                         "reason": e.get("ResourceStatusReason", "")} for e in events if e["ResourceStatus"].endswith("FAILED")]
            raise RuntimeError(json.dumps(failures[:5]) or status)
        time.sleep(5)
    raise TimeoutError("CloudFormation deployment timeout; inspect stack state before retry")


def main():
    parser = argparse.ArgumentParser(description="Deploy AWS serverless Customer Agent (creates billable AWS resources)")
    parser.add_argument("--profile", default="jae")
    parser.add_argument("--region", default="ap-northeast-2")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    template = build_template()
    path = Path(__file__).with_name("template.json")
    path.write_text(json.dumps(template, indent=2)+"\n", encoding="utf-8")
    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    identity = session.client("sts").get_caller_identity()
    if identity["Account"] != "137604529564":
        raise RuntimeError("unexpected deployment account")
    cf = session.client("cloudformation")
    cf.validate_template(TemplateBody=json.dumps(template))
    print("Template validated for account", identity["Account"], flush=True)
    if not args.apply:
        print("No changes applied. Use --apply for deployment.")
        return
    token_path = default_token_path()
    token = json.loads(token_path.read_text(encoding="utf-8"))
    if token.get("type") != "authorized_user" or not token.get("refresh_token"):
        raise RuntimeError("local Forms login required before cloud deployment")
    try:
        current = outputs(cf)
        print("Using existing bootstrap stack", flush=True)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ValidationError":
            raise
        print("Creating workspace, ECR, secret metadata, roles, workgroup and lease table", flush=True)
        cf.create_stack(StackName=STACK, TemplateBody=json.dumps(template), Capabilities=["CAPABILITY_IAM"])
        current = wait_stack(cf)
    # Refresh token is sent only to Secrets Manager; never to CloudFormation parameters/state.
    session.client("secretsmanager").put_secret_value(SecretId=current["GoogleSecretArn"],
        SecretString=json.dumps(token))
    print("Google read credentials stored in Secrets Manager", flush=True)
    digest = hashlib.sha256()
    for parent in (ROOT / "analytics/customer", ROOT / "analytics/mcp", ROOT / "analytics/marketing"):
        for source in sorted(parent.rglob("*")):
            if source.is_file() and not set(source.parts).intersection({"output", "__pycache__", ".pytest_cache"}):
                digest.update(source.relative_to(ROOT).as_posix().encode())
                digest.update(source.read_bytes())
    tag = digest.hexdigest()[:16]
    image = current["RepositoryUri"]+":"+tag
    repository = current["RepositoryUri"].split("/", 1)[1]
    ecr = session.client("ecr")
    try:
        ecr.describe_images(repositoryName=repository, imageIds=[{"imageTag": tag}])
        print("Using existing immutable image", tag, flush=True)
    except ecr.exceptions.ImageNotFoundException:
        print("Building Lambda image", tag, flush=True)
        subprocess.run(["docker", "build", "--platform", "linux/amd64", "--provenance=false",
                        "-f", "analytics/customer/cloud.Dockerfile", "-t", image, "."], cwd=ROOT, check=True)
        # Pipe the short-lived ECR password directly to Docker without shell interpolation or logs.
        import base64
        data = ecr.get_authorization_token()["authorizationData"][0]
        username, password = base64.b64decode(data["authorizationToken"]).decode().split(":", 1)
        subprocess.run(["docker", "login", "--username", username, "--password-stdin", current["RepositoryUri"].split("/")[0]],
                       input=password.encode(), check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["docker", "push", image], check=True)
    try:
        cf.update_stack(StackName=STACK, TemplateBody=json.dumps(template), Capabilities=["CAPABILITY_IAM"],
                        Parameters=[{"ParameterKey": "ImageUri", "ParameterValue": image}])
        current = wait_stack(cf)
    except ClientError as exc:
        if "No updates are to be performed" not in str(exc):
            raise
        current = outputs(cf)
    result = {"region": args.region, "profile": args.profile, "stack": STACK, **current}
    target = ROOT / "analytics/customer/output/deployment.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
