# Adding a provider

A provider is one entry in each of two config files, added in one pull request.
Merging it deploys the provider's AWS resources and, once the bucket's data manager has saved the bucket's config task in Synapse, sets up its Synapse project and Upload Task acting for them, which gives the provider's contributors everything they need to send a batch.

**The example.** Each step ends with the provider `rapid-local-provider` of the [local stack](local.md), deployed and set up on 2026-12-13.
Its commands and outputs are real, and its IDs are the local Synapse's and LocalStack's.

## Before you start

- **A data manager.** A [certified](../reference/glossary.md#certified-user) Synapse user, named by the bucket's [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), whose consent the executors act on. No long-lived token of theirs is stored: each run's tokens sit in a secret of that run alone, which Cleanup deletes once the run stops ([The data manager is the boundary](../how-it-works/access.md#the-data-manager-is-the-boundary)).
- **The environment's executors**, deployed and registered in Synapse, each OAuth client with the exchange policy that ACT writes for it: [`rapid-infra-apply` and `rapid-intake`](../reference/glossary.md#executor) ([Register the executors](deploy.md#register-the-executors)).
- **A sidecar schema**, registered in Synapse as a [JSON schema](https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.JsonSchemaController), whose `$id` the project's [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id) names.
  Synapse validates a submitted sidecar against it whole, except each top-level array that the schema declares with `items` and nothing else that sees the array as a whole, which it validates an entry at a time.
  Only such arrays may take a sidecar past 1 MiB, so declare `distribution` and `subjects` that way.
- **The example to copy from**, [Adding a provider](../reference/schemas.md#adding-a-provider) in the configuration reference, with a comment on each key.

!!! warning "Never create the provider's Synapse project by hand"
    A project made by hand stores uploads in Synapse's default storage until an apply makes the bucket its only upload destination.
    The apply executor creates a project and never adopts one, and the intake executor refuses a project that the data manager did not create.

## 1. Declare the provider

1. Copy the example's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry into [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and set:
    - [`bucket_name`](../reference/schemas.md#bucket.bucket_name), a name no other S3 bucket has;
    - [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), the data manager's Synapse user ID;
    - [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id), the values every sidecar for the bucket must carry;
    - optionally [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners), the other principals that may create a [storage location](../reference/glossary.md#storage-location) on the bucket.
2. Copy the example's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry into [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and set:
    - [`name`](../reference/schemas.md#project.name), a project name that no other Synapse project has;
    - [`bucket`](../reference/schemas.md#project.bucket), `$ref.BucketName.<bucket_name>`;
    - [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id);
    - [`assignee`](../reference/schemas.md#project.assignee), the user or team that submits batches. When the assignee is not the data manager, the [`submissions`](../reference/glossary.md#submissions-folder) folder gets sharing settings of its own, `project_acl`'s with READ, CREATE and UPDATE added for the assignee, the access Synapse checks when it stores a submitted sidecar as its submitter; and the [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder adds [`download`](../reference/schemas.md#acl.download) for the assignee, who reads its runs' reports there;
    - [`sts_acl`](../reference/schemas.md#project.sts_acl), the uploaders at [`edit_delete`](../reference/schemas.md#acl.edit_delete), the only level at which Synapse issues [upload credentials](../reference/glossary.md#upload-credentials);
    - [`project_acl`](../reference/schemas.md#project.project_acl), the contributors at [`view`](../reference/schemas.md#acl.view) or [`download`](../reference/schemas.md#acl.download), since Synapse shows a task's runs only to a principal that can read its project, and anyone else who reads the project;
    - optionally [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version), the attestation text version that the contributors accept with each submission;
    - optionally [`report_acl`](../reference/schemas.md#project.report_acl), [`notify`](../reference/schemas.md#project.notify) and [`next_task_template`](../reference/schemas.md#project.next_task_template).

Write each principal under [`team_ids`](../reference/schemas.md#principals.team_ids) or [`user_ids`](../reference/schemas.md#principals.user_ids).
rapid-infra creates no team: an ACL names teams that exist in Synapse.

**Example:** the local stack's two files, as [`tools/local_stack.py setup`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) writes them, with a comment on every value.
The provider's own entries are the one under [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) and the one under [`projects`](../reference/schemas.md#synapsetemplate.projects).
The other keys are the environment's.

```yaml title="config/aws/local.yaml"
# yaml-language-server: $schema=../../schema/rapid-config.schema.json#/definitions/AwsEnvConfig
# Written by tools/local_stack.py setup for this machine's local stack (docs/develop/local.md)
AWS_ACCOUNT: '000000000000'  # the AWS account the stack deploys to: LocalStack's
SYNAPSE:  # the Synapse stack that the executors work with
  endpoint: http://localhost:8080/services-repository-develop-SNAPSHOT  # the local Synapse's base URL
  api_url: http://backend:8080/services-repository-develop-SNAPSHOT  # where the functions call the local Synapse, on its Docker network
  web_url: http://localhost:8888  # the local Synapse's web client, where each message's link goes
  aws_account_ids:  # the AWS accounts that Synapse reads and writes the provider bucket from
  - '000000000000'  # LocalStack's account, the only one in the local stack
  executors:  # the OAuth client of each executor that the stack runs
    rapid-intake:  # the intake executor, which registers each submitted batch
      client_id: '100001'  # the intake executor's OAuth client ID in the local Synapse
    cirro-qc-stub:  # the QC stand-in, which runs after each intake run that succeeded
      client_id: '100002'  # the QC stand-in's OAuth client ID in the local Synapse
SYNC:  # how each intake run registers its files
  files_per_batch: 1  # one file per Sync invocation, since LocalStack runs no ItemBatcher
TELEMETRY:  # the executors' traces
  enabled: false  # the functions export no traces
BUCKETS:  # the provider buckets
- bucket_name: rapid-local-provider  # the provider bucket's name, unique across S3
  data_manager_id: '3412393'  # the Synapse user the executors act for: local-data-manager
  source_id: example-source-local  # the sourceId that every sidecar for this bucket carries
  contributor_id: example-contributor-local  # the contributorId that every sidecar for this bucket carries
```

```yaml title="config/synapse/local.yaml"
# yaml-language-server: $schema=../../schema/rapid-config.schema.json#/definitions/SynapseTemplate
# Written by tools/local_stack.py setup for this machine's local stack (docs/develop/local.md)
projects:  # one Synapse project per provider bucket
- name: RAPID local provider 3412393  # the Synapse project's name, unique across Synapse
  bucket: $ref.BucketName.rapid-local-provider  # the BUCKETS entry whose bucket_name is rapid-local-provider
  sidecar_schema_id: rapid.local-Sidecar-1.1.0  # the Synapse JSON schema that each submitted sidecar must match
  assignee: '3412394'  # the user who may submit to the Upload Task, local-contributor: the submissions folder's own sharing gives them READ, CREATE and UPDATE, and the reports folder's download
  attestation_text_version: intake-attestation-v1  # the attestation text version that the contributor accepts
  next_task_template:  # the task that Synapse creates after each batch whose run SUCCEEDED
    data_type: qc:${sourceId}:${batchId}  # the next task's dataType, with the batch's sourceId and batchId filled in
    executor_id: cirro-qc-stub  # the executor that runs the next task
  project_acl:  # the project's exact sharing settings
    view:  # Can view, which shows the contributor the Upload Task's runs
      user_ids:  # the Synapse users at that level
      - 3412394  # local-contributor
  sts_acl:  # the sts folder's exact sharing settings
    edit_delete:  # Can edit and delete, the level at which Synapse issues upload credentials
      user_ids:  # the Synapse users at that level
      - 3412394  # local-contributor
```

## 2. Deploy the AWS resources

=== "dev"

    Open the pull request into [`dev`](deploy.md#environments), and merge it once its checks pass.

=== "prod"

    Add the entries to the [`prod`](deploy.md#environments) files in a pull request into `dev`.
    The entries reach prod with the next `dev` → `prod` pull request ([Ship a change](deploy.md#ship-a-change)).

**Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the pre-commit hooks and the tests, which load every environment's config and test the Pulumi program with Pulumi's mocks ([`tests/unit/test_infra.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tests/unit/test_infra.py)).
A [`$ref`](../reference/schemas.md#project.bucket) that names no bucket of the environment fails them, and so does a key that fails a check ([What the checks catch](change-config.md#what-the-checks-catch)).
Merging runs [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) for the environment ([`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml)), which creates the bucket, its policy and its [`owner.txt`](../reference/glossary.md#owner-txt), and gives the state machines the project's settings.
Then it starts each bucket's apply run ([3. Set up the Synapse project](#3-set-up-the-synapse-project)).

**Example:** the local stack, deployed again with [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/), changes nothing.

```console
$ cd infra && pulumi up --stack local --yes
Outputs:
    cirroStubUrl   : "http://uquc2yqeotjbsic8ylbfl6xyrfeo3xvt.lambda-url.us-east-1.localhost.localstack.cloud:4566/"
    dashboard      : "https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1#dashboards/dashboard/rapid-local"
    invokeFunction : "rapid-local-invoke"
    invokeUrl      : "http://p3bp2rz2zox60sxahbnvhsuyul4itrbf.lambda-url.us-east-1.localhost.localstack.cloud:4566/"
    providerBuckets: ["rapid-local-provider"]
    replicaBucket  : "rapid-local-replica-000000000000"
    resultsBucket  : "rapid-local-results-000000000000"
    stateMachines  : {intake: "arn:aws:states:us-east-1:000000000000:stateMachine:rapid-local-intake"}
Resources:
    95 unchanged
```

### What the deploy makes { #what-the-deploy-makes }

The stack's 94 resources, and the stack itself, grouped by kind.
Every name starts with the environment's prefix, `rapid-local`, but a provider bucket's, which is its [`bucket_name`](../reference/schemas.md#bucket.bucket_name), and the run explorer's, `customWidget-rapid-local-explorer`.

| Kind | In the example | Code |
|---|---|---|
| Buckets | The provider's `rapid-local-provider`, the [results bucket](../reference/glossary.md#results-bucket) `rapid-local-results-000000000000` and the replica `rapid-local-replica-000000000000`, each with Block Public Access, owner-enforced objects, SSE-S3 encryption and versioning. The provider's bucket also has CORS for browser uploads from Synapse and its [`owner.txt`](../reference/glossary.md#owner-txt), `3412393`; the results bucket has a lifecycle rule for `runs/`. | [`provider_bucket`, `secure_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), [`infra/__main__.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |
| Bucket policies | One per bucket, each denying any request without TLS. The provider's also lets Synapse's AWS accounts list, read and write it, and makes upload sessions write-only ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)). | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Replication | The role `rapid-local-replication`, and a replication rule and role policy for each of the provider, results and Pulumi state buckets, to the replica in us-west-2. | [`Replication`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| KMS key | `token-key`, with the alias `alias/rapid-local-tokens`: the key of every run's token secret, rotated yearly. | [`Executors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Functions | `rapid-local-invoke`, `-prepare`, `-resolve-storage`, `-sync`, `-finalize`, `-cleanup`, `-cirro-qc-stub` and `customWidget-rapid-local-explorer`, each with its own role and role policy, a 365-day log group and an errors alarm. | [`function`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py), [`Executors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Function URLs | `invoke-url`, Invoke's, which is the stack output [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), and `cirro-qc-stub-url`, the output [`cirroStubUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py). Each has two permissions that let any caller reach it, since the subject token in each call authenticates it. | [`_public_url`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| State machine | `rapid-local-intake`, with its role `rapid-local-states`, and a 365-day log group for each of the intake and apply state machines. | [`intake_definition`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| EventBridge | `rapid-local-run-stopped`, which invokes Cleanup for every stopped execution, and `rapid-local-run-failed`, which emails each failed one to the alarm topic, with their targets. | [`Executors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Queue | `rapid-local-cleanup-dlq`, Cleanup's dead-letter queue and on-failure destination, with its policy. | [`Executors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Alarms | Ten: each function's errors alarm, and the queue's depth and age alarms. They notify the topic `rapid-local-alarms`, which has its own policy. The dashboard `rapid-local` shows them. | [`function`, `queue_age_alarm`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py), [`dashboard`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/dashboard.py) |
| Secrets | None in the stack. Each executor's client secret, `rapid-local/executor/<executorId>`, is made outside it ([Register the executors](deploy.md#register-the-executors)), and Invoke makes each run's token secret, `rapid-local/run/<executorId>/<run ID>`, for that run alone. | [`Executors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |

A stack whose [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) has `rapid-infra-apply` also has the apply executor: its ECR repository and image, its function and its state machine, and [`start-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py), a function without a URL that the stack output [`startApplyFunction`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) names.

??? example "Every resource of the example, by kind"
    The resources of `pulumi stack export --stack local`, each as its Pulumi type, its name and its ID.

    ```text title="Buckets (24)"
    bucket  bucket-rapid-local-provider  rapid-local-provider
    bucket  replica  rapid-local-replica-000000000000
    bucket  results  rapid-local-results-000000000000
    bucketCorsConfiguration  bucket-rapid-local-provider-cors  rapid-local-provider
    bucketLifecycleConfiguration  results-lifecycle  rapid-local-results-000000000000
    bucketObjectv2  bucket-rapid-local-provider-owner-txt  rapid-local-provider/owner.txt
    bucketOwnershipControls  bucket-rapid-local-provider-ownership  rapid-local-provider
    bucketOwnershipControls  replica-ownership  rapid-local-replica-000000000000
    bucketOwnershipControls  results-ownership  rapid-local-results-000000000000
    bucketPolicy  bucket-rapid-local-provider-policy  rapid-local-provider
    bucketPolicy  replica-policy  rapid-local-replica-000000000000
    bucketPolicy  results-policy  rapid-local-results-000000000000
    bucketPublicAccessBlock  bucket-rapid-local-provider-public-access-block  rapid-local-provider
    bucketPublicAccessBlock  replica-public-access-block  rapid-local-replica-000000000000
    bucketPublicAccessBlock  results-public-access-block  rapid-local-results-000000000000
    bucketReplicationConfig  bucket-rapid-local-provider-replication  rapid-local-provider
    bucketReplicationConfig  results-replication  rapid-local-results-000000000000
    bucketReplicationConfig  state-replication  rapid-local-pulumi-state-000000000000
    bucketServerSideEncryptionConfiguration  bucket-rapid-local-provider-encryption  rapid-local-provider
    bucketServerSideEncryptionConfiguration  replica-encryption  rapid-local-replica-000000000000
    bucketServerSideEncryptionConfiguration  results-encryption  rapid-local-results-000000000000
    bucketVersioning  bucket-rapid-local-provider-versioning  rapid-local-provider
    bucketVersioning  replica-versioning  rapid-local-replica-000000000000
    bucketVersioning  results-versioning  rapid-local-results-000000000000
    ```

    ```text title="Policies and roles (29)"
    permission  cirro-qc-stub-url-invoke-permission  cirro-qc-stub-url-invoke-permission-730e30b
    permission  cirro-qc-stub-url-permission  cirro-qc-stub-url-permission-5a706cc
    permission  cleanup-from-events  cleanup-from-events-10f53f2
    permission  invoke-url-invoke-permission  invoke-url-invoke-permission-c79163f
    permission  invoke-url-permission  invoke-url-permission-df58965
    queuePolicy  cleanup-dlq-policy  http://sqs.us-east-1.localhost.localstack.cloud:4566/000000000000/rapid-local-cleanup-dlq
    role  cirro-qc-stub-role  rapid-local-cirro-qc-stub-role
    role  cleanup-role  rapid-local-cleanup-role
    role  explorer-role  customWidget-rapid-local-explorer-role
    role  finalize-role  rapid-local-finalize-role
    role  invoke-role  rapid-local-invoke-role
    role  prepare-role  rapid-local-prepare-role
    role  replication-role  rapid-local-replication
    role  resolve-storage-role  rapid-local-resolve-storage-role
    role  states-role  rapid-local-states
    role  sync-role  rapid-local-sync-role
    rolePolicy  bucket-rapid-local-provider-replication-policy  rapid-local-replication:bucket-rapid-local-provider-replication-policy-bfee92b
    rolePolicy  cirro-qc-stub-policy  rapid-local-cirro-qc-stub-role:cirro-qc-stub-policy-be33e2a
    rolePolicy  cleanup-policy  rapid-local-cleanup-role:cleanup-policy-91d24e4
    rolePolicy  explorer-policy  customWidget-rapid-local-explorer-role:explorer-policy-79e51fe
    rolePolicy  finalize-policy  rapid-local-finalize-role:finalize-policy-3083c52
    rolePolicy  invoke-policy  rapid-local-invoke-role:invoke-policy-aabb8f2
    rolePolicy  prepare-policy  rapid-local-prepare-role:prepare-policy-ecbd392
    rolePolicy  resolve-storage-policy  rapid-local-resolve-storage-role:resolve-storage-policy-154293f
    rolePolicy  results-replication-policy  rapid-local-replication:results-replication-policy-91da313
    rolePolicy  state-replication-policy  rapid-local-replication:state-replication-policy-2cef61b
    rolePolicy  states-policy  rapid-local-states:states-policy-24fea8e
    rolePolicy  sync-policy  rapid-local-sync-role:sync-policy-eda96cf
    topicPolicy  alarms-policy  arn:aws:sns:us-east-1:000000000000:rapid-local-alarms
    ```

    ```text title="KMS (2)"
    alias  token-key-alias  alias/rapid-local-tokens
    key  token-key  f1f70504-cba5-4143-bb65-5c544f71c7c7
    ```

    ```text title="Functions, function URLs and an invoke config (11)"
    function  cirro-qc-stub  rapid-local-cirro-qc-stub
    function  cleanup  rapid-local-cleanup
    function  explorer  customWidget-rapid-local-explorer
    function  finalize  rapid-local-finalize
    function  invoke  rapid-local-invoke
    function  prepare  rapid-local-prepare
    function  resolve-storage  rapid-local-resolve-storage
    function  sync  rapid-local-sync
    functionEventInvokeConfig  cleanup-on-failure  rapid-local-cleanup
    functionUrl  cirro-qc-stub-url  rapid-local-cirro-qc-stub
    functionUrl  invoke-url  rapid-local-invoke
    ```

    ```text title="Queues, topics, EventBridge and state machines (7)"
    eventRule  failed-rule  rapid-local-run-failed
    eventRule  stopped-rule  rapid-local-run-stopped
    eventTarget  failed-target  rapid-local-run-failed-failed-target-c0a3b23
    eventTarget  stopped-target  rapid-local-run-stopped-stopped-target-df742d9
    queue  cleanup-dlq  http://sqs.us-east-1.localhost.localstack.cloud:4566/000000000000/rapid-local-cleanup-dlq
    stateMachine  intake  arn:aws:states:us-east-1:000000000000:stateMachine:rapid-local-intake
    topic  alarms  arn:aws:sns:us-east-1:000000000000:rapid-local-alarms
    ```

    ```text title="Alarms, the dashboard and log groups (21)"
    dashboard  dashboard  rapid-local
    logGroup  cirro-qc-stub-logs  /aws/lambda/rapid-local-cirro-qc-stub
    logGroup  cleanup-logs  /aws/lambda/rapid-local-cleanup
    logGroup  explorer-logs  /aws/lambda/customWidget-rapid-local-explorer
    logGroup  finalize-logs  /aws/lambda/rapid-local-finalize
    logGroup  invoke-logs  /aws/lambda/rapid-local-invoke
    logGroup  prepare-logs  /aws/lambda/rapid-local-prepare
    logGroup  rapid-local-apply-logs  /aws/vendedlogs/states/rapid-local-apply
    logGroup  rapid-local-intake-logs  /aws/vendedlogs/states/rapid-local-intake
    logGroup  resolve-storage-logs  /aws/lambda/rapid-local-resolve-storage
    logGroup  sync-logs  /aws/lambda/rapid-local-sync
    metricAlarm  cirro-qc-stub-errors  rapid-local-cirro-qc-stub-errors
    metricAlarm  cleanup-dlq-age  rapid-local-cleanup-dlq-age
    metricAlarm  cleanup-dlq-depth  rapid-local-cleanup-dlq-depth
    metricAlarm  cleanup-errors  rapid-local-cleanup-errors
    metricAlarm  explorer-errors  customWidget-rapid-local-explorer-errors
    metricAlarm  finalize-errors  rapid-local-finalize-errors
    metricAlarm  invoke-errors  rapid-local-invoke-errors
    metricAlarm  prepare-errors  rapid-local-prepare-errors
    metricAlarm  resolve-storage-errors  rapid-local-resolve-storage-errors
    metricAlarm  sync-errors  rapid-local-sync-errors
    ```

## 3. Set up the Synapse project

The bucket's data manager consents once, in Synapse, by saving the bucket's config task.
Each deploy then starts a run of it, which sets up the project acting for the data manager.

1. As the bucket's data manager, signed in to Synapse's web UI, save the bucket's config task in the environment's [`control_project_id`](../reference/schemas.md#synapsetemplate.control_project_id), an External Execution [curation task](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/curation/CurationTask.html):

    | Field | Value |
    |---|---|
    | `dataType` | `config:<bucket_name>`, the bucket's [`bucket_name`](../reference/schemas.md#bucket.bucket_name) after [`CONFIG_TASK`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_apply/apply.py) |
    | `executorId` | [`rapid-infra-apply`](../reference/glossary.md#executor) |
    | `delegatedExecutorIds` | [`rapid-intake`](../reference/glossary.md#executor), and [`cirro-qc-stub`](../reference/glossary.md#executor) when the project's [`next_task_template`](../reference/schemas.md#project.next_task_template) names it |
    | `runAsPrincipalId` | the data manager, who saves the task |

    **Result:** the saved task is the data manager's consent, bound to that task.
    `rapid-infra-apply` may act as them on the task's runs, and those runs may save, as them, tasks whose executors are among `delegatedExecutorIds`, such as the project's [Upload Task](../reference/glossary.md#upload-task).
    The consent lasts 365 days, and Synapse messages the data manager 30 days before it ends; saving the task again renews it.
    The data manager can revoke it at any time on the task's page (`DELETE /curation/task/{taskId}/consent`, [curation task API](https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.CurationTaskController)).
    Revoking it cancels at once the active runs of the config task and of every task its runs saved, the Upload Task included, and Synapse refuses their later runs.

2. Deploy ([2. Deploy the AWS resources](#2-deploy-the-aws-resources)).
   After each `pulumi up`, [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) invokes the stack's [`startApplyFunction`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), [`start_apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py), which asks Synapse to start a run of each bucket's config task as the `rapid-infra-apply` client.
   A stack that CI never deploys starts the runs with the same function, after [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) ([`aws lambda invoke`](https://docs.aws.amazon.com/cli/latest/reference/lambda/invoke.html)):

    ```console
    AWS_PROFILE=<profile> aws lambda invoke --function-name rapid-<env>-start-apply \
      --cli-binary-format raw-in-base64-out \
      --payload '{"externalReference": "Sage-Bionetworks-IT/rapid-infra@<commit> by <your GitHub username>"}' \
      start-apply.json
    ```

    **Result:** each run's trigger is `CLIENT`, and its `externalReference`, `<repository>@<commit> by <actor>`, records the commit and who merged it.
    Synapse invokes the apply executor, [`rapid-infra-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_apply/apply.py), for each run, and the executor acts for the data manager on that run only.
    It applies the project's synapseformation template ([`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py)), then checks that Synapse matches it.
    The template's [`upload_task`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) is the project's Upload Task, `upload:<source_id>`, whose `taskId` each contributor submits to.
    It names the project's storage location without STS and its folders, the [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id), the intake executor `rapid-intake`, the data manager as its run-as user, and the project's [`assignee`](../reference/schemas.md#project.assignee) and [`next_task_template`](../reference/schemas.md#project.next_task_template).
    Its `heartbeatSeconds` is Synapse's default, 600 seconds ([The run's progress](../how-it-works/run.md#the-runs-progress)).
    Synapse refuses a bucket's run while the data manager's consent is not live, or while the config task has an active run: the function then raises, naming each refused bucket and Synapse's reason, which fails CI's step.

**Example:** the local stack has no apply executor, so [`tools/local_stack.py project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) applies the same template, the Upload Task included, as the data manager with their own token.
Here it applies a change of the project's config to a project set up already: the contributor's `view` in `project_acl`, and the `intake-reports` folder's own sharing settings for the assignee.

```console
$ python tools/local_stack.py project
 ~  pulumi-python:dynamic:Resource project_acl updating (0s) [diff: ~grants]
 +  pulumi-python:dynamic:Resource report_folder_acl creating (0s)
 +  pulumi-python:dynamic:Resource report_folder_acl created (0.19s)
 ~  pulumi-python:dynamic:Resource project_acl updated (0.23s) [diff: ~grants]
...
```

## What connects the provider to Synapse { #what-connects-the-provider-to-synapse }

Each Synapse object below is one resource of the project's template, or one object that the data manager or the executors' registration saves, and each one points at an AWS resource of the stack.

| Synapse object | In the example | Connects to | Made by | Synapse's docs |
|---|---|---|---|---|
| The project's [storage location](../reference/glossary.md#storage-location) without STS, [`bucket_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), which requires entity authorization | location `3` on `rapid-local-provider` | the provider bucket, whose [`owner.txt`](../reference/glossary.md#owner-txt) lists the location's creator, the data manager, and whose every file Synapse serves only through its FileEntity | the apply executor ([`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py)) | [ExternalS3StorageLocationSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/ExternalS3StorageLocationSetting.html), [custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html) |
| The project's upload destination, [`project_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | location `3`, the project's only one | that storage location, so every registered file is on the bucket | the apply executor | [UploadDestinationListSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/UploadDestinationListSetting.html) |
| The `submissions` and `intake-reports` folders' upload destinations, [`submissions_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`report_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | location `1`, Synapse's own storage | Synapse's own bucket, so no sidecar or report is on the provider bucket | the apply executor | [UploadDestinationListSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/UploadDestinationListSetting.html) |
| The project, [`project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `syn9602620`, `RAPID local provider 3412393` | its upload destination | the apply executor | [Project](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Project.html) |
| The folders [`sts_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), [`submissions_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), [`data_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`report_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `sts` `syn9602621`, `submissions` `syn9602622`, `data` `syn9602624` and `intake-reports` `syn9602623` | the bucket's keys, which `data` mirrors | the apply executor | [Folder](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Folder.html) |
| The `sts` folder's STS storage location and upload destination, [`sts_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`sts_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | an STS location on `rapid-local-provider` | the provider bucket, whose policy makes the folder's upload credentials write-only | the apply executor | [STS storage locations](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) |
| The ACLs [`project_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), [`sts_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and, with a [`report_acl`](../reference/schemas.md#project.report_acl) or an [`assignee`](../reference/schemas.md#project.assignee) other than the data manager, [`report_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `3412394` at [`edit_delete`](../reference/schemas.md#acl.edit_delete) on `sts`, at [`view`](../reference/schemas.md#acl.view) on the project and at [`download`](../reference/schemas.md#acl.download) on `intake-reports` | the teams and users that config lists, which exist in Synapse already | the apply executor | [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html), [teams](https://help.synapse.org/synapse-docs/teams) |
| The `submissions` folder's ACL, [`submissions_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `3412394`, the [`assignee`](../reference/schemas.md#project.assignee), with READ, CREATE and UPDATE | the Upload Task's assignee, beside [`project_acl`](../reference/schemas.md#project.project_acl)'s grants | the apply executor, from [`assignee`](../reference/schemas.md#project.assignee), when the assignee is not the data manager | [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html) |
| The [Upload Task](../reference/glossary.md#upload-task), [`upload_task`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `1001`, `upload:example-source-local` | the storage location, the folders, the sidecar schema, the intake executor and its run-as user | the apply executor, with its run's token, under the config task's consent | [CurationTask](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/curation/CurationTask.html) |
| The config task | none locally | the apply executor, whose run applies the project, and the executors it delegates to | the data manager, in Synapse's web UI ([3. Set up the Synapse project](#3-set-up-the-synapse-project)) | [CurationTask](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/curation/CurationTask.html) |
| The executor registrations `rapid-intake` and `cirro-qc-stub` | endpoint `http://localhost:8082/lambda-url/p3bp2rz2zox60sxahbnvhsuyul4itrbf/` and launch URL `http://localhost:8082/lambda-url/uquc2yqeotjbsic8ylbfl6xyrfeo3xvt/` | Invoke's function URL, [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), and the stub's, [`cirroStubUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) | registered in Synapse ([Register the executors](deploy.md#register-the-executors)); locally [`tools/local_stack.py register`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) | [curation task API](https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.CurationTaskController) |
| Each executor's OAuth client | clients `100001` and `100002` | the client's secret, `rapid-local/executor/<executorId>` in Secrets Manager, which only that executor's front door reads | made in Synapse ([Register the executors](deploy.md#register-the-executors)); locally [`tools/local_stack.py setup`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) | [OAuthClient](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/oauth/OAuthClient.html) |

```mermaid
flowchart LR
    subgraph aws["AWS: the stack, by pulumi up"]
        bucket[("Provider bucket<br>rapid-local-provider")]
        owner["owner.txt<br>the data manager"]
        policy["Bucket policy<br>upload sessions write-only"]
        invoke["Invoke function URL<br>invokeUrl"]
        stub["cirro-qc-stub function URL<br>cirroStubUrl"]
        secret["Client secrets<br>rapid-local/executor/*"]
        sm["intake state machine"]
    end
    subgraph synapse["Synapse: the project, by the apply executor"]
        loc["Storage location<br>without STS, protected"]
        stsloc["STS storage location"]
        synstore[("Synapse's own storage<br>location 1")]
        project["Project"]
        sts["sts folder"]
        subm["submissions folder"]
        data["data folder"]
        reports["intake-reports folder"]
        acl["ACLs from config<br>teams and users"]
        subacl["submissions ACL<br>the assignee"]
        task["Upload Task"]
    end
    subgraph registered["Synapse: registered"]
        reg["Executor registrations<br>rapid-intake, cirro-qc-stub"]
        client["OAuth clients"]
    end
    owner --- bucket
    policy --- bucket
    loc -- "on" --> bucket
    stsloc -- "on" --> bucket
    project -- "upload destination" --> loc
    sts -- "upload destination" --> stsloc
    subm -- "upload destination" --> synstore
    reports -- "upload destination" --> synstore
    project --> sts
    project --> subm
    project --> data
    project --> reports
    acl -.-> project
    acl -.-> sts
    subacl -.-> subm
    task -. "assignee" .-> subacl
    task -- "storage location" --> loc
    task -- "folders" --> subm
    task -- "folders" --> data
    task -- "folders" --> reports
    task -- "executor" --> reg
    reg -- "endpointUrl" --> invoke
    reg -- "launchUrl" --> stub
    reg --- client
    client -. "secret" .-> secret
    invoke -- "starts" --> sm
```

## What the provider's contributors then have

The contributors have the project, its [`sts`](../reference/glossary.md#sts-folder), [`submissions`](../reference/glossary.md#submissions-folder), `data` and [`intake-reports`](../reference/glossary.md#intake-reports-folder) folders, and its Upload Task, shared as [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl), [`report_acl`](../reference/schemas.md#project.report_acl) and [`assignee`](../reference/schemas.md#project.assignee) say.
Each contributor needs the `sts` folder's ID and the Upload Task's ID ([Your values](../contribute/index.md#your-values)).
[Before you start](../contribute/index.md#preconditions) lists what each contributor needs, and [Uploading, submitting and reading are separate grants](../how-it-works/access.md#uploading-submitting-and-reading-are-separate-grants) what each grant gives.

## Run it locally

[Running the local stack](local.md) deploys this example's stack on LocalStack, sets up its project in a local Synapse, and sends a batch through it, with one command.
