"""
The executors (docs/how-it-works/index.md) and what they share.

    Synapse → Invoke's function URL: {taskId, runId, subjectToken}
        verifies the subject token (T1), exchanges it for the run's tokens (T2, R) with the
        executor's client secret ({prefix}/executor/<executorId>), writes them to the run's own
        secret ({prefix}/run/<executorId>/<execution name>, the token key), and starts the state
        machine of the executor the run's task names with {taskId, taskRunId, tokenRef,
        traceparent}: never a token
      → rapid-infra-apply state machine: Apply (container; Pulumi + synapseformation)
      → rapid-intake state machine: Prepare → ResolveStorage → SyncFiles (Distributed Map) →
        Finalize, which completes the run in Synapse
    Execution stopped (any status) → EventBridge → Cleanup function: completes the run FAILED if
    nothing completed it, then deletes the run's secret without recovery. Failed, timed-out or
    aborted → the alarm topic, without the input
    Synapse → the cirro-qc-stub function URL, when configured: {subjectToken, input}, a QC run
        of the subject token's run, done in the invocation
    CI, after each deploy → start-apply, when rapid-infra-apply is configured, with no function
        URL: a run of each bucket's config task, started as the apply executor's client

An executor's functions read only its own runs' secrets ({prefix}/run/<executorId>/*), through
the token key, and Cleanup reads any run's; only Invoke creates them, and only Invoke and
Cleanup delete them. Only an executor's front door, and start-apply, which starts the apply
executor's runs, read its client secret.
"""

import json
from pathlib import Path

import pulumi
import pulumi_aws as aws

from functions import (
    LOG_RETENTION_DAYS,
    ROOT,
    Context,
    assume_role_policy,
    bundle,
    function,
    policy_document,
    queue_age_alarm,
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
# concurrency, so a busy fleet queues a run's batches rather than failing them. The waits add up
# to about 31 minutes, in which the run reports nothing, so the Upload Task's heartbeatSeconds
# (src/synapse_template.py's upload_task) must outlast them, or Synapse revokes a queued run's
# tokens first
THROTTLE_RETRY = {
    "ErrorEquals": ["Lambda.TooManyRequestsException"],
    "IntervalSeconds": 10,
    "MaxAttempts": 20,
    "BackoffRate": 1.5,
    "MaxDelaySeconds": 120,
}
TERMINAL = ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"]
APPLY_TIMEOUT_SECONDS = 900
# The executors Invoke fronts, by their state machine's kind
EXECUTOR_IDS = {"intake": "rapid-intake", "apply": "rapid-infra-apply"}
# Prepare's /tmp: a sidecar, up to Synapse's 1 GiB, with room to spare
PREPARE_TMP_MB = 2048
# A function URL anyone may call runs at most this many at once, so junk requests cannot take the
# account's concurrency; Synapse tries a throttled (429) invocation again later
FRONT_DOOR_CONCURRENCY = 5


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
        state_bucket: str,
        apply_image_uri: pulumi.Input[str] | None,
        rddc_files: Path,
        control_project_id: str | None = None,
    ):
        p, region, account = ctx.prefix, ctx.region, ctx.account
        # Where the functions call Synapse, when not at endpoint (a local stack's Docker network
        # address), and the iss the front doors check its run tokens for (src/lambda_invoke/)
        synapse_api = synapse.get("api_url") or synapse["endpoint"]
        issuer_env = {"SYNAPSE_ISSUER": issuer(synapse["endpoint"])}
        self.secret_prefix = f"{p}/run"
        run_secrets = f"arn:aws:secretsmanager:{region}:{account}:secret:{self.secret_prefix}"
        secrets = f"{run_secrets}/*"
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
        invoke_code = bundle(
            "invoke", SRC / "lambda_invoke/requirements.txt", _files("lambda_invoke")
        )
        prepare_code = bundle(
            "prepare",
            SRC / "lambda_prepare/requirements.txt",
            _files("lambda_prepare", *sorted(rddc_files.iterdir())),
        )
        sync_code = bundle("sync", SRC / "lambda_sync/requirements.txt", _files("lambda_sync"))
        explorer_code = bundle(
            "explorer",
            None,
            [
                *sorted((SRC / "lambda_explorer").glob("*.py")),
                ROOT / "schema/rapid-config.schema.json",
                SRC / "web",
            ],
        )
        results_env = {"RESULTS_BUCKET": results_bucket.bucket}
        synapse_env = {
            "PYTHONWARNINGS": "default::DeprecationWarning",
            "SYNAPSE_ENDPOINT": synapse_api,
        }
        provider_arns = [f"arn:aws:s3:::{name}" for name in provider_buckets]
        intake_name, apply_name = f"{p}-intake", f"{p}-apply"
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
            # The downloaded sidecar, up to 1 GiB, which the validator reads where it is
            ephemeral_storage=PREPARE_TMP_MB,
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
        # Apply function: Pulumi + synapseformation in a container, its Synapse stacks in
        # s3://<state bucket>/synapse (the AWS half's are under /aws, which it cannot write)
        # -------------------
        self.apply = None
        if apply_image_uri is not None:
            state_arn = f"arn:aws:s3:::{state_bucket}"
            self.apply = function(
                ctx,
                "apply",
                image_uri=apply_image_uri,
                architecture="x86_64",
                stage="apply",
                timeout=APPLY_TIMEOUT_SECONDS,
                memory=3008,
                environment={
                    "ENVIRONMENT": ctx.environment,
                    "SYNAPSE_ENDPOINT": synapse_api,
                    "PULUMI_BACKEND_URL": f"s3://{state_bucket}/synapse",
                    "PULUMI_SECRETS_PROVIDER": f"awskms://alias/{p}-pulumi?region={region}",
                    "SYNAPSEFORMATION_REQUIRE_TOKEN": "1",
                },
                statements=[
                    *read_token(EXECUTOR_IDS["apply"]),
                    {
                        "Effect": "Allow",
                        "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                        "Resource": f"{state_arn}/synapse/*",
                    },
                    {
                        "Effect": "Allow",
                        "Action": "s3:ListBucket",
                        "Resource": state_arn,
                        "Condition": {"StringLike": {"s3:prefix": ["synapse/*", "synapse"]}},
                    },
                    # The key of the Pulumi secrets (infra/state.yaml), by its alias
                    {
                        "Effect": "Allow",
                        "Action": ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey"],
                        "Resource": f"arn:aws:kms:{region}:{account}:key/*",
                        "Condition": {
                            "ForAnyValue:StringEquals": {"kms:ResourceAliases": f"alias/{p}-pulumi"}
                        },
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
        apply_projects = {
            bucket: {k: v[k] for k in ("dataManagerId", "template")}
            for bucket, v in projects.items()
        }
        sm_logs = {}
        for name in (intake_name, apply_name):
            sm_logs[name] = aws.cloudwatch.LogGroup(
                f"{name}-logs",
                name=f"/aws/vendedlogs/states/{name}",
                retention_in_days=LOG_RETENTION_DAYS,
                tags=ctx.tags,
            )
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
            *([self.apply] if self.apply else []),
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
            ).apply(
                lambda a: json.dumps(intake_definition(a, sync, intake_projects, ctx.localstack))
            ),
            # Every event, for the dashboard's stage timings; never a state's input or output
            logging_configuration=logging(sm_logs[intake_name]),
            tags=ctx.tags,
            # Step Functions checks the role may deliver logs when it creates the machine
            opts=pulumi.ResourceOptions(depends_on=[states_policy]),
        )
        self.state_machines = {"intake": self.intake}
        if self.apply:
            self.apply_sm = aws.sfn.StateMachine(
                "apply-sm",
                name=apply_name,
                role_arn=sm_role.arn,
                type="STANDARD",
                definition=self.apply.arn.apply(
                    lambda arn: json.dumps(apply_definition(arn, apply_projects))
                ),
                logging_configuration=logging(sm_logs[apply_name]),
                tags=ctx.tags,
                opts=pulumi.ResourceOptions(depends_on=[states_policy]),
            )
            self.state_machines["apply"] = self.apply_sm
        self.state_machine_logs = sm_logs

        # -------------------
        # Invoke: the intake and apply executors' front door, Cleanup and the cirro stub, in one
        # bundle
        # -------------------
        sm_arns = {kind: sm.arn for kind, sm in self.state_machines.items()}
        registered = synapse.get("executors") or {}

        def client(executor_id: str, **extra) -> dict:
            return {
                "clientId": registered[executor_id]["client_id"],
                "clientSecret": f"{p}/executor/{executor_id}",
                **extra,
            }

        def read_client_secret(executor_ids) -> dict:
            # Secrets Manager appends a hyphen and 6 characters to a secret's name
            return {
                "Effect": "Allow",
                "Action": "secretsmanager:GetSecretValue",
                "Resource": [
                    f"arn:aws:secretsmanager:{region}:{account}:secret:{p}/executor/{i}-??????"
                    for i in executor_ids
                ],
            }

        fronted = {
            executor_id: client(executor_id, stateMachine=sm_arns[kind])
            for kind, executor_id in EXECUTOR_IDS.items()
            if executor_id in registered and kind in sm_arns
        }
        invoke_env = {
            "SYNAPSE_ENDPOINT": synapse_api,
            **issuer_env,
            "SECRET_PREFIX": self.secret_prefix,
            "EXECUTORS": pulumi.Output.json_dumps(fronted),
        }
        self.invoke = function(
            ctx,
            "invoke",
            handler="invoke.handler",
            code=invoke_code,
            stage="invoke",
            timeout=30,
            memory=256,
            reserved=FRONT_DOOR_CONCURRENCY,
            environment={**invoke_env, "TOKEN_KEY_ARN": self.token_key.arn},
            statements=[
                *([read_client_secret(fronted)] if fronted else []),
                {
                    "Effect": "Allow",
                    "Action": [
                        "secretsmanager:CreateSecret",
                        "secretsmanager:TagResource",
                        "secretsmanager:DeleteSecret",
                    ],
                    "Resource": secrets,
                },
                # CreateSecret with a customer managed key needs Decrypt as well
                {
                    "Effect": "Allow",
                    "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
                    "Resource": self.token_key.arn,
                    "Condition": via_secrets,
                },
                {
                    "Effect": "Allow",
                    "Action": "states:StartExecution",
                    "Resource": list(sm_arns.values()),
                },
            ],
        )
        self.invoke_url = _public_url("invoke", self.invoke)
        # Where a stopped run's event goes when Cleanup cannot take it, or fails on it
        self.cleanup_dlq = aws.sqs.Queue(
            "cleanup-dlq",
            name=f"{p}-cleanup-dlq",
            message_retention_seconds=14 * 86400,
            sqs_managed_sse_enabled=True,
            tags=ctx.tags,
        )
        self.cleanup = function(
            ctx,
            "cleanup",
            handler="invoke.cleanup",
            code=invoke_code,
            stage="cleanup",
            timeout=30,
            memory=256,
            environment=invoke_env,
            statements=[
                *read_token("*"),
                {"Effect": "Allow", "Action": "secretsmanager:DeleteSecret", "Resource": secrets},
                # Its on-failure destination
                {"Effect": "Allow", "Action": "sqs:SendMessage", "Resource": self.cleanup_dlq.arn},
            ],
        )
        self.cirro_stub_url = None
        if "cirro-qc-stub" in registered:
            stub = function(
                ctx,
                "cirro-qc-stub",
                handler="cirro_stub.handler",
                code=invoke_code,
                stage="cirro-qc-stub",
                timeout=30,
                memory=256,
                reserved=FRONT_DOOR_CONCURRENCY,
                environment={
                    "SYNAPSE_ENDPOINT": synapse_api,
                    **issuer_env,
                    "EXECUTORS": json.dumps({"cirro-qc-stub": client("cirro-qc-stub")}),
                },
                statements=[read_client_secret(["cirro-qc-stub"])],
            )
            self.cirro_stub_url = _public_url("cirro-qc-stub", stub)
        # Start-apply, which CI invokes after each deploy, and Synapse never does: no function URL
        self.start_apply = None
        if EXECUTOR_IDS["apply"] in registered:
            if not control_project_id:
                raise ValueError(
                    "SYNAPSE.executors has rapid-infra-apply, but the Synapse template has no "
                    "control_project_id, the project that holds each bucket's config task"
                )
            self.start_apply = function(
                ctx,
                "start-apply",
                handler="invoke.start_apply",
                code=invoke_code,
                stage="start-apply",
                timeout=60,
                memory=256,
                environment={
                    "SYNAPSE_ENDPOINT": synapse_api,
                    "EXECUTORS": json.dumps({EXECUTOR_IDS["apply"]: client(EXECUTOR_IDS["apply"])}),
                    "BUCKETS": json.dumps(sorted(projects)),
                    "CONTROL_PROJECT_ID": control_project_id,
                },
                statements=[read_client_secret([EXECUTOR_IDS["apply"]])],
            )
        stopped = aws.cloudwatch.EventRule(
            "stopped-rule",
            name=f"{p}-run-stopped",
            description="An executor run stopped: complete it if nothing did, delete its token secret",
            event_pattern=pulumi.Output.json_dumps(
                {
                    "source": ["aws.states"],
                    "detail-type": ["Step Functions Execution Status Change"],
                    "detail": {"stateMachineArn": list(sm_arns.values()), "status": TERMINAL},
                }
            ),
            tags=ctx.tags,
        )
        aws.sqs.QueuePolicy(
            "cleanup-dlq-policy",
            queue_url=self.cleanup_dlq.url,
            policy=policy_document(
                [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "events.amazonaws.com"},
                        "Action": "sqs:SendMessage",
                        "Resource": self.cleanup_dlq.arn,
                        "Condition": {"ArnEquals": {"aws:SourceArn": stopped.arn}},
                    },
                    {
                        "Effect": "Deny",
                        "Principal": "*",
                        "Action": "sqs:*",
                        "Resource": self.cleanup_dlq.arn,
                        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                    },
                ]
            ),
        )
        queue_age_alarm(
            ctx,
            "cleanup-dlq",
            self.cleanup_dlq,
            "A stopped run whose token secret was not deleted",
        )
        aws.lambda_.Permission(
            "cleanup-from-events",
            action="lambda:InvokeFunction",
            function=self.cleanup.name,
            principal="events.amazonaws.com",
            source_arn=stopped.arn,
        )
        # EventBridge invokes Cleanup asynchronously: an event that still fails after Lambda's
        # retries goes to the queue, whose alarm then fires
        aws.lambda_.FunctionEventInvokeConfig(
            "cleanup-on-failure",
            function_name=self.cleanup.name,
            destination_config={"on_failure": {"destination": self.cleanup_dlq.arn}},
        )
        aws.cloudwatch.EventTarget(
            "stopped-target",
            rule=stopped.name,
            arn=self.cleanup.arn,
            dead_letter_config={"arn": self.cleanup_dlq.arn},
            retry_policy={"maximum_retry_attempts": 8, "maximum_event_age_in_seconds": 3600},
        )
        self.stopped_rule = stopped

        # A failed, timed-out or aborted run emails the alarm topic: its name, status, error and
        # cause, never its input
        failed = aws.cloudwatch.EventRule(
            "failed-rule",
            name=f"{p}-run-failed",
            description="Email each failed, timed-out or aborted executor run",
            event_pattern=pulumi.Output.json_dumps(
                {
                    "source": ["aws.states"],
                    "detail-type": ["Step Functions Execution Status Change"],
                    "detail": {
                        "stateMachineArn": list(sm_arns.values()),
                        "status": ["FAILED", "TIMED_OUT", "ABORTED"],
                    },
                }
            ),
            tags=ctx.tags,
        )
        aws.cloudwatch.EventTarget(
            "failed-target",
            rule=failed.name,
            arn=ctx.alarm_topic.arn,
            input_transformer={
                "input_paths": {
                    "run": "$.detail.name",
                    "time": "$.time",
                    "status": "$.detail.status",
                    "error": "$.detail.error",
                    "cause": "$.detail.cause",
                    "machine": "$.detail.stateMachineArn",
                    "arn": "$.detail.executionArn",
                },
                # A JSON object, each field a bare value: EventBridge does not escape a value it
                # puts inside a quoted string
                "input_template": (
                    '{"runId": <run>, "stateMachine": <machine>, "time": <time>, '
                    '"status": <status>, "error": <error>, "cause": <cause>, '
                    f'"console": "https://{region}.console.aws.amazon.com/states/home?region='
                    f'{region}#/v2/executions/details/<arn>"}}'
                ),
            },
        )
        self.failed_rule = failed

        # -------------------
        # The dashboard's run explorer (src/lambda_explorer/), a custom widget's function.
        # Read-only: the intake executions and their histories, runs/ in the results bucket, and
        # Logs Insights queries of the intake's own log groups
        # -------------------
        groups = ctx.functions
        run_logs = [
            groups[label][1].name for label in ("prepare", "resolve-storage", "sync", "finalize")
        ]
        spans = bool(ctx.telemetry.get("enabled"))
        queried = [*run_logs, sm_logs[intake_name].name, *(["aws/spans"] if spans else [])]
        log_arn = f"arn:aws:logs:{region}:{account}:log-group:"
        self.explorer = function(
            ctx,
            "explorer",
            name=f"customWidget-{p}-explorer",
            handler="explorer.handler",
            code=explorer_code,
            stage=None,
            timeout=60,
            memory=512,
            environment={
                "STATE_MACHINE_ARN": self.intake.arn,
                "RESULTS_BUCKET": results_bucket.bucket,
                "FINALIZE_LOG_GROUP": groups["finalize"][1].name,
                "SYNC_LOG_GROUP": groups["sync"][1].name,
                "RUN_LOG_GROUPS": pulumi.Output.all(*run_logs).apply(",".join),
                "STATE_MACHINE_LOG_GROUP": sm_logs[intake_name].name,
                "SPANS_LOG_GROUP": "aws/spans" if spans else "",
                "SYNAPSE_WEB_URL": synapse["web_url"],
            },
            statements=[
                {"Effect": "Allow", "Action": "s3:GetObject", "Resource": runs},
                {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": results_arn},
                {
                    "Effect": "Allow",
                    "Action": "states:ListExecutions",
                    "Resource": f"{sm_arn}{intake_name}",
                },
                {
                    "Effect": "Allow",
                    "Action": ["states:DescribeExecution", "states:GetExecutionHistory"],
                    "Resource": f"{exec_arn}{intake_name}:*",
                },
                {
                    "Effect": "Allow",
                    "Action": ["logs:StartQuery", "logs:GetQueryResults"],
                    "Resource": [
                        pulumi.Output.concat(log_arn, g, end) for g in queried for end in ("", ":*")
                    ],
                },
                # StopQuery has no resource type: only its query's ID, which StartQuery returned
                {"Effect": "Allow", "Action": "logs:StopQuery", "Resource": "*"},
            ],
        )


def issuer(endpoint: str) -> str:
    """The iss of every run token a Synapse stack signs: its public OAuth server's URL."""
    return f"{endpoint}/auth/v1"


def _public_url(label: str, fn: aws.lambda_.Function) -> aws.lambda_.FunctionUrl:
    """A function URL anyone may call: the subject token in each call's body authenticates it."""
    url = aws.lambda_.FunctionUrl(f"{label}-url", function_name=fn.name, authorization_type="NONE")
    aws.lambda_.Permission(
        f"{label}-url-permission",
        action="lambda:InvokeFunctionUrl",
        function=fn.name,
        principal="*",
        function_url_auth_type="NONE",
    )
    # A function URL also needs InvokeFunction, which this grants through the URL only
    aws.lambda_.Permission(
        f"{label}-url-invoke-permission",
        action="lambda:InvokeFunction",
        function=fn.name,
        principal="*",
        invoked_via_function_url=True,
    )
    return url


def _tolerated_failures(percentage: int, localstack: bool) -> dict:
    # LocalStack rejects 0, the Distributed Map's default, written out
    return {} if localstack and not percentage else {"ToleratedFailurePercentage": percentage}


def _result_writer(bucket: str, localstack: bool) -> dict:
    # LocalStack writes a ResultWriter's manifest but none of its results: there the Map's results
    # stay in the state, for Finalize
    if localstack:
        return {}
    return {
        "ResultWriter": {
            "Resource": "arn:aws:states:::s3:putObject",
            "Parameters": {"Bucket": bucket, "Prefix.$": "$.mapResultsPrefix"},
        }
    }


def _batches(files_per_batch: int, batch_input: dict) -> dict:
    """
    What each Sync invocation receives: {"BatchInput", "Items"}. One file per invocation is an
    ItemSelector, which LocalStack also runs; more are an ItemBatcher, which it does not.
    """
    if files_per_batch == 1:
        return {
            "ItemSelector": {
                "BatchInput": batch_input,
                "Items.$": "States.Array($$.Map.Item.Value)",
            }
        }
    # Step Functions splits a batch whose items would pass the Map's 256 KiB input to one
    # invocation
    return {
        "ItemBatcher": {
            "MaxItemsPerBatch": files_per_batch,
            "MaxInputBytesPerBatch": 200_000,
            "BatchInput": batch_input,
        }
    }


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


def intake_definition(arns: dict, sync: dict, projects: dict, localstack: bool = False) -> dict:
    """
    The rapid-intake state machine's definition. arns: the prepare, resolve, sync and finalize
    functions' ARNs, and bucket, the results bucket's name. projects: by bucket, the
    contributorId, notify and dataManagerId of its runs. localstack: the definition LocalStack
    4.14 runs.
    """
    batch_input = {
        k + ".$": v
        for k, v in {
            "runId": "$.runId",
            # The run in Synapse, and its size, for each batch's heartbeat
            "taskId": "$.taskId",
            "taskRunId": "$.taskRunId",
            "itemCount": "$.itemCount",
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
                **_tolerated_failures(sync["tolerated_failure_percentage"], localstack),
                "ItemReader": {
                    "Resource": "arn:aws:states:::s3:getObject",
                    "ReaderConfig": {"InputType": "JSON"},
                    "Parameters": {"Bucket": bucket, "Key.$": "$.itemsKey"},
                },
                **_batches(sync["files_per_batch"], batch_input),
                **_result_writer(bucket, localstack),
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


def apply_definition(arn: str, projects: dict) -> dict:
    """
    The rapid-infra-apply state machine's definition: one Apply state, whose failure fails the run.
    projects: by bucket, the dataManagerId and synapseformation template its runs apply.
    """
    return {
        "Comment": "rapid-infra-apply: one config task run",
        "StartAt": "Apply",
        "TimeoutSeconds": APPLY_TIMEOUT_SECONDS + 300,
        "States": {
            "Apply": _task(
                arn,
                Parameters=_run_payload(projects),
                ResultPath="$.apply",
                Retry=[LAMBDA_RETRY],
                Catch=[
                    {"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "ApplyFailed"}
                ],
                Next="Applied",
            ),
            "Applied": {"Type": "Succeed"},
            "ApplyFailed": {"Type": "Fail", "Error": "ApplyFailed", "CausePath": "$.error.Cause"},
        },
    }
