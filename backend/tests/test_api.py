import struct
import time

import pytest

ADMIN = {"Authorization": "Bearer admin-secret"}
INGEST = {"x-ingest-token": "ingest-secret"}
DEVICE = {"Authorization": "Bearer dev-secret"}


def start(event_id="0001700000000000-person", cls="person", t=1_700_000_000.0):
    return {
        "type": "event_start",
        "event_id": event_id,
        "device_id": "pi1",
        "class": cls,
        "ts": t,
        "first_seen": t,
        "last_seen": t,
        "max_conf": 0.8,
        "confidence": 0.8,
        "bbox": [1.0, 2.0, 3.0, 4.0],
        "frames": 1,
        "distinct_tracks": 1,
        "current_count": 1,
        "snapshot_key": f"snapshots/pi1/{event_id}.jpg",
    }


def sent_emails(client):
    # moto keeps published SNS messages in its backend
    from moto.backends import get_backend

    backend = get_backend("sns")["123456789012"]["us-east-1"]
    return backend.topics[client.services.settings.sns_topic_arn].sent_notifications


def test_health_and_time(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert abs(client.get("/api/time").json()["now_ms"] - time.time() * 1000) < 5000


def test_auth_required(client):
    assert client.get("/api/devices").status_code == 401
    assert client.get("/api/devices", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/api/ingest", json=start()).status_code == 401
    assert client.post("/api/snapshots/presign", json={"device_id": "pi1", "event_id": "x"}).status_code == 401


def test_event_lifecycle_one_email_and_duplicate_ignored(client):
    msg = start()
    r = client.post("/api/ingest", json=msg, headers=INGEST)
    assert r.json() == {"stored": True, "duplicate": False}
    # QoS1 / rule retry duplicate: stored once, no second email
    r = client.post("/api/ingest", json=msg, headers=INGEST)
    assert r.json()["duplicate"] is True

    upd = msg | {"type": "event_update", "last_seen": msg["first_seen"] + 10, "max_conf": 0.9, "frames": 150}
    client.post("/api/ingest", json=upd, headers=INGEST)
    end = upd | {"type": "event_end", "last_seen": msg["first_seen"] + 20, "duration_s": 20.0, "frames": 300}
    client.post("/api/ingest", json=end, headers=INGEST)
    # a late, out-of-order update must not move last_seen backwards or reopen the event
    client.post("/api/ingest", json=upd, headers=INGEST)

    ev = client.get(f"/api/devices/pi1/events/{msg['event_id']}", headers=ADMIN).json()
    assert ev["status"] == "closed" and ev["notified"] is True and ev["notify_reason"] == "sent"
    assert ev["last_seen"] == msg["first_seen"] + 20 and ev["max_conf"] == 0.9 and ev["duration_s"] == 20
    assert len(sent_emails(client)) == 1
    assert "Intrusion detected: person" in sent_emails(client)[0][2]


def test_cooldown_suppresses_second_email_but_records_event(client):
    client.post("/api/ingest", json=start("0001700000000000-person"), headers=INGEST)
    client.post("/api/ingest", json=start("0001700000030000-person", t=1_700_000_030.0), headers=INGEST)
    events = client.get("/api/devices/pi1/events", headers=ADMIN).json()
    assert [e["event_id"] for e in events] == ["0001700000030000-person", "0001700000000000-person"]  # newest first
    assert [e["notified"] for e in events] == [False, True]
    assert events[0]["notify_reason"] == "cooldown"
    assert len(sent_emails(client)) == 1
    # another class has its own cooldown
    client.post("/api/ingest", json=start("0001700000040000-dog", cls="dog"), headers=INGEST)
    assert len(sent_emails(client)) == 2


def test_cooldown_expiry(client):
    store = client.services.store
    assert store.try_acquire_alert("pi1", "person", 60, now=1000)
    assert not store.try_acquire_alert("pi1", "person", 60, now=1030)
    assert store.try_acquire_alert("pi1", "person", 60, now=1061)


def test_bad_ingest_payloads(client):
    assert client.post("/api/ingest", json={"type": "nope"}, headers=INGEST).status_code == 422
    assert client.post("/api/ingest", json=start() | {"device_id": "other"}, headers=INGEST).status_code == 404


def test_ack_and_snapshot(client):
    msg = start()
    client.post("/api/ingest", json=msg, headers=INGEST)
    assert client.post(f"/api/devices/pi1/events/{msg['event_id']}/ack", headers=ADMIN).json() == {"acknowledged": True}
    assert client.post("/api/devices/pi1/events/missing/ack", headers=ADMIN).status_code == 404
    r = client.get(
        f"/api/devices/pi1/events/{msg['event_id']}/snapshot", params={"token": "admin-secret"}, follow_redirects=False
    )
    assert r.status_code == 302 and "snaps" in r.headers["location"]
    r = client.post("/api/snapshots/presign", json={"device_id": "pi1", "event_id": msg["event_id"]}, headers=DEVICE)
    assert r.json()["key"] == msg["snapshot_key"] and "X-Amz-Signature" in r.json()["url"]


def test_remote_config_roundtrip(client):
    r = client.patch(
        "/api/devices/pi1/config", json={"classes": ["dog", "person"], "conf_threshold": 0.6}, headers=ADMIN
    )
    assert r.status_code == 200
    cfg = client.get("/api/devices/pi1/config", headers=ADMIN).json()
    assert cfg["desired"] == {"classes": ["dog", "person"], "conf_threshold": 0.6}
    assert cfg["status"]["online"] is False


@pytest.mark.parametrize(
    "patch", [{"nope": 1}, {"classes": "person"}, {"conf_threshold": True}, {"enabled": 1}, {"classes": [1]}, {}]
)
def test_remote_config_validation(client, patch):
    assert client.patch("/api/devices/pi1/config", json=patch, headers=ADMIN).status_code == 422


def test_cooldown_comes_from_shadow(client):
    client.patch("/api/devices/pi1/config", json={"cooldown_s": 0}, headers=ADMIN)
    client.post("/api/ingest", json=start("0001700000000000-person"), headers=INGEST)
    client.post("/api/ingest", json=start("0001700000001000-person", t=1_700_000_001.0), headers=INGEST)
    assert len(sent_emails(client)) == 2


def test_stream_relay(client):
    frame = struct.pack(">Q", 123) + b"\xff\xd8jpeg"
    with client.websocket_connect("/ws/view/pi1?token=admin-secret") as viewer:
        with client.websocket_connect("/ws/ingest/pi1", headers=DEVICE) as device:
            assert device.receive_json() == {"viewers": 1}
            device.send_bytes(frame)
            assert viewer.receive_bytes() == frame
            status = client.get("/api/devices/pi1/stream", headers=ADMIN).json()
            assert status["device_connected"] and status["viewers"] == 1


def test_stream_rejects_bad_tokens(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/ingest/pi1", headers={"Authorization": "Bearer bad"}) as ws:
            ws.receive_bytes()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/view/pi1?token=bad") as ws:
            ws.receive_bytes()


def test_iot_destination_confirmation(client, monkeypatch):
    calls = []
    monkeypatch.setattr("app.main._confirm_destination", lambda url: calls.append(url))
    body = {"arn": "arn:aws:iot:...", "confirmationToken": "tok", "enableUrl": "https://iot.us-east-1.amazonaws.com/x"}
    assert client.post("/api/ingest", json=body).json() == {"confirming": True}
    assert calls == [body["enableUrl"]]
