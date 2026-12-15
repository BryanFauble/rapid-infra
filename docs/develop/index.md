# Develop

rapid-infra is a [Pulumi](https://www.pulumi.com/docs/iac/) program in Python, configured by two YAML files per environment.
Each change to them is a pull request:

1. The pull request's checks load every environment's config and test the program with Pulumi's mocks.
2. Merging it runs [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) for the environment, which deploys the provider buckets and the executors.
3. CI then invokes [`start-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py), which starts a run of each bucket's config task, saved in Synapse by the bucket's data manager as their consent. The run applies the bucket's Synapse project and its Upload Task as the data manager.

| To | Read |
|---|---|
| give a new provider a bucket and a Synapse project, and see every resource and connection that makes | [Adding a provider](add-a-provider.md) |
| change a setting of the stack or of a Synapse project | [Changing the configuration](change-config.md) |
| take a change from a pull request to an environment, or prepare an account | [Deploying](deploy.md) |
| run the executors on your machine, against a local Synapse | [Running the local stack](local.md) |

[How it works](../how-it-works/index.md) explains the mechanism behind each part.
[Configuration and records](../reference/schemas.md) lists every key.
