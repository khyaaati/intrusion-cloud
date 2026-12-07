# intrusion-cloud

Cloud side of a camera-based IoT intrusion detection system (IFT final project). The Raspberry Pi edge service is in
[intrusion-edge](https://github.com/khyaaati/intrusion-edge).

- `backend/`: FastAPI service. It ingests intrusion events from AWS IoT Core (IoT Rule, HTTPS action) and stores them in
  DynamoDB, with snapshots in S3. It sends **one email per intrusion** through Amazon SNS, with idempotent writes and a
  per-class cooldown. It reads and writes the **IoT Device Shadow** for remote configuration and relays the live video
  over WebSockets.
- `frontend/`: React 19 + Vite dashboard: live view with latency readout, event history with snapshots, and remote
  device settings.
- `infra/`: AWS CLI scripts to bootstrap and tear down every AWS resource.
- `.github/workflows/`: CI on pull requests. CD on merge to `main` builds images, pushes `:latest` and `:<sha>` to ECR,
  and redeploys ECS Express Mode.

## Architecture

```mermaid
flowchart LR
  pi["Raspberry Pi 5<br/>YOLO26n + ByteTrack"]
  pi -- "MQTT/TLS, X.509, QoS 1" --> iot["AWS IoT Core"]
  iot -- "IoT Rule, HTTPS POST /api/ingest" --> be["FastAPI backend<br/>ECS Express Mode"]
  be -- "conditional writes" --> ddb[("DynamoDB<br/>events, alert state")]
  be -- "one email per intrusion" --> sns["Amazon SNS"] --> owner(("Owner"))
  pi -- "presigned PUT" --> s3[("S3 snapshots")]
  pi -- "WebSocket JPEG /ws/ingest" --> be
  be -- "REST + WebSocket /ws/view" --> ui["React dashboard<br/>ECS Express Mode"] --> owner
  ui -- "PATCH /config" --> be -- "desired" --> shadow["Device Shadow"] -- "delta" --> pi
  pi -- "reported + stats" --> shadow
```

Video and detections travel on separate channels. Alerts are small and must arrive, so they use MQTT QoS 1. Video is
large and keeps only the newest frame, so it uses a WebSocket. A congested stream therefore can't delay an alert.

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

## How duplicate emails are prevented

1. **Edge:** ByteTrack plus the event manager turn hundreds of detections into one `event_start` / `event_update` /
   `event_end` sequence, and reuse an open event when the class reappears within the timeout.
2. **Idempotent ingest:** `event_start` is written with `attribute_not_exists`, so a redelivered MQTT message or a rule
   retry can't create a second record or email.
3. **Cooldown:** a conditional update on `alert-state[device#class]` claims the right to email only if `cooldown_s` has
   passed. This is safe with several backend tasks. Events inside the cooldown are stored and shown with `notified=false`.

## API

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/health`, `/api/time` | none | Health check; server time for clock offset |
| POST | `/api/ingest` | `x-ingest-token` | IoT Rule target; also auto-confirms the rule destination |
| POST | `/api/snapshots/presign` | device token | Presigned S3 PUT for an event snapshot |
| GET | `/api/devices` | admin | Devices, online status, live stats |
| GET | `/api/devices/{d}/events[?limit&before]` | admin | Event history, newest first |
| GET | `/api/devices/{d}/events/{e}` | admin | One event |
| POST | `/api/devices/{d}/events/{e}/ack` | admin | Acknowledge |
| GET | `/api/devices/{d}/events/{e}/snapshot` | admin | 302 to a short-lived presigned S3 GET |
| GET | `/api/devices/{d}/config` | admin | Shadow desired / reported / delta and available classes |
| PATCH | `/api/devices/{d}/config` | admin | Validate and write Shadow desired (remote configuration) |
| WS | `/ws/ingest/{d}` | device token (Bearer) | Device → backend frames: 8-byte capture time in ms + JPEG |
| WS | `/ws/view/{d}?token=` | admin | Backend → browser frames; viewer count is fed back to the device |

Admin endpoints take `Authorization: Bearer <admin token>` or `?token=`. The tokens live in SSM Parameter Store
(`/intrusion/{admin,device,ingest}-token`).

### Backend configuration (environment)

`AWS_REGION`, `EVENTS_TABLE`, `ALERT_STATE_TABLE`, `SNAPSHOT_BUCKET`, `SNS_TOPIC_ARN`, `DEVICE_IDS`, `PUBLIC_APP_URL`,
`CORS_ORIGINS` and `DEFAULT_COOLDOWN_S` are plain environment variables. `DEVICE_TOKEN`, `INGEST_TOKEN` and `ADMIN_TOKEN`
are injected from SSM by ECS. The frontend container writes `config.js` from `API_URL`, `DEVICE_ID` and `MEDIAMTX_URL` when it starts.

## Local development

```bash
cd backend
python3.14 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pytest -q                      # API tests against moto (mocked DynamoDB, S3, SNS, IoT data)
ADMIN_TOKEN=a DEVICE_TOKEN=d DEVICE_IDS=rpi5-cam-01 .venv/bin/uvicorn app.main:app --reload

cd ../frontend
npm ci && npm run dev                    # edit public/config.js to point API_URL at the backend
```

## Deploying (AWS Academy Learner Lab)

1. Start the lab and put the session credentials in `~/.aws/credentials`.
2. `infra/bootstrap.sh <alert-email>` creates everything idempotently and prints the URLs:
   - ECR, DynamoDB, a private S3 bucket with 30-day expiry, SNS, SSM secrets, log groups
   - the ECS service-linked role, both ECS Express services (all roles `LabRole`)
   - the IoT topic rule and its enabled destination

   Then confirm the SNS email subscription.
3. `infra/write_edge_config.sh` writes the Pi's `config.local.json` (IoT endpoint, backend URL, device token).
4. `scripts/refresh-aws-secrets.sh` copies the session credentials to GitHub Actions secrets. Repeat it after every lab
   restart: Learner Lab blocks IAM users and GitHub OIDC roles, so CD has to use the session credentials.
5. Merge `develop` → `main`. The **Deploy** workflow builds arm64 images, pushes `:latest` and `:<sha>` to ECR, rolls
   both ECS services, waits for them to stabilise, and smoke-tests `/api/health` and `/healthz`.
6. After the demo, run `infra/teardown.sh`. Add `--all` to delete the data too.

## Results on the deployed system (2026-12-06)

| Test | Result |
|---|---|
| Pi → IoT Core → rule → backend → DynamoDB | median 0.26 s from capture to ingest (max 0.69 s, 8 events) |
| Email deduplication | 8 real intrusions → 6 emails; 2 within the 60 s cooldown stored only; a republished event created no duplicate |
| Remote config (Device Shadow) | device reported the change in a median of 0.33 s (10 trials); a change made while offline was applied on reconnect |
| CD | merge to `main` → images in ECR → both services redeployed → smoke tests passed |

### Live-stream protocol choice

The method uses a timecode burned into each frame and decoded on the Pi. It is described in
[`intrusion-edge/docs/streaming-benchmark.md`](https://github.com/khyaaati/intrusion-edge/blob/main/docs/streaming-benchmark.md).

| | WebSocket JPEG via ECS backend | MediaMTX (RTSP in, WebRTC out) on EC2 |
|---|---|---|
| Median latency | **230 ms** | 280 ms |
| p95 latency | 319–346 ms | 341 ms |
| Pi uplink | 1.1 Mbit/s | 1.4 Mbit/s |
| Pi CPU (edge + encoder) | 331 % | 348 % |
| Extra infrastructure | none | EC2/NLB, UDP ports |

**The WebSocket relay was chosen.** `infra/mediamtx_bench.sh up|down` recreates the MediaMTX benchmark relay.

## Development

Branching: `feature/*` → PR into `develop` → release PR `develop` → `main`. Direct pushes to `main` and `develop` are
blocked, and PRs need the `backend` (ruff and pytest) and `frontend` (production build) checks.
