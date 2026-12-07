# Shared names for the infra scripts (sourced, not executed).
# AWS Academy Learner Lab: every service role is the pre-created "LabRole" (IAM role creation is blocked).

export AWS_REGION=${AWS_REGION:-$(aws configure get region 2>/dev/null || echo us-east-1)}
export AWS_DEFAULT_REGION=$AWS_REGION
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export ACCOUNT_ID

PREFIX=intrusion
DEVICE_ID=${DEVICE_ID:-rpi5-cam-01}
LAB_ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/LabRole"

ECR_BACKEND=${PREFIX}-backend
ECR_FRONTEND=${PREFIX}-frontend
ECR_HOST="${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

EVENTS_TABLE=${PREFIX}-events
ALERT_STATE_TABLE=${PREFIX}-alert-state
SNAPSHOT_BUCKET=${PREFIX}-snapshots-${ACCOUNT_ID}
SNS_TOPIC=${PREFIX}-alerts
SSM_PREFIX=/${PREFIX}

CLUSTER=default
BACKEND_SERVICE=${PREFIX}-backend
FRONTEND_SERVICE=${PREFIX}-frontend
CPU_ARCH=ARM64   # images are built on arm64 (Pi / GitHub arm runners); Graviton Fargate is also cheaper

IOT_RULE=${PREFIX}_events_to_backend
IOT_TOPIC_FILTER="intrusion/+/events"

OUT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/out"
mkdir -p "$OUT_DIR"

log() { printf '\n== %s\n' "$*"; }

# Print the public URL of an ECS Express service (empty while it is still provisioning).
express_endpoint() {
  aws ecs describe-express-gateway-service --service-arn "$1" --output json 2>/dev/null | python3 -c '
import json, sys
def walk(o):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == "endpoint" and isinstance(v, str) and v:
                yield v
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)
eps = list(walk(json.load(sys.stdin)))
if eps:
    e = eps[0]
    print(e if e.startswith("http") else "https://" + e)
'
}

express_service_arn() {
  aws ecs describe-services --cluster "$CLUSTER" --services "$1" \
    --query 'services[?status==`ACTIVE`].serviceArn | [0]' --output text 2>/dev/null | grep -v '^None$' || true
}
