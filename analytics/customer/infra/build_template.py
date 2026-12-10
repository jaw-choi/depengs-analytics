"""Generate a CloudFormation template; no AWS mutations occur here."""
import json
from pathlib import Path


def ref(name):
    return {"Ref": name}


def arn(name):
    return {"Fn::GetAtt": [name, "Arn"]}


def sub(value):
    return {"Fn::Sub": value}


def statement(actions, resources):
    return {"Effect": "Allow", "Action": actions, "Resource": resources}


def policy(statements):
    return {"Version": "2012-10-17", "Statement": statements}


def role(service, statements):
    return {"Type": "AWS::IAM::Role", "Properties": {
        "AssumeRolePolicyDocument": policy([{"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}]),
        "Policies": [{"PolicyName": "customer-scoped", "PolicyDocument": policy(statements)}]}}


def lambda_task(payload, result_path, next_state):
    return {"Type": "Task", "Resource": "arn:aws:states:::lambda:invoke",
            "Parameters": {"FunctionName": arn("Worker"), "Payload": payload},
            "ResultSelector": {"value.$": "$.Payload"}, "ResultPath": result_path, "Next": next_state,
            "Catch": [{"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "RecordFailure"}]}


def build_template():
    resources = {
        "Repository": {"Type": "AWS::ECR::Repository", "Properties": {
            "RepositoryName": "depengs-customer-worker", "ImageTagMutability": "IMMUTABLE",
            "ImageScanningConfiguration": {"ScanOnPush": True}}},
        "Workspace": {"Type": "AWS::S3::Bucket", "DeletionPolicy": "Retain", "UpdateReplacePolicy": "Retain", "Properties": {
            "BucketName": sub("${AWS::AccountId}-${AWS::Region}-depengs-customer-workspace"),
            "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "BlockPublicPolicy": True, "IgnorePublicAcls": True, "RestrictPublicBuckets": True},
            "BucketEncryption": {"ServerSideEncryptionConfiguration": [{"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
            "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
            "LifecycleConfiguration": {"Rules": [{"Id": "expire-run-inputs", "Prefix": "runs/", "Status": "Enabled", "ExpirationInDays": 90},
                                                       {"Id": "expire-query-results", "Prefix": "athena-results/", "Status": "Enabled", "ExpirationInDays": 14}]}}},
        "GoogleSecret": {"Type": "AWS::SecretsManager::Secret", "DeletionPolicy": "Retain", "Properties": {
            "Name": "depengs/customer/google-forms-read-token", "Description": "Forms read-only refresh credentials; seeded separately, never in template or image"}},
        "DiscordSecret": {"Type": "AWS::SecretsManager::Secret", "DeletionPolicy": "Retain", "Properties": {
            "Name": "depengs/dev/discord-webhook",
            "Description": "Dev agent Discord webhook URL; put the real value with put-secret-value, never in template or Git"}},
        "LockTable": {"Type": "AWS::DynamoDB::Table", "Properties": {
            "BillingMode": "PAY_PER_REQUEST", "AttributeDefinitions": [{"AttributeName": "lock_id", "AttributeType": "S"}],
            "KeySchema": [{"AttributeName": "lock_id", "KeyType": "HASH"}],
            "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True}}},
        "Workgroup": {"Type": "AWS::Athena::WorkGroup", "Properties": {
            "Name": "depengs-customer-readonly", "State": "ENABLED",
            "WorkGroupConfiguration": {"EnforceWorkGroupConfiguration": True, "BytesScannedCutoffPerQuery": 1073741824,
                "PublishCloudWatchMetricsEnabled": True, "ResultConfiguration": {
                    "OutputLocation": sub("s3://${Workspace}/athena-results/"), "EncryptionConfiguration": {"EncryptionOption": "SSE_S3"}}}}},
        "WorkerLog": {"Type": "AWS::Logs::LogGroup", "Properties": {"LogGroupName": "/aws/lambda/depengs-customer-worker", "RetentionInDays": 7}},
    }
    workspace_objects = sub("${Workspace.Arn}/*")
    source_read = [
        statement(["s3:GetBucketLocation"], ["arn:aws:s3:::game-analytics-export-137604529564"]),
        statement(["s3:GetObject"], ["arn:aws:s3:::game-analytics-export-137604529564/events/*"]),
        {**statement(["s3:ListBucket"], ["arn:aws:s3:::game-analytics-export-137604529564"]),
         "Condition": {"StringLike": {"s3:prefix": ["events/", "events/*"]}}},
        statement(["glue:GetDatabase", "glue:GetTable", "glue:GetPartitions"], [
            sub("arn:aws:glue:${AWS::Region}:${AWS::AccountId}:catalog"),
            sub("arn:aws:glue:${AWS::Region}:${AWS::AccountId}:database/game_analytics"),
            sub("arn:aws:glue:${AWS::Region}:${AWS::AccountId}:table/game_analytics/events_live"),
            sub("arn:aws:glue:${AWS::Region}:${AWS::AccountId}:table/game_analytics/events_stream")]),
    ]
    worker_statements = [
        statement(["logs:CreateLogStream", "logs:PutLogEvents"], [sub("${WorkerLog.Arn}:*")]),
        statement(["s3:GetObject", "s3:PutObject"], [workspace_objects, "arn:aws:s3:::depengs-gamepulse-analysis-021151941081/customer/*"]),
        statement(["s3:ListBucket", "s3:GetBucketLocation"], [arn("Workspace")]),
        statement(["secretsmanager:GetSecretValue"], [ref("GoogleSecret"), ref("DiscordSecret")]),
        statement(["dynamodb:PutItem", "dynamodb:DeleteItem"], [arn("LockTable")]),
        # play_digest(개발팀 하루 요약)는 Lambda가 직접 쿼리를 실행한다(같은 작업 그룹, 1GB 스캔 제한)
        statement(["athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults"], [sub("arn:aws:athena:${AWS::Region}:${AWS::AccountId}:workgroup/${Workgroup}")]),
        statement(["bedrock:InvokeModel"], [sub("arn:aws:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${ModelId}"),
                                             sub("arn:aws:bedrock:*::foundation-model/${FoundationModelId}")]),
    ] + source_read
    resources["WorkerRole"] = role("lambda.amazonaws.com", worker_statements)
    resources["Worker"] = {"Type": "AWS::Lambda::Function", "Condition": "HaveImage", "DependsOn": ["WorkerLog"], "Properties": {
        "FunctionName": "depengs-customer-worker", "PackageType": "Image", "Code": {"ImageUri": ref("ImageUri")},
        "Role": arn("WorkerRole"), "MemorySize": 1024, "Timeout": 300, "Architectures": ["x86_64"],
        "Environment": {"Variables": {"WORKSPACE_BUCKET": ref("Workspace"), "GOOGLE_SECRET_ARN": ref("GoogleSecret"),
            "LOCK_TABLE": ref("LockTable"), "ATHENA_WORKGROUP": ref("Workgroup"), "BEDROCK_MODEL_ID": ref("ModelId"),
            "DISCORD_SECRET_ARN": ref("DiscordSecret")}}}}
    resources["WorkflowRole"] = role("states.amazonaws.com", [
        statement(["lambda:InvokeFunction"], [sub("arn:aws:lambda:${AWS::Region}:${AWS::AccountId}:function:depengs-customer-worker")]),
        statement(["athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:StopQueryExecution"],
                  [sub("arn:aws:athena:${AWS::Region}:${AWS::AccountId}:workgroup/${Workgroup}")]),
        statement(["s3:GetObject", "s3:PutObject"], [sub("${Workspace.Arn}/athena-results/*")]),
        statement(["s3:ListBucket", "s3:GetBucketLocation"], [arn("Workspace")]),
    ] + source_read)
    states = {
        "Prepare": lambda_task({"action": "prepare", "request.$": "$"}, "$.prepared", "QueryMap"),
        "QueryMap": {"Type": "Map", "ItemsPath": "$.prepared.value.queries", "MaxConcurrency": 2,
            "ItemSelector": {"query.$": "$$.Map.Item.Value", "workgroup.$": "$.prepared.value.workgroup"},
            "ItemProcessor": {"ProcessorConfig": {"Mode": "INLINE"}, "StartAt": "Submit", "States": {
                "Submit": {"Type": "Task", "Resource": "arn:aws:states:::aws-sdk:athena:startQueryExecution",
                    "Parameters": {"QueryString.$": "$.query.sql", "WorkGroup.$": "$.workgroup", "QueryExecutionContext": {"Database": "game_analytics"}},
                    "ResultPath": "$.execution", "Next": "Wait"},
                "Wait": {"Type": "Wait", "Seconds": 2, "Next": "Check"},
                "Check": {"Type": "Task", "Resource": "arn:aws:states:::aws-sdk:athena:getQueryExecution",
                    "Parameters": {"QueryExecutionId.$": "$.execution.QueryExecutionId"}, "ResultPath": "$.query_status", "Next": "QueryStatus"},
                "QueryStatus": {"Type": "Choice", "Choices": [
                    {"Variable": "$.query_status.QueryExecution.Status.State", "StringEquals": "SUCCEEDED", "Next": "QueryResult"},
                    {"Variable": "$.query_status.QueryExecution.Status.State", "StringEquals": "FAILED", "Next": "QueryFailed"},
                    {"Variable": "$.query_status.QueryExecution.Status.State", "StringEquals": "CANCELLED", "Next": "QueryFailed"}], "Default": "Wait"},
                "QueryResult": {"Type": "Pass", "Parameters": {"name.$": "$.query.name", "query_id.$": "$.execution.QueryExecutionId"}, "End": True},
                "QueryFailed": {"Type": "Fail", "Error": "AthenaQueryFailed"},
            }}, "ResultPath": "$.executions", "Next": "Collect",
            "Catch": [{"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "RecordFailure"}]},
        "Collect": lambda_task({"action": "collect", "job.$": "$.prepared.value", "executions.$": "$.executions"}, "$.collected", "Analyze"),
        "Analyze": lambda_task({"action": "analyze", "job.$": "$.prepared.value", "input_ref.$": "$.collected.value"}, "$.analyzed", "Publish"),
        "Publish": lambda_task({"action": "publish", "job.$": "$.prepared.value", "report_ref.$": "$.analyzed.value"}, "$.published", "Done"),
        "Done": {"Type": "Pass", "InputPath": "$.published.value", "End": True},
        "RecordFailure": {"Type": "Task", "Resource": "arn:aws:states:::lambda:invoke",
            "Parameters": {"FunctionName": arn("Worker"), "Payload": {"action": "failure", "event.$": "$"}}, "Next": "Failed"},
        "Failed": {"Type": "Fail", "Error": "CustomerAnalysisFailed"},
    }
    # Failure handler expects the prepared job if preparation succeeded; no secrets in execution payloads.
    states["RecordFailure"]["Parameters"]["Payload"]["event.$"] = "$"
    resources["Workflow"] = {"Type": "AWS::StepFunctions::StateMachine", "Condition": "HaveImage", "Properties": {
        "StateMachineName": "depengs-customer-analysis", "StateMachineType": "STANDARD", "RoleArn": arn("WorkflowRole"),
        "Definition": {"StartAt": "Prepare", "TimeoutSeconds": 900, "States": states}}}
    # Hourly delivery: KST cumulative window from the playtest start to "today", always published on success.
    # The scheduler role can only start this one workflow; the workflow lock prevents overlapping runs.
    resources["SchedulerRole"] = {**role("scheduler.amazonaws.com", [statement(["states:StartExecution"], [ref("Workflow")])]),
                                  "Condition": "HaveImage"}
    resources["HourlySchedule"] = {"Type": "AWS::Scheduler::Schedule", "Condition": "HaveImage", "Properties": {
        "Name": "depengs-customer-hourly", "Description": "Hourly survey+telemetry analysis delivered to marketing (customer/latest.json)",
        "ScheduleExpression": "cron(5 * * * ? *)", "ScheduleExpressionTimezone": "Asia/Seoul",
        "FlexibleTimeWindow": {"Mode": "OFF"}, "State": ref("ScheduleState"),
        "Target": {"Arn": ref("Workflow"), "RoleArn": arn("SchedulerRole"),
                   "Input": sub('{"start_date": "${ScheduleStartDate}", "end_date": "today", "publish": true}'),
                   "RetryPolicy": {"MaximumRetryAttempts": 0}}}}
    # Daily dev agent: Lambda runs 5 aggregate queries, writes customer/play_digest/ (marketing_eligible=false)
    # and posts the summary to the dev Discord webhook kept only in Secrets Manager.
    # Its own role can only invoke the worker with this fixed input.
    resources["DigestSchedulerRole"] = {**role("scheduler.amazonaws.com", [statement(["lambda:InvokeFunction"], [arn("Worker")])]),
                                        "Condition": "HaveImage"}
    resources["DailyDigestSchedule"] = {"Type": "AWS::Scheduler::Schedule", "Condition": "HaveImage", "Properties": {
        "Name": "depengs-play-digest-daily", "Description": "Daily dev play digest (last 24h) to customer/play_digest/latest.json",
        "ScheduleExpression": "cron(5 9 * * ? *)", "ScheduleExpressionTimezone": "Asia/Seoul",
        "FlexibleTimeWindow": {"Mode": "OFF"}, "State": ref("ScheduleState"),
        "Target": {"Arn": arn("Worker"), "RoleArn": arn("DigestSchedulerRole"),
                   "Input": json.dumps({"action": "digest", "publish": True}),
                   "RetryPolicy": {"MaximumRetryAttempts": 1}}}}
    return {"AWSTemplateFormatVersion": "2010-09-09", "Description": "Depengs Customer Agent: serverless Athena, Forms, Bedrock and validated S3 handoff. No EKS.",
        "Parameters": {"ImageUri": {"Type": "String", "Default": ""},
                       "ModelId": {"Type": "String", "Default": "apac.amazon.nova-lite-v1:0"},
                       "FoundationModelId": {"Type": "String", "Default": "amazon.nova-lite-v1:0"},
                       "ScheduleState": {"Type": "String", "Default": "ENABLED", "AllowedValues": ["ENABLED", "DISABLED"]},
                       "ScheduleStartDate": {"Type": "String", "Default": "2026-12-09", "AllowedPattern": "^\\d{4}-\\d{2}-\\d{2}$"}},
        "Conditions": {"HaveImage": {"Fn::Not": [{"Fn::Equals": [ref("ImageUri"), ""]}]}},
        "Resources": resources,
        "Outputs": {"RepositoryUri": {"Value": {"Fn::GetAtt": ["Repository", "RepositoryUri"]}},
                    "WorkspaceBucket": {"Value": ref("Workspace")}, "GoogleSecretArn": {"Value": ref("GoogleSecret")},
                    "Workgroup": {"Value": ref("Workgroup")},
                    "WorkflowArn": {"Condition": "HaveImage", "Value": ref("Workflow")},
                    "WorkerArn": {"Condition": "HaveImage", "Value": arn("Worker")},
                    "HourlySchedule": {"Condition": "HaveImage", "Value": ref("HourlySchedule")},
                    "DailyDigestSchedule": {"Condition": "HaveImage", "Value": ref("DailyDigestSchedule")}}}


if __name__ == "__main__":
    path = Path(__file__).with_name("template.json")
    path.write_text(json.dumps(build_template(), indent=2)+"\n", encoding="utf-8")
    print(path)
