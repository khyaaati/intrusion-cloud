# intrusion-cloud

Cloud side of a camera-based IoT intrusion detection system (IFT final project).

- `backend/`: FastAPI service. Ingests detection events from AWS IoT Core (IoT Rule → HTTPS), stores them in DynamoDB/S3,
  sends email alerts via Amazon SNS, manages device config through the IoT Device Shadow, and relays the live video stream over WebSockets.
- `frontend/`: React (Vite) dashboard with live view, intrusion event history, and remote device configuration.
- `infra/`: AWS CLI scripts to bootstrap and tear down the AWS resources (ECR, ECS Express Mode, DynamoDB, S3, SNS, IoT Core).
- `.github/workflows/`: CI on pull requests; CD on merge to `main` (build → push `:latest` to ECR → redeploy ECS).

Branching: `feature/*` → PR into `develop` → release PR `develop` → `main`. Direct pushes to `main`/`develop` are blocked.

## Architecture

```
Raspberry Pi 5 ──MQTT/TLS (X.509)──► AWS IoT Core ──IoT Rule (HTTPS)──► backend /api/ingest ──► DynamoDB (events)
     │  ▲                                  ▲                                │                  └─► SNS email
     │  └──── Device Shadow delta ◄────────┴──── backend PATCH /config ◄─── React dashboard
     ├──WebSocket JPEG──► backend /ws/ingest ──► /ws/view ──► React dashboard (live view)
     └──HTTPS presigned PUT──► S3 (snapshots) ◄── presigned GET ── dashboard / email link
```

| Role | AWS service | Azure equivalent |
|---|---|---|
| Container registry | Amazon ECR | Azure Container Registry |
| Container hosting | Amazon ECS Express Mode (Fargate, Graviton) | Azure Container Apps |
| Device identity + MQTT broker | AWS IoT Core (thing + X.509 cert) | Azure IoT Hub |
| Remote configuration | IoT Device Shadow | IoT Hub device twin |
| Message routing | IoT Rule, HTTPS action | IoT Hub message routing |
| Database | Amazon DynamoDB (on-demand) | Cosmos DB (serverless) |
| Snapshots | Amazon S3 | Blob Storage |
| Email | Amazon SNS (SES is blocked in Learner Lab) | Communication Services Email |
| Secrets | SSM Parameter Store (SecureString) | Key Vault |
| Logs | CloudWatch Logs | Azure Monitor / Log Analytics |

## Deploying (AWS Academy Learner Lab)

1. Start the lab and put the session credentials in `~/.aws/credentials`.
2. `infra/bootstrap.sh <alert-email>` creates everything (idempotent) and prints the URLs. Confirm the SNS email subscription.
3. `infra/write_edge_config.sh` writes the Pi's `config.local.json` (IoT endpoint, backend URL, device token).
4. `scripts/refresh-aws-secrets.sh` copies the session credentials to GitHub Actions secrets. Repeat after every lab restart,
   because Learner Lab blocks IAM users and GitHub OIDC roles, so CI/CD has to use the session credentials.
5. Merge `develop` → `main`. The **Deploy** workflow builds arm64 images, pushes `:latest` + `:<sha>` to ECR, rolls both
   ECS services, and smoke-tests them.
6. After the demo: `infra/teardown.sh` (add `--all` to delete data too).

## Live-stream protocol choice

Measured on the deployed system (details and method in `intrusion-edge/docs/streaming-benchmark.md`):

| | WebSocket JPEG via ECS backend | MediaMTX (RTSP in, WebRTC out) on EC2 |
|---|---|---|
| Median latency | **230 ms** | 280 ms |
| p95 latency | 319–346 ms | 341 ms |
| Pi uplink | 1.1 Mbit/s | 1.4 Mbit/s |
| Extra infrastructure | none | EC2/NLB, UDP ports |

**The WebSocket relay was chosen.** `infra/mediamtx_bench.sh up|down` recreates the MediaMTX benchmark relay.
