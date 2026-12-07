#!/usr/bin/env bash
# Delete the billable resources created by bootstrap.sh (keeps nothing running in the lab account).
# Usage: infra/teardown.sh [--all]   (--all also deletes data: tables, bucket, ECR images, secrets, topic)
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

log "ECS Express services"
for svc in "$FRONTEND_SERVICE" "$BACKEND_SERVICE"; do
  arn=$(express_service_arn "$svc")
  [[ -n $arn ]] && aws ecs delete-express-gateway-service --service-arn "$arn" >/dev/null && echo "  deleted $svc"
done
log "IoT rule"
aws iot delete-topic-rule --rule-name "$IOT_RULE" 2>/dev/null && echo "  deleted $IOT_RULE" || true
for d in $(aws iot list-topic-rule-destinations --query 'destinationSummaries[].arn' --output text); do
  aws iot update-topic-rule-destination --arn "$d" --status DISABLED 2>/dev/null || true
  aws iot delete-topic-rule-destination --arn "$d" 2>/dev/null || true
done

if [[ ${1:-} == --all ]]; then
  log "Data (tables, bucket, images, secrets, topic)"
  aws dynamodb delete-table --table-name "$EVENTS_TABLE" >/dev/null 2>&1 || true
  aws dynamodb delete-table --table-name "$ALERT_STATE_TABLE" >/dev/null 2>&1 || true
  aws s3 rb "s3://$SNAPSHOT_BUCKET" --force 2>/dev/null || true
  for repo in "$ECR_BACKEND" "$ECR_FRONTEND"; do aws ecr delete-repository --repository-name "$repo" --force >/dev/null 2>&1 || true; done
  for n in device-token ingest-token admin-token; do aws ssm delete-parameter --name "$SSM_PREFIX/$n" 2>/dev/null || true; done
  aws sns delete-topic --topic-arn "arn:aws:sns:$AWS_REGION:$ACCOUNT_ID:$SNS_TOPIC" 2>/dev/null || true
fi
echo "done"
