"""Backend configuration, read from environment variables (set on the ECS service)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _list(name: str, default: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    region: str = field(default_factory=lambda: os.environ.get("AWS_REGION", "us-east-1"))
    events_table: str = field(default_factory=lambda: os.environ.get("EVENTS_TABLE", "intrusion-events"))
    alert_state_table: str = field(default_factory=lambda: os.environ.get("ALERT_STATE_TABLE", "intrusion-alert-state"))
    snapshot_bucket: str = field(default_factory=lambda: os.environ.get("SNAPSHOT_BUCKET", ""))
    sns_topic_arn: str = field(default_factory=lambda: os.environ.get("SNS_TOPIC_ARN", ""))
    device_ids: list[str] = field(default_factory=lambda: _list("DEVICE_IDS", "rpi5-cam-01"))
    # Shared secrets (stored in SSM Parameter Store, injected as env vars):
    device_token: str = field(default_factory=lambda: os.environ.get("DEVICE_TOKEN", ""))  # Pi -> backend
    ingest_token: str = field(default_factory=lambda: os.environ.get("INGEST_TOKEN", ""))  # IoT Rule -> backend
    admin_token: str = field(default_factory=lambda: os.environ.get("ADMIN_TOKEN", ""))  # web UI -> backend
    public_app_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_APP_URL", "").rstrip("/"))
    cors_origins: list[str] = field(default_factory=lambda: _list("CORS_ORIGINS", "*"))
    default_cooldown_s: float = field(default_factory=lambda: float(os.environ.get("DEFAULT_COOLDOWN_S", "60")))


settings = Settings()
