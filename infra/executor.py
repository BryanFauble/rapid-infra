"""
The executors (docs/how-it-works/index.md) and what they share.

    rapid-intake state machine, started with {taskId, taskRunId, tokenRef, traceparent}, never a
    token: Prepare → ResolveStorage → SyncFiles (Distributed Map) → Finalize, which completes the
    run in Synapse

An executor's functions read only its own runs' secrets ({prefix}/run/<executorId>/*, the run's
tokenRef), through the token key.
"""

import json
from pathlib import Path

import pulumi
import pulumi_aws as aws

from functions import (
    ROOT,
    Context,
    assume_role_policy,
    bundle,
    function,
    policy_document,
)

SRC = ROOT / "src"
LAMBDA_ERRORS = [
    "Lambda.ClientExecutionTimeoutException",
    "Lambda.ServiceException",
    "Lambda.AWSLambdaException",
    "Lambda.SdkClientException",
]
LAMBDA_RETRY = {
    "ErrorEquals": LAMBDA_ERRORS,
    "IntervalSeconds": 2,
    "MaxAttempts": 6,
    "BackoffRate": 2,
}
TASK_RETRY = {
    "ErrorEquals": ["States.TaskFailed"],
    "IntervalSeconds": 5,
    "MaxAttempts": 3,
    "BackoffRate": 2,
}
# A Sync batch that Lambda throttles waits for a slot: concurrent runs share Sync's reserved
# concurrency, so a busy fleet queues a run's batches rather than failing them
THROTTLE_RETRY = {
    "ErrorEquals": ["Lambda.TooManyRequestsException"],
    "IntervalSeconds": 10,
    "MaxAttempts": 20,
    "BackoffRate": 1.5,
    "MaxDelaySeconds": 120,
}
# The executors, by their state machine's kind
EXECUTOR_IDS = {"intake": "rapid-intake"}


def _files(directory: str, *extra: Path) -> list[Path]:
    folder = SRC / directory
    return [
        *sorted(folder.glob("*.py")),
        *sorted(folder.glob("*.json")),
        SRC / "task_run.py",
        SRC / "telemetry.py",
        *extra,
    ]


class Executors:
    def __init__(
        self,
        ctx: Context,
        *,
        sync: dict,
        synapse: dict,
        projects: dict,
        provider_buckets: dict,
        results_bucket: aws.s3.Bucket,
        rddc_files: Path,
    ):
        p, region, account = ctx.prefix, ctx.region, ctx.account
        self.secret_prefix = f"{p}/run"
        run_secrets = f"arn:aws:secretsmanager:{region}:{account}:secret:{self.secret_prefix}"
        results_arn = results_bucket.arn
        runs = results_arn.apply(lambda a: f"{a}/runs/*")
        locks = results_arn.apply(lambda a: f"{a}/locks/*")

        # -------------------
        # The key of every run's token secret, rotated yearly
        # -------------------
        self.token_key = aws.kms.Key(
            "token-key",
            description=f"{p}: the run token secrets ({self.secret_prefix}/*)",
            enable_key_rotation=True,
            deletion_window_in_days=30,
            tags=ctx.tags,
        )
        aws.kms.Alias("token-key-alias", name=f"alias/{p}-tokens", target_key_id=self.token_key.id)
        via_secrets = {"StringEquals": {"kms:ViaService": f"secretsmanager.{region}.amazonaws.com"}}

        def read_token(executor_id: str) -> list:
            # The run secrets of one executor ("*": of any)
            return [
                {
                    "Effect": "Allow",
                    "Action": "secretsmanager:GetSecretValue",
                    "Resource": f"{run_secrets}/{executor_id}/*",
                },
                {
                    "Effect": "Allow",
                    "Action": "kms:Decrypt",
                    "Resource": self.token_key.arn,
                    "Condition": via_secrets,
                },
            ]

        read_intake_token = read_token(EXECUTOR_IDS["intake"])

        # -------------------
        # Bundles
        # -------------------
        prepare_code = bundle(
            "prepare",
            SRC / "lambda_prepare/requirements.txt",
            _files("lambda_prepare", *sorted(rddc_files.iterdir())),
        )
        sync_code = bundle("sync", SRC / "lambda_sync/requirements.txt", _files("lambda_sync"))
        results_env = {"RESULTS_BUCKET": results_bucket.bucket}
        synapse_env = {
            "PYTHONWARNINGS": "default::DeprecationWarning",
            "SYNAPSE_ENDPOINT": synapse["endpoint"],
        }
        provider_arns = [f"arn:aws:s3:::{name}" for name in provider_buckets]
        intake_name = f"{p}-intake"
        sm_arn = f"arn:aws:states:{region}:{account}:stateMachine:"
        exec_arn = f"arn:aws:states:{region}:{account}:execution:"

        # -------------------
        # Intake functions: Prepare, ResolveStorage, Sync and Finalize; none reads an S3 object
        # -------------------
        self.prepare = function(
            ctx,
            "prepare",
            handler="prepare.handler",
            code=prepare_code,
            stage="prepare",
            timeout=900,
            memory=sync["prepare_memory_mb"],
            environment={**results_env, **synapse_env},
            statements=[
                *read_intake_token,
                # To list the batch folder's latest versions: no s3:GetObject on any provider
                # bucket. The sidecar is read through Synapse
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:ListBucketVersions"],
                    "Resource": provider_arns,
                },
                # The batch locks' conditional writes: If-Match needs s3:GetObject as well as
                # s3:PutObject
                {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject", "s3:PutObject"],
                    "Resource": locks,
                },
                {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": results_arn},
                {"Effect": "Allow", "Action": "s3:PutObject", "Resource": runs},
                {
                    "Effect": "Allow",
                    "Action": "states:DescribeExecution",
                    "Resource": f"{exec_arn}{intake_name}:*",
                },
            ],
        )
        self.resolve = function(
            ctx,
            "resolve-storage",
            handler="sync.resolve_storage",
            code=sync_code,
            stage="resolve-storage",
            timeout=120,
            memory=512,
            environment=synapse_env,
            statements=read_intake_token,
        )
        self.sync = function(
            ctx,
            "sync",
            handler="sync.handler",
            code=sync_code,
            stage="sync",
            timeout=900,
            memory=sync["sync_memory_mb"],
            # Every run's Map shares these: runs at once do not add up past max_concurrency
            reserved=sync["max_concurrency"],
            environment=synapse_env,
            statements=read_intake_token,
        )
        self.finalize = function(
            ctx,
            "finalize",
            handler="finalize.handler",
            code=sync_code,
            stage="finalize",
            timeout=900,
            memory=sync["finalize_memory_mb"],
            environment={
                **synapse_env,
                **results_env,
                "METRICS_NAMESPACE": f"{p}/Intake",
                "ENVIRONMENT": ctx.environment,
                "SYNAPSE_WEB_URL": synapse["web_url"],
            },
            statements=[
                *read_intake_token,
                {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject", "s3:DeleteObject"],
                    "Resource": locks,
                },
                {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": runs},
                {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": results_arn},
            ],
        )

        # -------------------
        # State machines
        # -------------------
        intake_projects = {
            bucket: {k: v[k] for k in ("contributorId", "notify", "dataManagerId")}
            for bucket, v in projects.items()
        }
        sm_logs = {
            intake_name: aws.cloudwatch.LogGroup(
                f"{intake_name}-logs",
                name=f"/aws/vendedlogs/states/{intake_name}",
                retention_in_days=365,
                tags=ctx.tags,
            )
        }
        sm_role = aws.iam.Role(
            "states-role",
            name=f"{p}-states",
            assume_role_policy=assume_role_policy("states.amazonaws.com"),
            tags=ctx.tags,
        )
        lambdas = [
            self.prepare,
            self.resolve,
            self.sync,
            self.finalize,
        ]
        states_policy = aws.iam.RolePolicy(
            "states-policy",
            role=sm_role.id,
            policy=policy_document(
                [
                    {
                        "Effect": "Allow",
                        "Action": "lambda:InvokeFunction",
                        "Resource": [
                            x for fn in lambdas for x in (fn.arn, fn.arn.apply(lambda a: f"{a}:*"))
                        ],
                    },
                    # The Distributed Map's child executions
                    {
                        "Effect": "Allow",
                        "Action": "states:StartExecution",
                        "Resource": f"{sm_arn}{intake_name}",
                    },
                    {
                        "Effect": "Allow",
                        "Action": ["states:DescribeExecution", "states:StopExecution"],
                        "Resource": [f"{exec_arn}{intake_name}:*", f"{exec_arn}{intake_name}/*"],
                    },
                    # ItemReader (items.json) and ResultWriter (runs/<runId>/map/)
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObject",
                            "s3:PutObject",
                            "s3:ListMultipartUploadParts",
                            "s3:AbortMultipartUpload",
                        ],
                        "Resource": runs,
                    },
                    {
                        "Effect": "Allow",
                        "Action": [
                            "logs:CreateLogDelivery",
                            "logs:GetLogDelivery",
                            "logs:UpdateLogDelivery",
                            "logs:DeleteLogDelivery",
                            "logs:ListLogDeliveries",
                            "logs:PutResourcePolicy",
                            "logs:DescribeResourcePolicies",
                            "logs:DescribeLogGroups",
                        ],
                        "Resource": "*",
                    },
                ]
            ),
        )

        def logging(group):
            # Every event, for the dashboard's stage timings; never a state's input or output
            return {
                "level": "ALL",
                "include_execution_data": False,
                "log_destination": group.arn.apply(lambda a: f"{a}:*"),
            }

        self.intake = aws.sfn.StateMachine(
            "intake",
            name=intake_name,
            role_arn=sm_role.arn,
            type="STANDARD",
            definition=pulumi.Output.all(
                prepare=self.prepare.arn,
                resolve=self.resolve.arn,
                sync=self.sync.arn,
                finalize=self.finalize.arn,
                bucket=results_bucket.bucket,
            ).apply(lambda a: json.dumps(intake_definition(a, sync, intake_projects))),
            # Every event, for the dashboard's stage timings; never a state's input or output
            logging_configuration=logging(sm_logs[intake_name]),
            tags=ctx.tags,
            # Step Functions checks the role may deliver logs when it creates the machine
            opts=pulumi.ResourceOptions(depends_on=[states_policy]),
        )
        self.state_machines = {"intake": self.intake}
        self.state_machine_logs = sm_logs


def _task(resource: str, **extra) -> dict:
    return {"Type": "Task", "Resource": resource, **extra}


def _run_payload(projects: dict) -> dict:
    # What config gives each bucket's runs goes in the definition, not in Lambda environment
    # variables (4 KB in all); the task comes from Synapse, and only the invocation from the input
    return {
        "invocation.$": "$",
        "runId.$": "$$.Execution.Name",
        "executionArn.$": "$$.Execution.Id",
        "startTime.$": "$$.Execution.StartTime",
        "projects": projects,
    }


def intake_definition(arns: dict, sync: dict, projects: dict) -> dict:
    """
    The rapid-intake state machine's definition. arns: the prepare, resolve, sync and finalize
    functions' ARNs, and bucket, the results bucket's name. projects: by bucket, the
    contributorId, notify and dataManagerId of its runs.
    """
    batch_input = {
        k + ".$": v
        for k, v in {
            "runId": "$.runId",
            "bucket": "$.bucket",
            "prefix": "$.prefix",
            "batchId": "$.batchId",
            "dataFolderId": "$.storage.dataFolderId",
            "dataStorageLocationId": "$.storage.dataStorageLocationId",
            "tokenRef": "$.tokenRef",
            "activityId": "$.storage.activityId",
            "sourceId": "$.sourceId",
            "contributorId": "$.contributorId",
            "sidecarId": "$.sidecarId",
            "sidecarVersion": "$.sidecarVersion",
            "submittedBy": "$.submitter.submittedBy",
            "annotationKeys": "$.annotationKeys",
            "traceparent": "$.traceparent",
        }.items()
    }
    caught = [{"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "Finalize"}]
    bucket = arns["bucket"]
    return {
        "Comment": "rapid-intake: one Upload Task run",
        "StartAt": "Prepare",
        "TimeoutSeconds": sync["run_timeout_hours"] * 3600,
        "States": {
            "Prepare": _task(
                arns["prepare"],
                Parameters=_run_payload(projects),
                Retry=[LAMBDA_RETRY],
                Next="CheckBusy",
            ),
            "CheckBusy": {
                "Type": "Choice",
                "Default": "ResolveStorage",
                "Choices": [{"Variable": "$.busy", "BooleanEquals": True, "Next": "BatchBusy"}],
            },
            "BatchBusy": {"Type": "Succeed"},
            "ResolveStorage": _task(
                arns["resolve"],
                ResultPath="$.storage.activityId",
                Next="CheckRejected",
                Catch=caught,
                Retry=[LAMBDA_RETRY, TASK_RETRY],
            ),
            "CheckRejected": {
                "Type": "Choice",
                "Default": "SyncFiles",
                "Choices": [{"Variable": "$.rejected", "BooleanEquals": True, "Next": "Finalize"}],
            },
            "SyncFiles": {
                "Type": "Map",
                "ResultPath": "$.results",
                "Next": "Finalize",
                "Catch": caught,
                "MaxConcurrency": sync["max_concurrency"],
                "ToleratedFailurePercentage": sync["tolerated_failure_percentage"],
                "ItemReader": {
                    "Resource": "arn:aws:states:::s3:getObject",
                    "ReaderConfig": {"InputType": "JSON"},
                    "Parameters": {"Bucket": bucket, "Key.$": "$.itemsKey"},
                },
                # Step Functions splits a batch whose items would pass the Map's 256 KiB input to
                # one invocation
                "ItemBatcher": {
                    "MaxItemsPerBatch": sync["files_per_batch"],
                    "MaxInputBytesPerBatch": 200_000,
                    "BatchInput": batch_input,
                },
                "ResultWriter": {
                    "Resource": "arn:aws:states:::s3:putObject",
                    "Parameters": {"Bucket": bucket, "Prefix.$": "$.mapResultsPrefix"},
                },
                "ItemProcessor": {
                    "ProcessorConfig": {"Mode": "DISTRIBUTED", "ExecutionType": "STANDARD"},
                    "StartAt": "SyncFile",
                    "States": {
                        "SyncFile": _task(
                            arns["sync"], End=True, Retry=[THROTTLE_RETRY, LAMBDA_RETRY, TASK_RETRY]
                        )
                    },
                },
            },
            "Finalize": _task(
                arns["finalize"], ResultPath="$.finalize", Retry=[LAMBDA_RETRY], Next="CheckOutcome"
            ),
            "CheckOutcome": {
                "Type": "Choice",
                "Default": "Synced",
                "Choices": [
                    {"Variable": "$.finalize.outcome", "StringEquals": "FAILED", "Next": "Failed"}
                ],
            },
            "Synced": {"Type": "Succeed"},
            "Failed": {"Type": "Fail", "Error": "SyncFailed", "CausePath": "$.finalize.cause"},
        },
    }
