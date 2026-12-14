#!/usr/bin/env bash
# Deploys one environment, as CI does (.github/workflows/aws-deploy.yaml) and a laptop does
# (docs/develop/deploy.md):
#   AWS_PROFILE=<profile> infra/deploy.sh <env> [pulumi up options]
# 1. infra/state.yaml's CloudFormation stack, rapid-<env>-pulumi-state: the state bucket and the
#    key of the Pulumi secrets. When state.yaml is unchanged, the stack is left as it is.
# 2. 365-day retention on aws/spans, the account's OpenTelemetry spans (Vanta: "Server logs
#    retained for 365 days"), while X-Ray Transaction Search sends spans there
# 3. pulumi up of the stack named after the environment, made on the first deploy. The backend is
#    this process's PULUMI_BACKEND_URL, so the machine's `pulumi login` stays as it is.
set -euo pipefail
env_name=${1:?usage: infra/deploy.sh <env> [pulumi up options]}
shift
cd "$(dirname "$0")"
export AWS_REGION=${AWS_REGION:-us-east-1}
region=$AWS_REGION
account=$(aws sts get-caller-identity --query Account --output text)
prefix=rapid-${env_name}

aws cloudformation deploy --region "$region" --stack-name "${prefix}-pulumi-state" \
  --template-file state.yaml --parameter-overrides "Environment=${env_name}" \
  --no-fail-on-empty-changeset

destination=$(aws xray get-trace-segment-destination --region "$region" --query Destination --output text)
if [ "$destination" = CloudWatchLogs ]; then
  aws logs put-retention-policy --region "$region" --log-group-name aws/spans --retention-in-days 365
else
  echo "warning: X-Ray Transaction Search is off ($destination): no spans reach aws/spans" >&2
fi

export PULUMI_BACKEND_URL="s3://${prefix}-pulumi-state-${account}/aws"
pulumi stack select --create "$env_name" \
  --secrets-provider "awskms://alias/${prefix}-pulumi?region=${region}"
pulumi up --stack "$env_name" "$@"
