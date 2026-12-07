#!/usr/bin/env bash
# One-time (idempotent) creation of all AWS resources for the intrusion detection system.
#
#   Azure equivalent of each step in brackets.
#   1. ECR repositories                        [Azure Container Registry]
#   2. DynamoDB tables                          [Cosmos DB]
#   3. S3 bucket for snapshots                  [Blob Storage]
#   4. SNS topic + email subscription           [Communication Services Email / Logic App]
#   5. SSM SecureString secrets                 [Key Vault]
#   6. Build + push the first images            [az acr build]
#   7. ECS Express Mode services (backend, UI)  [Azure Container Apps]
#   8. AWS IoT topic rule -> backend HTTPS      [IoT Hub message routing]
#
# Usage: infra/bootstrap.sh <alert-email>
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh
ALERT_EMAIL=${1:?usage: bootstrap.sh <alert-email>}

# ---------------------------------------------------------------------------------------------
log "1/8 ECR repositories"
for repo in "$ECR_BACKEND" "$ECR_FRONTEND"; do
  aws ecr describe-repositories --repository-names "$repo" >/dev/null 2>&1 ||
    aws ecr create-repository --repository-name "$repo" \
      --image-scanning-configuration scanOnPush=true --image-tag-mutability MUTABLE >/dev/null
  aws ecr put-lifecycle-policy --repository-name "$repo" --lifecycle-policy-text \
    '{"rules":[{"rulePriority":1,"description":"keep last 10 images","selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":10},"action":{"type":"expire"}}]}' >/dev/null
  echo "  $ECR_HOST/$repo"
done

# ---------------------------------------------------------------------------------------------
log "2/8 DynamoDB tables"
if ! aws dynamodb describe-table --table-name "$EVENTS_TABLE" >/dev/null 2>&1; then
  aws dynamodb create-table --table-name "$EVENTS_TABLE" --billing-mode PAY_PER_REQUEST \
    --attribute-definitions AttributeName=device_id,AttributeType=S AttributeName=event_id,AttributeType=S \
    --key-schema AttributeName=device_id,KeyType=HASH AttributeName=event_id,KeyType=RANGE >/dev/null
fi
if ! aws dynamodb describe-table --table-name "$ALERT_STATE_TABLE" >/dev/null 2>&1; then
  aws dynamodb create-table --table-name "$ALERT_STATE_TABLE" --billing-mode PAY_PER_REQUEST \
    --attribute-definitions AttributeName=pk,AttributeType=S \
    --key-schema AttributeName=pk,KeyType=HASH >/dev/null
fi
aws dynamodb wait table-exists --table-name "$EVENTS_TABLE"
aws dynamodb wait table-exists --table-name "$ALERT_STATE_TABLE"
echo "  $EVENTS_TABLE, $ALERT_STATE_TABLE"

# ---------------------------------------------------------------------------------------------
log "3/8 S3 snapshot bucket"
if ! aws s3api head-bucket --bucket "$SNAPSHOT_BUCKET" 2>/dev/null; then
  if [[ $AWS_REGION == us-east-1 ]]; then
    aws s3api create-bucket --bucket "$SNAPSHOT_BUCKET" >/dev/null
  else
    aws s3api create-bucket --bucket "$SNAPSHOT_BUCKET" \
      --create-bucket-configuration LocationConstraint="$AWS_REGION" >/dev/null
  fi
fi
aws s3api put-public-access-block --bucket "$SNAPSHOT_BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-lifecycle-configuration --bucket "$SNAPSHOT_BUCKET" --lifecycle-configuration \
  '{"Rules":[{"ID":"expire-snapshots","Status":"Enabled","Filter":{"Prefix":"snapshots/"},"Expiration":{"Days":30}}]}'
echo "  s3://$SNAPSHOT_BUCKET (private, 30-day expiry)"

# ---------------------------------------------------------------------------------------------
log "4/8 SNS alert topic"
TOPIC_ARN=$(aws sns create-topic --name "$SNS_TOPIC" --query TopicArn --output text)
if ! aws sns list-subscriptions-by-topic --topic-arn "$TOPIC_ARN" \
  --query "Subscriptions[?Endpoint=='$ALERT_EMAIL'] | [0].Endpoint" --output text | grep -q "@"; then
  aws sns subscribe --topic-arn "$TOPIC_ARN" --protocol email --notification-endpoint "$ALERT_EMAIL" >/dev/null
  echo "  subscription created: CONFIRM IT from the email AWS just sent to $ALERT_EMAIL"
fi
echo "  $TOPIC_ARN"

# ---------------------------------------------------------------------------------------------
log "5/8 Secrets (SSM Parameter Store SecureString)"
for name in device-token ingest-token admin-token; do
  if ! aws ssm get-parameter --name "$SSM_PREFIX/$name" >/dev/null 2>&1; then
    aws ssm put-parameter --name "$SSM_PREFIX/$name" --type SecureString \
      --value "$(openssl rand -hex 24)" >/dev/null
  fi
  echo "  $SSM_PREFIX/$name"
done
param() { aws ssm get-parameter --name "$SSM_PREFIX/$1" --with-decryption --query Parameter.Value --output text; }
param_arn() { echo "arn:aws:ssm:${AWS_REGION}:${ACCOUNT_ID}:parameter${SSM_PREFIX}/$1"; }

# ---------------------------------------------------------------------------------------------
log "6/8 Build and push initial images (linux/arm64)"
aws ecr get-login-password | docker login --username AWS --password-stdin "$ECR_HOST" >/dev/null
for svc in backend frontend; do
  repo=$([[ $svc == backend ]] && echo "$ECR_BACKEND" || echo "$ECR_FRONTEND")
  if [[ ${SKIP_BUILD:-0} != 1 ]] || ! aws ecr describe-images --repository-name "$repo" --image-ids imageTag=latest >/dev/null 2>&1; then
    docker build --platform linux/arm64 -t "$ECR_HOST/$repo:latest" "../$svc"
    docker push -q "$ECR_HOST/$repo:latest"
  fi
done

# ---------------------------------------------------------------------------------------------
log "7/8 ECS Express Mode services"
# A fresh account has no ECS service-linked role yet; create it (and the cluster) up front, then give
# IAM a moment to propagate, otherwise CreateExpressGatewayService fails with "Unable to assume the
# service linked role".
if ! aws iam get-role --role-name AWSServiceRoleForECS >/dev/null 2>&1; then
  aws iam create-service-linked-role --aws-service-name ecs.amazonaws.com >/dev/null
  sleep 20
fi
aws ecs create-cluster --cluster-name "$CLUSTER" >/dev/null
for g in "/ecs/$BACKEND_SERVICE" "/ecs/$FRONTEND_SERVICE"; do
  aws logs create-log-group --log-group-name "$g" 2>/dev/null || true
  aws logs put-retention-policy --log-group-name "$g" --retention-in-days 14
done

backend_container() {  # $1 = public app URL (frontend) or empty
  python3 - "$1" <<PY
import json, sys
app = sys.argv[1]
env = {
  "AWS_REGION": "$AWS_REGION", "EVENTS_TABLE": "$EVENTS_TABLE", "ALERT_STATE_TABLE": "$ALERT_STATE_TABLE",
  "SNAPSHOT_BUCKET": "$SNAPSHOT_BUCKET", "SNS_TOPIC_ARN": "$TOPIC_ARN", "DEVICE_IDS": "$DEVICE_ID",
  "PUBLIC_APP_URL": app, "CORS_ORIGINS": app or "*", "DEFAULT_COOLDOWN_S": "60",
}
secrets = {"DEVICE_TOKEN": "device-token", "INGEST_TOKEN": "ingest-token", "ADMIN_TOKEN": "admin-token"}
print(json.dumps({
  "image": "$ECR_HOST/$ECR_BACKEND:latest",
  "containerPort": 8000,
  "awsLogsConfiguration": {"logGroup": "/ecs/$BACKEND_SERVICE", "logStreamPrefix": "backend"},
  "environment": [{"name": k, "value": v} for k, v in env.items()],
  "secrets": [{"name": k, "valueFrom": "arn:aws:ssm:$AWS_REGION:$ACCOUNT_ID:parameter$SSM_PREFIX/" + v}
              for k, v in secrets.items()],
}))
PY
}

wait_endpoint() {  # $1 = service arn
  local ep=""
  for _ in $(seq 1 60); do
    ep=$(express_endpoint "$1")
    [[ -n $ep ]] && break
    sleep 10
  done
  echo "$ep"
}

BACKEND_ARN=$(express_service_arn "$BACKEND_SERVICE")
if [[ -z $BACKEND_ARN ]]; then
  BACKEND_ARN=$(aws ecs create-express-gateway-service \
    --service-name "$BACKEND_SERVICE" --cluster "$CLUSTER" \
    --infrastructure-role-arn "$LAB_ROLE_ARN" --execution-role-arn "$LAB_ROLE_ARN" --task-role-arn "$LAB_ROLE_ARN" \
    --primary-container "$(backend_container "")" \
    --health-check-path /api/health --cpu 512 --memory 1024 --cpu-architecture "$CPU_ARCH" \
    --scaling-target minTaskCount=1,maxTaskCount=1,autoScalingMetric=AVERAGE_CPU,autoScalingTargetValue=70 \
    --query 'service.serviceArn' --output text)
fi
BACKEND_URL=$(wait_endpoint "$BACKEND_ARN")
echo "  backend:  $BACKEND_URL"

FRONTEND_ARN=$(express_service_arn "$FRONTEND_SERVICE")
FRONTEND_CONTAINER=$(cat <<JSON
{"image": "$ECR_HOST/$ECR_FRONTEND:latest", "containerPort": 80,
 "awsLogsConfiguration": {"logGroup": "/ecs/$FRONTEND_SERVICE", "logStreamPrefix": "frontend"},
 "environment": [{"name": "API_URL", "value": "$BACKEND_URL"}, {"name": "DEVICE_ID", "value": "$DEVICE_ID"},
                 {"name": "MEDIAMTX_URL", "value": "${MEDIAMTX_URL:-}"}]}
JSON
)
if [[ -z $FRONTEND_ARN ]]; then
  FRONTEND_ARN=$(aws ecs create-express-gateway-service \
    --service-name "$FRONTEND_SERVICE" --cluster "$CLUSTER" \
    --infrastructure-role-arn "$LAB_ROLE_ARN" --execution-role-arn "$LAB_ROLE_ARN" \
    --primary-container "$FRONTEND_CONTAINER" \
    --health-check-path /healthz --cpu 256 --memory 512 --cpu-architecture "$CPU_ARCH" \
    --scaling-target minTaskCount=1,maxTaskCount=1,autoScalingMetric=AVERAGE_CPU,autoScalingTargetValue=70 \
    --query 'service.serviceArn' --output text)
else
  aws ecs update-express-gateway-service --service-arn "$FRONTEND_ARN" --primary-container "$FRONTEND_CONTAINER" >/dev/null
fi
FRONTEND_URL=$(wait_endpoint "$FRONTEND_ARN")
echo "  frontend: $FRONTEND_URL"

# The backend needs the frontend URL for email links and CORS.
aws ecs update-express-gateway-service --service-arn "$BACKEND_ARN" \
  --primary-container "$(backend_container "$FRONTEND_URL")" >/dev/null

# ---------------------------------------------------------------------------------------------
log "8/8 AWS IoT topic rule -> backend /api/ingest"
INGEST_URL="$BACKEND_URL/api/ingest"
if ! aws iot list-topic-rule-destinations \
  --query "destinationSummaries[?httpUrlSummary.confirmationUrl=='$INGEST_URL'] | [0].arn" --output text | grep -q arn; then
  # AWS IoT POSTs a confirmation token to the URL; the backend confirms it automatically.
  aws iot create-topic-rule-destination \
    --destination-configuration "httpUrlConfiguration={confirmationUrl=$INGEST_URL}" >/dev/null
fi
aws logs create-log-group --log-group-name "/iot/$IOT_RULE-errors" 2>/dev/null || true
RULE_JSON=$(cat <<JSON
{
  "sql": "SELECT * FROM '$IOT_TOPIC_FILTER'",
  "awsIotSqlVersion": "2016-03-23",
  "ruleDisabled": false,
  "description": "Forward intrusion events from devices to the backend over HTTPS",
  "actions": [{"http": {
    "url": "$INGEST_URL",
    "confirmationUrl": "$INGEST_URL",
    "headers": [{"key": "x-ingest-token", "value": "$(param ingest-token)"},
                {"key": "content-type", "value": "application/json"}]
  }}],
  "errorAction": {"cloudwatchLogs": {"logGroupName": "/iot/$IOT_RULE-errors", "roleArn": "$LAB_ROLE_ARN"}}
}
JSON
)
if aws iot get-topic-rule --rule-name "$IOT_RULE" >/dev/null 2>&1; then
  aws iot replace-topic-rule --rule-name "$IOT_RULE" --topic-rule-payload "$RULE_JSON"
else
  aws iot create-topic-rule --rule-name "$IOT_RULE" --topic-rule-payload "$RULE_JSON"
fi
# The backend confirms the destination automatically; AWS then leaves it DISABLED until enabled.
DEST_ARN=$(aws iot list-topic-rule-destinations \
  --query "destinationSummaries[?httpUrlSummary.confirmationUrl=='$INGEST_URL'] | [0].arn" --output text)
for _ in $(seq 1 30); do
  st=$(aws iot get-topic-rule-destination --arn "$DEST_ARN" --query topicRuleDestination.status --output text)
  case $st in
    ENABLED) break ;;
    DISABLED) aws iot update-topic-rule-destination --arn "$DEST_ARN" --status ENABLED ;;
    ERROR) aws iot update-topic-rule-destination --arn "$DEST_ARN" --status IN_PROGRESS ;;  # resend confirmation
  esac
  sleep 10
done
echo "  rule $IOT_RULE: $IOT_TOPIC_FILTER -> $INGEST_URL (destination $st)"

# ---------------------------------------------------------------------------------------------
IOT_ENDPOINT=$(aws iot describe-endpoint --endpoint-type iot:Data-ATS --query endpointAddress --output text)
cat > "$OUT_DIR/outputs.env" <<EOF
BACKEND_URL=$BACKEND_URL
FRONTEND_URL=$FRONTEND_URL
BACKEND_SERVICE_ARN=$BACKEND_ARN
FRONTEND_SERVICE_ARN=$FRONTEND_ARN
IOT_ENDPOINT=$IOT_ENDPOINT
SNS_TOPIC_ARN=$TOPIC_ARN
SNAPSHOT_BUCKET=$SNAPSHOT_BUCKET
EOF
chmod 600 "$OUT_DIR/outputs.env"
log "Done"
cat "$OUT_DIR/outputs.env"
echo
echo "Dashboard: $FRONTEND_URL   (access token: aws ssm get-parameter --name $SSM_PREFIX/admin-token --with-decryption)"
echo "Edge config.local.json: iot_endpoint=$IOT_ENDPOINT backend_url=$BACKEND_URL device_token=<$SSM_PREFIX/device-token>"
