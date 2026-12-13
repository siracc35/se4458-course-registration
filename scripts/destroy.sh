#!/usr/bin/env bash
# Removes everything deploy.sh created: bucket contents, the stack and the Lambda log groups.
# Usage: bash scripts/destroy.sh [--yes]
set -euo pipefail

STACK_NAME="${STACK_NAME:-course-registration}"
REGION="${REGION:-eu-north-1}"

if [ "${1:-}" != "--yes" ]; then
  read -r -p "Delete stack '$STACK_NAME' in $REGION and all of its data? [y/N] " answer
  [[ "$answer" == [yY] ]] || { echo "Aborted."; exit 1; }
fi

output() {
  aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

buckets=("$(output IncomingBucketName)" "$(output ReportsBucketName)")
functions="$(aws cloudformation list-stack-resources --stack-name "$STACK_NAME" --region "$REGION" \
  --query "StackResourceSummaries[?ResourceType=='AWS::Lambda::Function'].PhysicalResourceId" --output text)"

empty_buckets() {
  for bucket in "${buckets[@]}"; do
    if [ -n "$bucket" ] && [ "$bucket" != "None" ] && aws s3api head-bucket --bucket "$bucket" 2>/dev/null; then
      aws s3 rm "s3://$bucket" --recursive --region "$REGION"
    fi
  done
}

delete_stack() {
  empty_buckets
  aws cloudformation delete-stack --stack-name "$STACK_NAME" --region "$REGION"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK_NAME" --region "$REGION"
}

# A report may be written between emptying and deleting a bucket, so try twice.
delete_stack || delete_stack

for name in $functions; do
  aws logs delete-log-group --log-group-name "/aws/lambda/$name" --region "$REGION" 2>/dev/null || true
done

echo "Stack '$STACK_NAME' deleted."
echo "The SAM deployment bucket (stack aws-sam-cli-managed-default) is shared and was left in place."
