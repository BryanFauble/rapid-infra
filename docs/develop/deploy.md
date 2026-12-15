# Deploying

CI deploys `dev` and `prod`, each from its own branch to its own AWS account, with [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/), once the repository's deploy is switched on ([Switch on CI's deploy](#switch-on-cis-deploy)).
This page takes a change to an environment, prepares an account, registers the executors, deploys an environment from a laptop, and adds an environment.
[Adding a provider](add-a-provider.md) shows what one deploy makes for a provider.

## Environments

Each environment is one of [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py), with its own AWS account, its own [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), its own [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) and its own Pulumi stack, named after it.

| Environment | Branch | Deployed by |
|---|---|---|
| `dev` | `dev` | [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml), on every push, while [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is `true` |
| `prod` | `prod` | [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml), on every push, while [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is `true` |
| `sandbox`, `poc` | none | [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) from a laptop ([Deploy from a laptop](#deploy-from-a-laptop)), never by CI |
| `local` | none | [`tools/local_stack.py up`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py), on LocalStack ([Running the local stack](local.md)) |

Every stack keeps its state in the account's `rapid-<env>-pulumi-state-<account>` bucket: the AWS half under `/aws`, and the apply executor's Synapse stacks under `/synapse`.

## What each deploy runs { #what-each-deploy-runs }

CI and a laptop deploy an environment with the same script, [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh):

1. It deploys [`infra/state.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml), the CloudFormation stack `rapid-<env>-pulumi-state`: the state bucket and `alias/rapid-<env>-pulumi`, the key of both halves' Pulumi secrets.
   Both are kept when the stack is deleted, since a new key could not read the stacks' secrets.
   When `state.yaml` is unchanged, the deploy leaves the stack as it is.
2. It keeps `aws/spans` 365 days while X-Ray Transaction Search sends spans there, and warns when it is off ([A setting of the whole account](../how-it-works/observability.md#a-setting-of-the-whole-account)).
3. It runs [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) on the stack named after the environment, and makes the stack on the first deploy.
   The apply executor finds the key by its alias, so no key ARN is in config.

## Ship a change

1. Branch from `dev`, and open a pull request into `dev`.

    **Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the pre-commit hooks and the tests ([`test.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/test.yaml)), which load every environment's config and test the Pulumi program with Pulumi's mocks.

2. Merge the pull request.

    **Result:** [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) runs the same checks, then [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml), which logs in to the stack's state, runs `pulumi up --stack dev`, then starts each bucket's apply run. While [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is not `true`, it runs only the checks.

3. Open a pull request from `dev` into `prod`, and merge it.

    **Result:** [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml) runs the checks, then deploys to the prod account.

- **One deploy at a time.** One environment deploys one change at a time: a second push waits for the deploy in progress.
- **No Synapse credential.** CI holds only the environment's AWS role.
  After `pulumi up`, it invokes the stack's [`startApplyFunction`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), [`start_apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py), with the `externalReference` `<repository>@<commit> by <actor>` ([`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml)).
  The function reads the [`rapid-infra-apply`](../reference/glossary.md#executor) client's secret and asks Synapse to start a run of each bucket's config task as that client.
  Synapse runs it as the bucket's data manager, only while their consent to the config task is live ([Set up the Synapse project](add-a-provider.md#3-set-up-the-synapse-project)).
  A bucket that Synapse refuses fails the step, which prints each refused bucket and Synapse's reason.
  A stack without `rapid-infra-apply` in [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) has no such function, and the step starts nothing.

## Switch on CI's deploy { #switch-on-cis-deploy }

[`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) deploys nothing until the repository variable `PULUMI_DEPLOY_ENABLED` is `true` ([GitHub's variables](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-variables)).
Set it once `dev`'s and `prod`'s accounts are prepared ([Prepare a new account](#prepare-a-new-account)).
The first deploy makes the environment's state bucket, key and stack ([What each deploy runs](#what-each-deploy-runs)).
A stack secret, such as `alarmEmail`, is in the stack's settings, `infra/Pulumi.<env>.yaml`, which CI reads only when it is committed.

## Prepare a new account

1. Create a GitHub OpenID Connect (OIDC) deploy role in the account, and name it as the `role-to-assume` of the environment's deploy workflow, such as [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml).
   Besides what the stack's other resources need, the role needs:
    - CloudFormation's change set actions on the stack `rapid-<env>-pulumi-state`, and what its bucket and key need;
    - `xray:GetTraceSegmentDestination`, and `logs:PutRetentionPolicy` on `aws/spans`;
    - `lambda:InvokeFunction` on `rapid-<env>-start-apply`, which CI invokes after each deploy ([Ship a change](#ship-a-change));
    - what [the audit trail](#the-audit-trail) needs.
2. Create a GitHub environment named after the environment, whose OIDC subject the role trusts.
3. Set [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) in the environment's config, or the stack's secret `alarmEmail` with `pulumi config set --secret alarmEmail <address>`, which keeps the address out of the public repository.
4. After the first deploy, confirm the subscription email that SNS sends to the address.

    **Result:** SNS delivers alarms to the address. Before the confirmation, SNS delivers none.

## The audit trail

Each stack with a provider bucket, but a local one, since LocalStack's free edition has no CloudTrail, makes the audit bucket and its trail ([The audit trail](../how-it-works/observability.md#the-audit-trail)).
The role that deploys the stack needs, besides what its other resources need:

- **on the trail**, `cloudtrail:CreateTrail`, `cloudtrail:UpdateTrail`, `cloudtrail:PutEventSelectors`, `cloudtrail:StartLogging`, `cloudtrail:AddTags` and `cloudtrail:GetTrailStatus`, with `cloudtrail:DescribeTrails`, `cloudtrail:GetEventSelectors` and `cloudtrail:ListTags` for Pulumi's reads;
- **on the audit bucket**, `s3:PutBucketObjectLockConfiguration` and `s3:GetBucketObjectLockConfiguration`, which also let S3 make the bucket with Object Lock on.

The bucket's policy denies the deploy role, like every other principal, any write of a log file and any change to a log file's retention.

> **Warning.** In [`COMPLIANCE`](../reference/schemas.md#audit.object_lock_mode.compliance) mode, no one, the account's root user included, can delete a log file or shorten its retention until the retention ends: 7 years in `prod`.
> Every environment keeps [`GOVERNANCE`](../reference/schemas.md#audit.object_lock_mode.governance).
> Whether `prod` switches to `COMPLIANCE` is Milen's and IT's decision, not a config change to make in passing.
> Whether the data events also go to log-central (IT-5276) is IT's.

## Register the executors { #register-the-executors }

Each executor that an environment runs has, in Synapse, an OAuth client with its exchange policy, which alone holds the scopes of the runs' tokens, and a registration that names where Synapse invokes it.

1. Create the executor's [OAuth client](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/oauth/OAuthClient.html) in Synapse, and have it verified.
2. Put its client ID in the environment's [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors), under its `executorId`, and deploy.
3. Put its client secret in Secrets Manager as `rapid-<env>/executor/<executorId>`, by hand: it is never in config.
4. Have ACT write the client's exchange policy, `PUT /auth/v1/oauth2/client/<client ID>/exchangePolicy`, before the registration.
   Synapse registers no executor, invokes no run and exchanges no token for a client without one.
   A `PUT` that replaces a policy carries the policy's current `etag`, which `GET` on the same path returns.
   When Synapse's exchange policies first reach a Synapse stack, ACT writes one for every executor already registered there, or each run of that executor needs attention.

    | Client of | `maxScopes` | `subjectTokenLifetimeSeconds` | `accessTokenLifetimeSeconds` | `allowRefresh` | `maxDelegationLifetimeSeconds` | `allowExecutionConsent` |
    |---|---|---|---|---|---|---|
    | [`rapid-intake`](../reference/glossary.md#executor) | `view`, `download`, `modify` | 300 | 86400 | `false` | 86400 | `true` |
    | [`rapid-infra-apply`](../reference/glossary.md#executor) | `view`, `modify` | 300 | 3600 | `false` | 3600 | `true` |
    | [`cirro-qc-stub`](../reference/glossary.md#executor) | `view`, `modify` | 300 | 3600 | `false` | 3600 | `true` |

    - **Why 24 hours for `rapid-intake`.** Nothing refreshes a run's access token, so it must last the run: [`SYNC.run_timeout_hours`](../reference/schemas.md#sync.run_timeout_hours), 24 hours.
      A longer run timeout needs a longer `accessTokenLifetimeSeconds` too.
      An apply run, at most 20 minutes, and a stub run, one invocation, need an hour at most.
    - **Why no refresh.** No executor refreshes a token, so a refresh token in the run's secret would only be one more token to leak.
    - **Why `view` and `modify`.** Reading a run, reporting its progress and completing it take `view` and `modify`, so every client's `maxScopes` holds both, though the stub reads no file.
    - **Why the policy holds the scopes.** A registration has none: a run's subject token, and the data manager's consent, take the client's `maxScopes`, so changing them asks the data manager to consent again.

5. Register the executor in Synapse, at the stack output of its front door:

    | Executor | Registered at |
    |---|---|
    | [`rapid-intake`](../reference/glossary.md#executor) | `endpointUrl`: the stack output [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |
    | [`rapid-infra-apply`](../reference/glossary.md#executor) | `endpointUrl`: the stack output [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |
    | [`cirro-qc-stub`](../reference/glossary.md#executor) | `launchUrl`: the stack output [`cirroStubUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |

6. Optionally, have ACT set each registration's `traceUrlTemplate` to the run's trace in CloudWatch, `https://<region>.console.aws.amazon.com/cloudwatch/home?region=<region>#xray:traces/{xrayTraceId}`, so that Synapse links each run to its trace ([One trace per run](../how-it-works/observability.md#one-trace-per-run)).
   That the console opens a trace that X-Ray took in over OTLP at that address is still to be checked in a real account.

The apply executor is an image, which the stack builds when `rapid-infra-apply` is in [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors).
Its synapseformation is one commit, [`SYNAPSEFORMATION`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), which `pulumi up` builds into a wheel with `git` and `pip`.

**Example:** the local stack's [`tools/local_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) makes both clients and their secrets in `setup`, then, as the local ACT member, writes both clients' exchange policies ([`EXCHANGE_POLICIES`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py)) and registers both executors:

```console
$ python tools/local_stack.py register
registered rapid-intake
registered cirro-qc-stub
```

The registrations' endpoints are the local Synapse's routes to LocalStack's function URLs: `http://localhost:8082/lambda-url/p3bp2rz2zox60sxahbnvhsuyul4itrbf/`, the `endpointUrl` of `rapid-intake`, and `http://localhost:8082/lambda-url/uquc2yqeotjbsic8ylbfl6xyrfeo3xvt/`, the `launchUrl` of `cirro-qc-stub`.

## Deploy from a laptop { #deploy-from-a-laptop }

[`config/aws/sandbox.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) and [`config/aws/poc.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) describe environments that CI never deploys.
Each one's [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) pins it to one account, so credentials for any other account fail the deploy.
The deploy needs [Docker](https://docs.docker.com/get-started/get-docker/), which builds the Lambda bundles, and the [Pulumi CLI](https://www.pulumi.com/docs/iac/download-install/).

1. Make the program's environment:

    ```console
    uv venv --python 3.13 infra/.venv && uv pip install --python infra/.venv -r requirements.txt pip
    ```

2. For `poc`, fill in the placeholder IDs of `config/aws/poc.yaml` and `config/synapse/poc.yaml` in your working copy, and never commit them: the public repository holds none of the real ones.
3. Deploy with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) ([What each deploy runs](#what-each-deploy-runs)):

    ```console
    AWS_PROFILE=<profile> infra/deploy.sh <env>
    ```

4. [Register the executors](#register-the-executors), then, once each bucket's data manager has saved its config task, start the apply runs with [`start-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py), as [Set up the Synapse project](add-a-provider.md#3-set-up-the-synapse-project) says.

## Check that no token is left

After runs, [`tools/check_no_token.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/check_no_token.py) scans the executions' histories, inputs and outputs, every log group, the spans, the run records and the Synapse half's Pulumi state for anything shaped like a token, and counts the run secrets left.
It also looks for your own token's value, from `SYNAPSE_AUTH_TOKEN` or `~/.synapseConfig`, which it compares only on your machine.

```console
AWS_PROFILE=<profile> python tools/check_no_token.py --env <env>
```

**Result:** every count is 0, and the command exits 0.
It exits 1 when a count is not 0, and 2 when no execution started in the window it checks, the last 24 hours unless `--hours` says otherwise.

**Example:** the local stack, after every run of the day:

```console
$ SYNAPSE_AUTH_TOKEN=<redacted> python tools/check_no_token.py --env local
   0  apply executions (0): history, input, output
   0  intake executions (5): history, input, output
   0  /aws/lambda/rapid-local-cirro-qc-stub (19 events)
   0  /aws/lambda/rapid-local-cleanup (24 events)
   0  /aws/lambda/rapid-local-finalize (92 events)
   0  /aws/lambda/rapid-local-invoke (24 events)
   0  /aws/lambda/rapid-local-prepare (64 events)
   0  /aws/lambda/rapid-local-resolve-storage (25 events)
   0  /aws/lambda/rapid-local-sync (202 events)
   0  /aws/lambda/customWidget-rapid-local-explorer (0 events)
   0  /aws/vendedlogs/states/rapid-local-apply (0 events)
   0  /aws/vendedlogs/states/rapid-local-intake (155 events)
   0  aws/spans (0 events)
   0  s3://rapid-local-results-000000000000/runs/ (15 objects)
   0  s3://rapid-local-pulumi-state-000000000000/synapse/ (0 objects)
   0  run secrets left
```

## Add an environment

To add a `stage` environment, for a `dev` → `stage` → `prod` flow:

1. [Prepare the stage account](#prepare-a-new-account).
2. Add `config/aws/stage.yaml`, with [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entries of its own. Bucket names are unique across S3, so each bucket gets a new name.
3. Add `config/synapse/stage.yaml`, with a project for each bucket.
4. Add `"stage"` to [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py) in [`src/utils.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py).
5. Add `.github/workflows/deploy-stage.yaml`, a copy of [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) that names `stage` and the stage account's role, and a `stage` branch.
6. [Register the executors](#register-the-executors) for the stage stack.
7. Promote each change `dev` → `stage` → `prod`.
