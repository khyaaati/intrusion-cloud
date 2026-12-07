# intrusion-cloud

Cloud side of a camera-based IoT intrusion detection system (IFT final project).

- `backend/`: FastAPI service. Ingests detection events from AWS IoT Core (IoT Rule → HTTPS), stores them in DynamoDB/S3,
  sends email alerts via Amazon SNS, manages device config through the IoT Device Shadow, and relays the live video stream over WebSockets.
- `frontend/`: React (Vite) dashboard with live view, intrusion event history, and remote device configuration.
- `infra/`: AWS CLI scripts to bootstrap and tear down the AWS resources (ECR, ECS Express Mode, DynamoDB, S3, SNS, IoT Core).
- `.github/workflows/`: CI on pull requests; CD on merge to `main` (build → push `:latest` to ECR → redeploy ECS).

Branching: `feature/*` → PR into `develop` → release PR `develop` → `main`. Direct pushes to `main`/`develop` are blocked.
