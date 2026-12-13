"""
The Pulumi program (infra/__main__.py) run with the poc stack's config against mocks: what it
would create, checked against what Vanta's AWS tests and the executor model require.
"""

import asyncio
import json
import runpy
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pulumi
import pytest

ROOT = Path(__file__).parents[2]
ACCOUNT, REGION = "111111111111", "us-east-1"
# config/aws/poc.yaml's placeholders: prod Synapse's account, then the developer stack's
SYNAPSE_ACCOUNTS = ["222222222222", "333333333333"]
PREFIX = "rapid-poc"
PROVIDER = f"{PREFIX}-provider-{ACCOUNT}"
REPLICA = f"{PREFIX}-replica-{ACCOUNT}"


class Mocks(pulumi.runtime.Mocks):
    def __init__(self):
        self.resources = []

    def new_resource(self, args):
        inputs = args.inputs
        name = inputs.get("name") or args.name
        service, kind = args.typ.split(":")[1].split("/")[0], args.typ.rsplit(":", 1)[-1]
        state = {
            **inputs,
            "name": name,
            "arn": f"arn:aws:{service}:{REGION}:{ACCOUNT}:{kind.lower()}:{name}",
        }
        if args.typ == "aws:s3/bucket:Bucket":
            name = inputs["bucket"]
            state.update(bucket=name, arn=f"arn:aws:s3:::{name}")
        elif args.typ == "aws:iam/role:Role":
            state["arn"] = f"arn:aws:iam::{ACCOUNT}:role/{name}"
        elif args.typ == "aws:sqs/queue:Queue":
            state["url"] = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{name}"
        self.resources.append(SimpleNamespace(type=args.typ, name=args.name, inputs=inputs))
        return name, state

    def call(self, args):
        return {
            "aws:index/getCallerIdentity:getCallerIdentity": {
                "accountId": ACCOUNT,
                "arn": f"arn:aws:iam::{ACCOUNT}:user/ci",
                "userId": "CI",
            },
            "aws:index/getRegion:getRegion": {"name": REGION, "region": REGION},
        }.get(args.token, {})


@pytest.fixture(scope="module")
def resources():
    """{type: [resource]} of everything the poc stack's program creates."""
    mocks = Mocks()

    def run_program():
        runpy.run_path(str(ROOT / "infra/__main__.py"))

    # Pulumi's runtime needs a current event loop, which an earlier asyncio.run() unsets
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        pulumi.runtime.set_mocks(mocks, project="rapid-infra", stack="poc", preview=False)
        pulumi.runtime.test(run_program)()
    finally:
        asyncio.set_event_loop(None)
        loop.close()
    by_type = defaultdict(list)
    for r in mocks.resources:
        by_type[r.type].append(r)
    return by_type


def _statements(policy: str) -> list:
    return json.loads(policy)["Statement"]


def _for_bucket(resources, type_, bucket):
    return [r for r in resources[type_] if r.inputs.get("bucket") == bucket]


def test_every_bucket_is_hardened(resources):
    buckets = [b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]]
    assert sorted(buckets) == sorted([REPLICA, f"{PREFIX}-results-{ACCOUNT}", PROVIDER])
    for bucket in buckets:
        [versioning] = _for_bucket(resources, "aws:s3/bucketVersioning:BucketVersioning", bucket)
        assert versioning.inputs["versioningConfiguration"]["status"] == "Enabled"
        [sse] = _for_bucket(
            resources,
            "aws:s3/bucketServerSideEncryptionConfiguration:"
            "BucketServerSideEncryptionConfiguration",
            bucket,
        )
        assert sse.inputs["rules"] == [
            {"applyServerSideEncryptionByDefault": {"sseAlgorithm": "AES256"}}
        ]
        [block] = _for_bucket(
            resources, "aws:s3/bucketPublicAccessBlock:BucketPublicAccessBlock", bucket
        )
        flags = (
            "blockPublicAcls",
            "blockPublicPolicy",
            "ignorePublicAcls",
            "restrictPublicBuckets",
        )
        assert all(block.inputs[k] is True for k in flags), bucket
        [ownership] = _for_bucket(
            resources, "aws:s3/bucketOwnershipControls:BucketOwnershipControls", bucket
        )
        assert ownership.inputs["rule"] == {"objectOwnership": "BucketOwnerEnforced"}
        [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", bucket)
        arn = f"arn:aws:s3:::{bucket}"
        assert {
            "Sid": "DenyInsecureTransport",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": "s3:*",
            "Resource": [arn, f"{arn}/*"],
            "Condition": {"Bool": {"aws:SecureTransport": "false"}},
        } in _statements(policy.inputs["policy"])


def test_every_bucket_but_the_replica_replicates_to_it(resources):
    replicated = {
        r.inputs["bucket"]: r.inputs["rules"]
        for r in resources["aws:s3/bucketReplicationConfig:BucketReplicationConfig"]
    }
    sources = {b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]} - {REPLICA}
    # And the state bucket, which bootstrap.sh creates
    assert set(replicated) == sources | {f"{PREFIX}-pulumi-state-{ACCOUNT}"}
    for bucket, rules in replicated.items():
        [rule] = rules
        assert rule["status"] == "Enabled" and rule["filter"] == {}, bucket
        assert rule["destination"]["bucket"] == f"arn:aws:s3:::{REPLICA}", bucket
        # A delete marker stays in its source: the replica keeps every version
        assert rule["deleteMarkerReplication"] == {"status": "Disabled"}, bucket
    # Nor does any version of a provider's objects expire
    lifecycle = "aws:s3/bucketLifecycleConfiguration:BucketLifecycleConfiguration"
    assert not _for_bucket(resources, lifecycle, PROVIDER)


def test_provider_bucket_policy(resources):
    [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", PROVIDER)
    arn, objects = f"arn:aws:s3:::{PROVIDER}", f"arn:aws:s3:::{PROVIDER}/*"
    synapse = {"AWS": [f"arn:aws:iam::{account}:root" for account in SYNAPSE_ACCOUNTS]}
    anyone = {"AWS": "*"}
    assert _statements(policy.inputs["policy"])[1:] == [
        {
            "Sid": "ReadAccess",
            "Effect": "Allow",
            "Principal": synapse,
            "Action": ["s3:ListBucket*", "s3:GetBucketLocation"],
            "Resource": arn,
        },
        {
            "Sid": "WriteAccess",
            "Effect": "Allow",
            "Principal": synapse,
            "Action": ["s3:*Object*", "s3:*MultipartUpload*"],
            "Resource": objects,
        },
        {
            "Sid": "DenySynapseOwnerFileWrite",
            "Effect": "Deny",
            "Principal": anyone,
            "Action": ["s3:PutObject*", "s3:DeleteObject*"],
            "Resource": f"{arn}/*owner.txt",
            "Condition": {"StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS}},
        },
    ]


def test_provider_bucket_policy_grants_the_developer_stacks_account(resources):
    [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", PROVIDER)
    granted = {
        s["Sid"]: s["Principal"]["AWS"]
        for s in _statements(policy.inputs["policy"])
        if s["Effect"] == "Allow"
    }
    developer_stack = "arn:aws:iam::333333333333:root"
    assert developer_stack in granted["ReadAccess"] and developer_stack in granted["WriteAccess"]


def test_owner_txt_names_the_data_manager(resources):
    [owner] = _for_bucket(resources, "aws:s3/bucketObjectv2:BucketObjectv2", PROVIDER)
    assert owner.inputs["key"] == "owner.txt"
    assert owner.inputs["content"] == "2000001"
