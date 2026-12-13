# How RAPID intake works

RAPID intake turns a submitted batch into Synapse files without moving the data.
Each provider has its own S3 bucket, connected to its own Synapse project.
A contributor uploads the files to the bucket, then submits the batch's sidecar to the project's [Upload Task](../reference/glossary.md#upload-task).
Synapse invokes the [`rapid-intake`](../reference/glossary.md#executor) executor for the run, and the executor acts for the bucket's [data manager](../reference/glossary.md#data-manager) on that run only.
Its Step Functions run checks the batch, registers each file that passes as a Synapse file pointing at its S3 object, publishes a report to the project and completes the run in Synapse.

## The parts

```mermaid
flowchart LR
    subgraph contributor["Contributor"]
        C["contribute.py"]
    end
    subgraph aws["AWS: one Pulumi stack per environment"]
        B[("Provider bucket")]
        I["Invoke<br>function URL"]
        S["intake state machine<br>Prepare, ResolveStorage,<br>SyncFiles, Finalize"]
        K["The run's token secret"]
        R[("Results bucket")]
        X["Cleanup"]
    end
    subgraph synapse["Synapse"]
        T["Upload Task<br>and its run"]
        P["Provider's project:<br>data, submissions,<br>intake-reports"]
    end
    C -- "files, with STS credentials<br>from the sts folder" --> B
    C -- "sidecar, then the submission" --> T
    T -- "invokes the executor" --> I
    I -- "writes" --> K
    I -- "starts" --> S
    S -- "lists the folder" --> B
    S <--> R
    S -- "as the data manager,<br>with the run's token" --> P
    S -- "progress, outcome" --> T
    S -. "stopped" .-> X
    X -. "deletes" .-> K
```

A provider's files never pass through the executor.
The executor reads the sidecar from Synapse and only the bucket's listing from S3, and tells Synapse where each object is ([The executors' own access](access.md#the-executors-own-access)).

## One stack per environment

A Pulumi program, [`infra/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), deploys every AWS resource of an environment as one stack, named after the environment.
The stack reads [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) and [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and runs with an AWS role, never with a Synapse credential.

| Part of the stack | Holds |
|---|---|
| One bucket per provider | The provider's data, its [bucket policy](access.md#what-the-bucket-allows-an-upload) and its [`owner.txt`](../reference/glossary.md#owner-txt) ([`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py)) |
| The executors | Invoke, the [state machines](run.md) and their functions, Cleanup and the token key ([`Executors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py)) |
| The [results bucket](../reference/glossary.md#results-bucket) | Each run's working files and the batch locks |
| The replica bucket | A copy of every other bucket but the audit bucket, in another region ([`Replication`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py)) |
| The [audit bucket](../reference/glossary.md#audit-bucket) and its trail | CloudTrail's record of every read and write of the objects of the provider buckets, the replica and the results bucket, locked ([The audit trail](observability.md#the-audit-trail)) |
| Alarms and the dashboard | The [alarms](observability.md#alarms), their topic and the [dashboard](observability.md#the-dashboard) |

[Adding a provider](../develop/add-a-provider.md) lists every resource of one stack by kind, and what each one connects to in Synapse.

## AWS and Synapse are set up separately

The Pulumi stack deploys only AWS resources.
Each provider's Synapse project is declared in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) and set up by the apply executor, [`rapid-infra-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_apply/apply.py), acting for the bucket's data manager on one run of the bucket's config task.
The data manager then saves the project's Upload Task with their own credentials ([`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py)).

The order matters.
Synapse checks that a bucket's [`owner.txt`](../reference/glossary.md#owner-txt) lists the user creating a [storage location](../reference/glossary.md#storage-location) on it.
The deploy writes that file at the bucket's root, with the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), so the apply can create the project's storage locations once the deploy is done.
A project that existed before its upload destination was set would store uploads in Synapse's default storage, so projects are never created by hand.

## Where the state lives

Synapse holds the lasting record: the run and its outcome, the registered files, each batch's report and the provenance.
Each run reads the files' current state from Synapse, never from an earlier run's records, so a run's working files can expire.

The [results bucket](../reference/glossary.md#results-bucket) holds:

- **each run's working files** under [`runs/<runId>/`](run.md), which expire after [`SYNC.runs_retention_days`](../reference/schemas.md#sync.runs_retention_days) (365 by default), and
- **the batch locks** under [`locks/`](run.md#one-run-per-batch).

## Limits

A batch that outgrows a resource fails or times out.
Each resource below that config sets is a [`SYNC`](../reference/schemas.md#sync) key ([Changing the configuration](../develop/change-config.md)), and a run of the same sidecar registers only what an earlier run did not ([Sending a batch again](run.md#sending-a-batch-again)).

| Limit | Value | Where it comes from |
|---|---|---|
| One file | 5 TB | S3's limit on one object. |
| One sidecar | 1 MiB | Synapse's limit on a submitted sidecar. |
| One invocation of [Prepare](run.md#prepare), [Sync](run.md#syncfiles) or [Finalize](run.md#finalize) | 15 minutes | Lambda's maximum, which no setting raises. |
| Prepare's, Sync's and Finalize's memory | [`SYNC.prepare_memory_mb`](../reference/schemas.md#sync.prepare_memory_mb) (2048), [`sync_memory_mb`](../reference/schemas.md#sync.sync_memory_mb) (1024), [`finalize_memory_mb`](../reference/schemas.md#sync.finalize_memory_mb) (2048) | Config, 128 to 10,240 MB. Prepare holds the whole sidecar, Finalize the whole report, and Sync one [Map batch](../reference/glossary.md#map-batch). |
| One run | [`SYNC.run_timeout_hours`](../reference/schemas.md#sync.run_timeout_hours) (24) | Config, at most 71, within the 72 hours the run's access token lasts. The [state machine](run.md) times the run out. |
| Throughput | [`SYNC.max_concurrency`](../reference/schemas.md#sync.max_concurrency) (20) Sync invocations at once, across every run | Config: Sync's reserved concurrency, so that runs at the same time share it, and a throttled Map batch waits for a slot. Synapse's request rate is the real limit. |
| Runs starting at once | 5 invocations of Invoke | Its reserved concurrency, so that requests to its public URL cannot take the account's. Synapse tries a throttled invocation again later. |
| Message recipients | 50 distinct team or user IDs per project | Synapse's limit per message, a team counting as one. Config validation enforces it. |
| Messages | 10 a minute from one sender | Synapse's limit. A throttled message is retried for up to 2 minutes, then the run is [`FAILED`](../reference/schemas.md#outcome.failed), with its report already stored. |
| [Upload credentials](../reference/glossary.md#upload-credentials) | 12 hours | Synapse's STS credentials. |

## In this section

- [A run, step by step](run.md): one run through its stages, what every run guarantees, and what sending a batch again changes.
- [Storage and access](access.md): who can upload, submit and read, what the bucket refuses, and what the executors may do.
- [What Synapse gets](synapse.md): the files, annotations, report, message, provenance and run outcome that a run writes.
- [Observability](observability.md): the logs, metrics, traces and alarms, and what they keep out.
