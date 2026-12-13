"""
rapid-infra's AWS resources: one Pulumi stack per environment (the stack's name is the
environment's: config/aws/{env}.yaml and config/synapse/{env}.yaml), run with an AWS role, never
with a Synapse credential. Its state is in s3://{prefix}-pulumi-state-{account}/aws
(infra/bootstrap.sh). The Synapse half is not here.

Every bucket is hardened and replicated (storage.py), every function has its 365-day log group
and Errors alarm (functions.py), and the one queue its age alarm, as Vanta's AWS tests require.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pulumi  # noqa: E402
import pulumi_aws as aws  # noqa: E402

from src import rddc_sidecar  # noqa: E402
from src.synapse_template import compile_projects, load_template  # noqa: E402
from src.utils import load_context_config  # noqa: E402

from executor import Executors  # noqa: E402
from functions import RDDC_TARGET, Context, policy_document  # noqa: E402
from storage import Replication, provider_bucket, secure_bucket  # noqa: E402

REPLICA_REGION = "us-west-2"

env = pulumi.get_stack()
stack_config = pulumi.Config("rapid")
config = load_context_config(env, config_dir=str(ROOT / "config/aws"))
template = load_template(ROOT / f"config/synapse/{env}.yaml")
account = aws.get_caller_identity().account_id
region = aws.get_region().region
if config.get("AWS_ACCOUNT") and account != config["AWS_ACCOUNT"]:
    raise ValueError(f"{env} deploys to account {config['AWS_ACCOUNT']}, not {account}")
prefix = f"{config['PROJECT_NAME']}-{env}"
tags = {**(config.get("TAGS") or {}), "Environment": env, "ManagedBy": "pulumi:rapid-infra"}
# Every bucket can hold a contributor's data or what describes it (receipts list file paths)
data_tags = {**tags, **(config.get("DATA_STORE_TAGS") or {})}
buckets = config.get("BUCKETS") or []

# -------------------
# Alarms: every alarm emails this topic
# -------------------
alarm_topic = aws.sns.Topic("alarms", name=f"{prefix}-alarms", tags=tags)
aws.sns.TopicPolicy(
    "alarms-policy",
    arn=alarm_topic.arn,
    policy=policy_document(
        [
            {
                "Sid": "CloudWatchAlarms",
                "Effect": "Allow",
                "Principal": {"Service": "cloudwatch.amazonaws.com"},
                "Action": "sns:Publish",
                "Resource": alarm_topic.arn,
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:cloudwatch:{region}:{account}:alarm:*"},
                },
            },
            {
                "Sid": "DenyInsecureTransport",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "sns:Publish",
                "Resource": alarm_topic.arn,
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            },
        ]
    ),
)
# A stack secret, not the committed config: an address is personal data in a public repo
alarm_email = stack_config.get_secret("alarmEmail") or config.get("ALARM_EMAIL") or None
if alarm_email:
    aws.sns.TopicSubscription(
        "alarms-email", topic=alarm_topic.arn, protocol="email", endpoint=alarm_email
    )

ctx = Context(
    prefix=prefix,
    environment=env,
    region=region,
    account=account,
    tags=tags,
    telemetry=config.get("TELEMETRY") or {},
    alarm_topic=alarm_topic,
    errors_per_5_minutes=(config.get("LAMBDA_ERROR_ALARMS") or {}).get("errors_per_5_minutes", 1),
)

# -------------------
# Buckets: the replica, the state bucket's replication, results, and one per provider
# -------------------
replication = Replication(prefix, f"{prefix}-replica-{account}", REPLICA_REGION, data_tags)
state_bucket = f"{prefix}-pulumi-state-{account}"
replication.add("state", state_bucket, f"arn:aws:s3:::{state_bucket}", depends_on=[])
sync = config["SYNC"]
results_bucket, _ = secure_bucket(
    "results",
    f"{prefix}-results-{account}",
    replication=replication,
    tags=data_tags,
    lifecycle_rules=[
        {
            "id": "runs",
            "status": "Enabled",
            "filter": {"prefix": "runs/"},
            "expiration": {"days": sync["runs_retention_days"]},
            "noncurrent_version_expiration": {"noncurrent_days": 30},
        },
    ],
)
providers = {}
for b in buckets:
    owners = [
        str(o)
        for o in (b.get("synapse_owners") or {}).get("team_ids", [])
        + (b.get("synapse_owners") or {}).get("user_ids", [])
    ]
    if b["data_manager_id"] not in owners:
        # The storage location's creator must be in owner.txt, and only the creator may register
        # file handles in it
        owners.append(b["data_manager_id"])
    providers[b["bucket_name"]] = provider_bucket(
        f"bucket-{b['bucket_name']}",
        b["bucket_name"],
        synapse_accounts=config["SYNAPSE"]["aws_account_ids"],
        owners=owners,
        replication=replication,
        tags=data_tags,
    )

executors = Executors(
    ctx,
    sync=sync,
    synapse=config["SYNAPSE"],
    projects=compile_projects(template, buckets),
    provider_buckets=providers,
    results_bucket=results_bucket,
    rddc_files=rddc_sidecar.prepare_files(RDDC_TARGET),
)

pulumi.export("invokeFunction", executors.invoke.name)
# The endpointUrl of the rapid-intake registration
pulumi.export("invokeUrl", executors.invoke_url.function_url)
pulumi.export("stateMachines", {k: sm.arn for k, sm in executors.state_machines.items()})
pulumi.export("resultsBucket", results_bucket.bucket)
pulumi.export("providerBuckets", list(providers))
pulumi.export("replicaBucket", replication.bucket.bucket)
