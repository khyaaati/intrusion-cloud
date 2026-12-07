#!/usr/bin/env bash
# AWS Academy Learner Lab credentials expire with each lab session (~4 h) and IAM users / OIDC
# roles cannot be created, so CI/CD uses the session credentials stored as GitHub Actions secrets.
# After every "Start Lab" (and updating ~/.aws/credentials), run:  scripts/refresh-aws-secrets.sh
set -euo pipefail
REPO=${REPO:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}
PROFILE=${AWS_PROFILE:-default}
get() { aws configure get "$1" --profile "$PROFILE"; }
aws sts get-caller-identity --query Arn --output text >/dev/null  # fail fast if the lab session is over
gh secret set AWS_ACCESS_KEY_ID --repo "$REPO" --body "$(get aws_access_key_id)"
gh secret set AWS_SECRET_ACCESS_KEY --repo "$REPO" --body "$(get aws_secret_access_key)"
gh secret set AWS_SESSION_TOKEN --repo "$REPO" --body "$(get aws_session_token)"
gh variable set AWS_REGION --repo "$REPO" --body "$(get region || echo us-east-1)"
echo "Updated AWS credentials for GitHub Actions in $REPO"
