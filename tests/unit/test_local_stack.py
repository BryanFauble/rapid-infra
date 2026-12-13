import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import local_stack  # noqa: E402


def test_every_aws_call_of_the_local_stack_goes_to_localstack():
    endpoints = {k: v for k, v in local_stack.LOCAL_ENV.items() if k.startswith("AWS_ENDPOINT_URL")}
    assert endpoints == {
        "AWS_ENDPOINT_URL": "http://localhost:4566",
        # S3 Control's host is <account ID>.<this host>: LocalStack's domain resolves any of them
        "AWS_ENDPOINT_URL_S3_CONTROL": "http://localhost.localstack.cloud:4566",
    }
    assert {urlsplit(url).port for url in endpoints.values()} == {4566}
    # And with LocalStack's fake keys only
    assert (local_stack.LOCAL_ENV["AWS_ACCESS_KEY_ID"], local_stack.ACCOUNT) == ("test", "0" * 12)


def test_the_local_configs_follow_their_schemas_and_compile():
    from src.synapse_template import compile_projects, validate_template
    from src.utils import _deep_merge, _read_file, validate_config

    users = {name: {"id": str(2000001 + i)} for i, name in enumerate(local_stack.ROLES)}
    clients = {name: {"client_id": str(100001 + i)} for i, name in enumerate(local_stack.EXECUTORS)}

    aws, template = local_stack.local_configs(users, clients)

    validate_config(_deep_merge(_read_file(Path("config/aws/base.yaml")), aws))
    validate_template(template)
    [project] = compile_projects(template, aws["BUCKETS"]).values()
    # The contributor submits, reads its runs (the project) and its reports, and uploads
    contributor = int(users["contributor"]["id"])
    acls = {
        name: r["properties"]["grants"]
        for name, r in project["template"]["resources"].items()
        if r["type"] == "acl"
    }
    assert {g["principal"] for g in acls["project_acl"]} == {contributor}
    assert {"READ", "DOWNLOAD"} <= set(
        *[g["access_type"] for g in acls["report_folder_acl"] if g["principal"] == contributor]
    )
