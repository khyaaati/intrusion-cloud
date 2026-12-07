#!/usr/bin/env bash
# Write the Pi's config.local.json from the bootstrap outputs (secrets come from SSM, never from git).
# Usage: infra/write_edge_config.sh [path-to-intrusion-edge]   (default: ../intrusion-edge)
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh
source "$OUT_DIR/outputs.env"
EDGE_DIR=${1:-../../intrusion-edge}
TOKEN=$(aws ssm get-parameter --name "$SSM_PREFIX/device-token" --with-decryption --query Parameter.Value --output text)
python3 - "$EDGE_DIR/config.local.json" <<PY
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
cfg = json.loads(p.read_text()) if p.exists() else json.loads(pathlib.Path(p.parent, "config.example.json").read_text())
cfg.update(device_id="$DEVICE_ID", iot_endpoint="$IOT_ENDPOINT", backend_url="$BACKEND_URL", device_token="$TOKEN")
p.write_text(json.dumps(cfg, indent=2) + "\n")
p.chmod(0o600)
print("wrote", p)
PY
