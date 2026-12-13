# Changing the configuration

Change a setting of the stack or of a Synapse project in a pull request, whose checks test the change.
[Configuration and records](../reference/schemas.md) lists every key with its default.

| Directory | Configures | Read by |
|---|---|---|
| [`config/aws/`](../reference/schemas.md#awsconfig) | the Pulumi stack | `pulumi up`, and [`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py) for each bucket's values |
| [`config/synapse/`](../reference/schemas.md#synapsetemplate) | each bucket's Synapse project | `pulumi up`, which gives the apply executor each project's template and the intake executor each project's [`notify`](../reference/schemas.md#project.notify) lists, and [`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py) for the Upload Task |

## Change an AWS setting

The program loads [`config/aws/base.yaml`](../reference/schemas.md#awsconfig), then deep-merges [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) over it.
The environment's file wins.
Nested mappings merge key by key, and a list or a scalar from the environment's file is taken whole.

=== "Every environment"

    Edit the key in [`config/aws/base.yaml`](../reference/schemas.md#awsconfig).

=== "One environment"

    Add only that key to the environment's file:

    ```yaml
    # config/aws/prod.yaml
    SYNC:
      finalize_memory_mb: 4096
    ```

Open a pull request with the change.

**Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the tests, which load every environment's config and stop at the key that fails a check ([What the checks catch](#what-the-checks-catch)).
Merging the change deploys it ([Ship a change](deploy.md#ship-a-change)).

A stage's memory, the Map's size and a run's timing are [`SYNC`](../reference/schemas.md#sync) keys.
[Limits](../how-it-works/index.md#limits) says which limit each key raises.
[`files_per_batch`](../reference/schemas.md#sync.files_per_batch) and [`max_concurrency`](../reference/schemas.md#sync.max_concurrency) share Synapse's request rate, so measure a large batch in the [sandbox](deploy.md#deploy-from-a-laptop) before raising either.

## Change a project's Synapse setup

Edit the project in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and open a pull request with the change, as for an AWS setting.
Once it is merged and deployed, the change reaches Synapse in one of three ways:

| Keys | Reach Synapse | With |
|---|---|---|
| [`name`](../reference/schemas.md#project.name), [`sts_folder`](../reference/schemas.md#project.sts_folder), [`submissions_folder`](../reference/schemas.md#project.submissions_folder), [`assignee`](../reference/schemas.md#project.assignee)'s access to the submissions folder, [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) | at the next apply | `python tools/data_manager.py --env <env> --bucket <bucket_name> apply`, as the bucket's data manager ([Set up the Synapse project](add-a-provider.md#3-set-up-the-synapse-project)) |
| [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id), [`assignee`](../reference/schemas.md#project.assignee) and [`next_task_template`](../reference/schemas.md#project.next_task_template) | when the Upload Task is saved again | `python tools/data_manager.py --env <env> --bucket <bucket_name> upload-task`, as the bucket's data manager ([Save the Upload Task](add-a-provider.md#4-save-the-upload-task)) |
| [`notify`](../reference/schemas.md#project.notify) | at the deploy itself | the intake state machine's definition, which every run reads |

**Result:** after the apply, the project's and its folders' sharing settings match the file exactly, and every principal the file does not list is removed ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

!!! warning "Renaming a project makes a new one"
    Project names are global in Synapse, so a new [`name`](../reference/schemas.md#project.name) makes the apply create a new project.
    Rename the project in Synapse first.

## What the checks catch { #what-the-checks-catch }

The program, and the tests that load every environment's config, validate the merged AWS config and the Synapse template against their [schemas](../reference/schemas.md).
Each check that fails stops with the place of the error, such as `BUCKETS[0].bucket_name`.

- A key that its object's schema does not have, or a value that the key's schema does not allow.
- Two buckets with one [`bucket_name`](../reference/schemas.md#bucket.bucket_name).
- A [`source_id`](../reference/schemas.md#bucket.source_id) or [`contributor_id`](../reference/schemas.md#bucket.contributor_id) that does not match the pinned RDDC sidecar schema's pattern.
- Two projects with one [`name`](../reference/schemas.md#project.name) or one [`bucket`](../reference/schemas.md#project.bucket), a bucket with no project, and a [`$ref`](../reference/schemas.md#project.bucket) that names no bucket.
- An ID listed as a team in one place of a project and as a user in another, and Synapse's public groups in any ACL ([Principals](../reference/schemas.md#principals)).
- An ID under two levels of one [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) or [`report_acl`](../reference/schemas.md#project.report_acl), and the bucket's data manager in any of them, who administers the project already.
- [`notify`](../reference/schemas.md#project.notify) lists that hold more than 50 distinct IDs together.
