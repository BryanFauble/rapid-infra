"""
The executors (docs/how-it-works/index.md) and what they share.

    rapid-intake state machine, started with {taskId, taskRunId, tokenRef, traceparent}, never a
    token: Prepare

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
        results_env = {"RESULTS_BUCKET": results_bucket.bucket}
        synapse_env = {
            "PYTHONWARNINGS": "default::DeprecationWarning",
            "SYNAPSE_ENDPOINT": synapse["endpoint"],
        }
        provider_arns = [f"arn:aws:s3:::{name}" for name in provider_buckets]
        intake_name = f"{p}-intake"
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
        states_policy = aws.iam.RolePolicy(
            "states-policy",
            role=sm_role.id,
            policy=policy_document(
                [
                    {
                        "Effect": "Allow",
                        "Action": "lambda:InvokeFunction",
                        "Resource": [
                            self.prepare.arn,
                            self.prepare.arn.apply(lambda a: f"{a}:*"),
                        ],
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
            definition=pulumi.Output.all(prepare=self.prepare.arn).apply(
                lambda a: json.dumps(intake_definition(a, sync, intake_projects))
            ),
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
    The rapid-intake state machine's definition. arns: the prepare function's ARN. projects: by
    bucket, the contributorId, notify and dataManagerId of its runs.
    """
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
                "Default": "Prepared",
                "Choices": [{"Variable": "$.busy", "BooleanEquals": True, "Next": "BatchBusy"}],
            },
            "BatchBusy": {"Type": "Succeed"},
            "Prepared": {"Type": "Succeed"},
        },
    }
