"""Intrusion events in DynamoDB, with idempotent processing and an atomic email cooldown.

Table ``events``      : PK ``device_id``, SK ``event_id`` (``<13-digit epoch ms>-<class>``, sorts by time)
Table ``alert_state`` : PK ``pk`` = ``<device_id>#<class>``, attribute ``last_email_at``

Deduplication guarantees (MQTT QoS1 and IoT Rule retries can deliver a message more than once,
and messages can arrive out of order):

* ``event_start`` sets ``started`` with a ``started`` NOT EXISTS condition. Only the first delivery
  wins and may trigger an email; duplicates get ConditionalCheckFailed and are ignored.
* ``event_update`` / ``event_end`` are upserts that never touch ``started``, so they are safe in any
  order, and ``max_conf``/``last_seen`` only move forward.
* the email cooldown is a conditional write on ``alert_state``: concurrent backend tasks cannot both
  win, so at most one email per (device, class) per cooldown window.
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key


def _dec(value: Any) -> Any:
    """DynamoDB's resource API rejects float; convert recursively to Decimal."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_dec(v) for v in value]
    if isinstance(value, dict):
        return {k: _dec(v) for k, v in value.items()}
    return value


def plain(value: Any) -> Any:
    """Convert Decimals back to int/float for JSON responses."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    return value


class EventsStore:
    def __init__(self, events_table: str, alert_state_table: str, region: str) -> None:
        ddb = boto3.resource("dynamodb", region_name=region)
        self.events = ddb.Table(events_table)
        self.alerts = ddb.Table(alert_state_table)
        self._exc = self.events.meta.client.exceptions

    # -- event messages -----------------------------------------------------------------------

    def record_start(self, msg: dict[str, Any]) -> bool:
        """Store an event_start. Returns True only for the first delivery of this event."""
        try:
            self.events.update_item(
                Key={"device_id": msg["device_id"], "event_id": msg["event_id"]},
                UpdateExpression=(
                    "SET started = :t, #cls = :cls, first_seen = :fs, snapshot_key = :sk, "
                    "start_conf = :conf, bbox = :bbox, created_at = :now, "
                    "last_seen = if_not_exists(last_seen, :ls), #st = if_not_exists(#st, :open), "
                    "max_conf = if_not_exists(max_conf, :mc), notified = if_not_exists(notified, :f), "
                    "acknowledged = if_not_exists(acknowledged, :f)"
                ),
                ConditionExpression=Attr("started").not_exists(),
                ExpressionAttributeNames={"#cls": "class", "#st": "status"},
                ExpressionAttributeValues=_dec(
                    {
                        ":t": True,
                        ":f": False,
                        ":cls": msg["class"],
                        ":fs": msg["first_seen"],
                        ":ls": msg["last_seen"],
                        ":sk": msg.get("snapshot_key", ""),
                        ":conf": msg.get("confidence", msg.get("max_conf", 0.0)),
                        ":mc": msg.get("max_conf", 0.0),
                        ":bbox": msg.get("bbox", []),
                        ":open": "open",
                        ":now": time.time(),
                    }
                ),
            )
            return True
        except self._exc.ConditionalCheckFailedException:
            return False

    def record_progress(self, msg: dict[str, Any]) -> None:
        """Store an event_update / event_end (idempotent upsert, order independent)."""
        names = {"#cls": "class"}
        values: dict[str, Any] = {
            ":cls": msg["class"],
            ":fs": msg["first_seen"],
            ":ls": msg["last_seen"],
            ":mc": msg.get("max_conf", 0.0),
            ":fr": msg.get("frames", 0),
            ":dt": msg.get("distinct_tracks", 0),
        }
        sets = [
            "#cls = if_not_exists(#cls, :cls)",
            "first_seen = if_not_exists(first_seen, :fs)",
            "frames = :fr",
            "distinct_tracks = :dt",
        ]
        if msg["type"] == "event_end":
            names["#st"] = "status"
            values |= {":closed": "closed", ":dur": msg.get("duration_s", 0.0)}
            sets += ["#st = :closed", "duration_s = :dur"]
        else:
            names["#st"] = "status"
            values[":open"] = "open"
            sets.append("#st = if_not_exists(#st, :open)")
        # last_seen / max_conf only grow (a late update must not overwrite newer data)
        monotonic = {k: values.pop(k) for k in (":ls", ":mc")}
        self.events.update_item(
            Key={"device_id": msg["device_id"], "event_id": msg["event_id"]},
            UpdateExpression="SET " + ", ".join(sets),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=_dec(values),
        )
        for attr, key in (("last_seen", ":ls"), ("max_conf", ":mc")):
            try:
                self.events.update_item(
                    Key={"device_id": msg["device_id"], "event_id": msg["event_id"]},
                    UpdateExpression=f"SET {attr} = :v",
                    ConditionExpression=Attr(attr).not_exists() | Attr(attr).lt(_dec(monotonic[key])),
                    ExpressionAttributeValues={":v": _dec(monotonic[key])},
                )
            except self._exc.ConditionalCheckFailedException:
                pass  # stored value is already newer/higher

    def mark_notified(self, device_id: str, event_id: str, notified: bool, reason: str) -> None:
        self.events.update_item(
            Key={"device_id": device_id, "event_id": event_id},
            UpdateExpression="SET notified = :n, notify_reason = :r",
            ExpressionAttributeValues={":n": notified, ":r": reason},
        )

    # -- cooldown -----------------------------------------------------------------------------

    def try_acquire_alert(self, device_id: str, cls: str, cooldown_s: float, now: float | None = None) -> bool:
        """Atomically claim the right to send an email for (device, class). False = in cooldown."""
        now = time.time() if now is None else now
        try:
            self.alerts.put_item(
                Item=_dec({"pk": f"{device_id}#{cls}", "last_email_at": now}),
                ConditionExpression=Attr("pk").not_exists() | Attr("last_email_at").lte(_dec(now - cooldown_s)),
            )
            return True
        except self._exc.ConditionalCheckFailedException:
            return False

    # -- queries ------------------------------------------------------------------------------

    def list_events(self, device_id: str, limit: int = 50, before: str | None = None) -> list[dict[str, Any]]:
        cond = Key("device_id").eq(device_id)
        if before:
            cond = cond & Key("event_id").lt(before)
        resp = self.events.query(KeyConditionExpression=cond, ScanIndexForward=False, Limit=limit)
        return [plain(i) for i in resp.get("Items", [])]

    def get_event(self, device_id: str, event_id: str) -> dict[str, Any] | None:
        item = self.events.get_item(Key={"device_id": device_id, "event_id": event_id}).get("Item")
        return plain(item) if item else None

    def acknowledge(self, device_id: str, event_id: str) -> bool:
        try:
            self.events.update_item(
                Key={"device_id": device_id, "event_id": event_id},
                UpdateExpression="SET acknowledged = :t, acknowledged_at = :now",
                ConditionExpression=Attr("event_id").exists(),
                ExpressionAttributeValues=_dec({":t": True, ":now": time.time()}),
            )
            return True
        except self._exc.ConditionalCheckFailedException:
            return False
