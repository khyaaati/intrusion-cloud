"""Thin wrappers around the AWS services the backend uses besides DynamoDB.

* IoT Device Shadow (iot-data): read desired/reported config, write desired config
* SNS: email notifications (SES is unavailable in AWS Academy Learner Lab)
* S3: presigned PUT (device uploads a snapshot) / GET (browser views it)
"""

from __future__ import annotations

import json
import time
from typing import Any

import boto3
from botocore.config import Config

# Keys the web UI may change in the shadow's desired state (the device validates values again).
CONFIG_KEYS = {
    "enabled": bool,
    "classes": list,
    "conf_threshold": (int, float),
    "event_timeout_s": (int, float),
    "update_interval_s": (int, float),
    "cooldown_s": (int, float),
    "stream_enabled": bool,
    "stream_transport": str,
    "stream_fps": (int, float),
    "stream_quality": int,
    "rotation": int,
    "overlay_timestamp": bool,
    "overlay_timecode": bool,  # machine-readable capture time for the stream latency benchmark
}


class ConfigError(ValueError):
    pass


def check_config_patch(patch: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in patch.items():
        expected = CONFIG_KEYS.get(key)
        if expected is None:
            raise ConfigError(f"unknown setting '{key}'")
        if expected is not bool and isinstance(value, bool) or not isinstance(value, expected):
            raise ConfigError(f"'{key}' has the wrong type")
        if key == "classes" and not all(isinstance(c, str) for c in value):
            raise ConfigError("'classes' must be a list of class names")
        clean[key] = value
    return clean


class ShadowService:
    def __init__(self, region: str) -> None:
        self.client = boto3.client("iot-data", region_name=region)

    def get(self, thing: str) -> dict[str, Any]:
        """Return the shadow document, or an empty document if the device never reported."""
        try:
            resp = self.client.get_thing_shadow(thingName=thing)
        except self.client.exceptions.ResourceNotFoundException:
            return {"state": {}, "metadata": {}, "version": 0}
        return json.loads(resp["payload"].read())

    def set_desired(self, thing: str, desired: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps({"state": {"desired": desired}}).encode()
        resp = self.client.update_thing_shadow(thingName=thing, payload=payload)
        return json.loads(resp["payload"].read())

    def cooldown_s(self, thing: str, default: float) -> float:
        state = self.get(thing).get("state", {})
        for part in ("reported", "desired"):
            value = state.get(part, {}).get("cooldown_s")
            if isinstance(value, (int, float)):
                return float(value)
        return default


def device_status(shadow: dict[str, Any], stale_after_s: float = 90.0) -> dict[str, Any]:
    reported = shadow.get("state", {}).get("reported", {})
    stats = reported.get("stats") or {}
    last = stats.get("ts")
    return {
        "online": bool(last) and time.time() - float(last) < stale_after_s,
        "last_seen": last,
        "stats": stats,
    }


class Notifier:
    def __init__(self, topic_arn: str, region: str) -> None:
        self.topic_arn = topic_arn
        self.client = boto3.client("sns", region_name=region)

    def send_intrusion(self, event: dict[str, Any], app_url: str) -> None:
        when = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(float(event["first_seen"])))
        link = f"{app_url}/?event={event['event_id']}&device={event['device_id']}" if app_url else "(app URL not set)"
        subject = f"Intrusion detected: {event['class']} on {event['device_id']}"
        conf = float(event.get("confidence", event.get("max_conf", 0)))
        body = (
            f"An intrusion was detected by camera '{event['device_id']}'.\n\n"
            f"  Object:      {event['class']}\n"
            f"  Time:        {when}\n"
            f"  Confidence:  {conf:.0%}\n"
            f"  Event ID:    {event['event_id']}\n\n"
            f"Snapshot and live view: {link}\n\n"
            "You will not get another email for this object type until the cooldown expires; "
            "all events are still recorded in the dashboard."
        )
        self.client.publish(TopicArn=self.topic_arn, Subject=subject[:100], Message=body)


class Snapshots:
    def __init__(self, bucket: str, region: str) -> None:
        self.bucket = bucket
        # SigV4 + regional endpoint so presigned URLs work right after bucket creation
        self.client = boto3.client(
            "s3",
            region_name=region,
            endpoint_url=f"https://s3.{region}.amazonaws.com",
            config=Config(signature_version="s3v4"),
        )

    @staticmethod
    def key_for(device_id: str, event_id: str) -> str:
        return f"snapshots/{device_id}/{event_id}.jpg"

    def presign_put(self, key: str, expires: int = 300) -> str:
        return self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": "image/jpeg"},
            ExpiresIn=expires,
        )

    def presign_get(self, key: str, expires: int = 300) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires
        )
