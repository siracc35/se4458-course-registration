#!/usr/bin/env bash
# Deploys the whole application. Intended for AWS CloudShell (no Docker or local build needed).
# Usage: bash scripts/deploy.sh [ParameterName=value ...]
#   e.g. bash scripts/deploy.sh ScheduleState=DISABLED NotificationEmail=someone@example.com
set -euo pipefail
cd "$(dirname "$0")/.."

STACK_NAME="${STACK_NAME:-course-registration}"
REGION="${REGION:-eu-north-1}"

command -v sam >/dev/null || { echo "AWS SAM CLI not found (it is preinstalled in AWS CloudShell)." >&2; exit 1; }

args=(--template-file template.yaml --stack-name "$STACK_NAME" --region "$REGION"
      --resolve-s3 --capabilities CAPABILITY_IAM
      --no-confirm-changeset --no-fail-on-empty-changeset)
if [ "$#" -gt 0 ]; then
  args+=(--parameter-overrides "$@")
fi

sam deploy "${args[@]}"

echo
aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" \
  --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output table
echo
echo "Deployment complete. Load the demonstration data next:"
echo "    python3 scripts/seed.py --reset --region $REGION"
