"""FastAPI backend for the camera intrusion detection system.

REST
  GET   /api/health, /api/time
  POST  /api/ingest                                   AWS IoT Rule (HTTPS action) -> event messages
  POST  /api/snapshots/presign                        device: presigned S3 PUT for an event snapshot
  GET   /api/devices                                  devices + online status + stream status
  GET   /api/devices/{d}/events[?limit&before]        event history (newest first)
  GET   /api/devices/{d}/events/{e}                   one event
  POST  /api/devices/{d}/events/{e}/ack               acknowledge
  GET   /api/devices/{d}/events/{e}/snapshot          302 -> short-lived presigned S3 GET
  GET   /api/devices/{d}/config                       Device Shadow desired/reported/delta
  PATCH /api/devices/{d}/config                       write Device Shadow desired (remote config)
WebSocket
  /ws/ingest/{d}   device -> backend live frames          (Authorization: Bearer DEVICE_TOKEN)
  /ws/view/{d}     backend -> browser live frames          (?token=ADMIN_TOKEN)
"""

from __future__ import annotations

import hmac
import logging
import time
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import urlparse

import httpx
from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from .aws_services import ConfigError, Notifier, ShadowService, Snapshots, check_config_patch, device_status
from .events_store import EventsStore
from .settings import Settings, settings
from .stream_hub import StreamHub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("backend")


class Services:
    """Everything that talks to AWS, created once (overridable in tests)."""

    def __init__(self, s: Settings) -> None:
        self.settings = s
        self.store = EventsStore(s.events_table, s.alert_state_table, s.region)
        self.shadow = ShadowService(s.region)
        self.notifier = Notifier(s.sns_topic_arn, s.region)
        self.snapshots = Snapshots(s.snapshot_bucket, s.region)
        self.hub = StreamHub()
        self._cooldown_cache: dict[str, tuple[float, float]] = {}

    def cooldown_s(self, device_id: str) -> float:
        cached = self._cooldown_cache.get(device_id)
        if cached and time.time() - cached[1] < 30:
            return cached[0]
        value = self.shadow.cooldown_s(device_id, self.settings.default_cooldown_s)
        self._cooldown_cache[device_id] = (value, time.time())
        return value


app = FastAPI(title="Intrusion Detection API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@lru_cache
def _default_services() -> Services:
    return Services(settings)


def get_services() -> Services:
    return _default_services()


Svc = Annotated[Services, Depends(get_services)]


# -- auth helpers ---------------------------------------------------------------------------


def _token_ok(given: str | None, expected: str) -> bool:
    return bool(expected) and bool(given) and hmac.compare_digest(given, expected)


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def require_admin(
    svc: Svc,
    authorization: Annotated[str | None, Header()] = None,
    token: Annotated[str | None, Query()] = None,
) -> None:
    if not _token_ok(_bearer(authorization) or token, svc.settings.admin_token):
        raise HTTPException(401, "invalid or missing admin token")


def require_device(svc: Svc, authorization: Annotated[str | None, Header()] = None) -> None:
    if not _token_ok(_bearer(authorization), svc.settings.device_token):
        raise HTTPException(401, "invalid or missing device token")


def _known_device(svc: Services, device_id: str) -> None:
    if device_id not in svc.settings.device_ids:
        raise HTTPException(404, f"unknown device '{device_id}'")


Admin = Depends(require_admin)
Device = Depends(require_device)


# -- basics ---------------------------------------------------------------------------------


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/time")
def server_time() -> dict[str, int]:
    """Used by the browser to estimate its clock offset for stream latency measurement."""
    return {"now_ms": int(time.time() * 1000)}


# -- IoT Rule ingest ------------------------------------------------------------------------


def _notify(svc: Services, msg: dict[str, Any]) -> None:
    """Runs after the ingest response: cooldown check -> SNS email -> record the outcome."""
    device_id, cls, event_id = msg["device_id"], msg["class"], msg["event_id"]
    try:
        if not svc.store.try_acquire_alert(device_id, cls, svc.cooldown_s(device_id)):
            svc.store.mark_notified(device_id, event_id, False, "cooldown")
            log.info("event %s/%s recorded, email suppressed (cooldown)", device_id, event_id)
            return
        svc.notifier.send_intrusion(msg, svc.settings.public_app_url)
        svc.store.mark_notified(device_id, event_id, True, "sent")
        log.info("event %s/%s email sent", device_id, event_id)
    except Exception:
        log.exception("notification failed for %s/%s", device_id, event_id)
        svc.store.mark_notified(device_id, event_id, False, "error")


def _confirm_destination(enable_url: str) -> None:
    host = urlparse(enable_url).hostname or ""
    if not host.endswith(".amazonaws.com"):
        log.warning("refusing to confirm destination with non-AWS URL %s", host)
        return
    httpx.get(enable_url, timeout=10).raise_for_status()
    log.info("IoT topic rule destination confirmed")


@app.post("/api/ingest")
def ingest(
    svc: Svc,
    background: BackgroundTasks,
    body: Annotated[dict[str, Any], Body()],
    x_ingest_token: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    # 1) One-time HTTPS destination confirmation sent by AWS IoT when the rule destination is created.
    if "confirmationToken" in body and "enableUrl" in body:
        background.add_task(_confirm_destination, body["enableUrl"])
        return {"confirming": True}

    # 2) Event messages forwarded by the IoT Rule (the rule adds the x-ingest-token header).
    if not _token_ok(x_ingest_token, svc.settings.ingest_token):
        raise HTTPException(401, "invalid ingest token")
    kind = body.get("type")
    required = {"type", "event_id", "device_id", "class", "first_seen", "last_seen"}
    if kind not in ("event_start", "event_update", "event_end") or not required <= body.keys():
        raise HTTPException(422, "not an event message")
    if body["device_id"] not in svc.settings.device_ids:
        raise HTTPException(404, "unknown device")

    if kind == "event_start":
        first = svc.store.record_start(body)
        if first:
            background.add_task(_notify, svc, body)
        return {"stored": True, "duplicate": not first}
    svc.store.record_progress(body)
    return {"stored": True}


# -- snapshots ------------------------------------------------------------------------------


class PresignRequest(BaseModel):
    device_id: str
    event_id: str


@app.post("/api/snapshots/presign", dependencies=[Device])
def presign_snapshot(svc: Svc, req: PresignRequest) -> dict[str, str]:
    _known_device(svc, req.device_id)
    key = svc.snapshots.key_for(req.device_id, req.event_id)
    return {"key": key, "url": svc.snapshots.presign_put(key)}


# -- dashboard API --------------------------------------------------------------------------


@app.get("/api/devices", dependencies=[Admin])
def list_devices(svc: Svc) -> list[dict[str, Any]]:
    return [
        {"device_id": d} | device_status(svc.shadow.get(d)) | {"stream": svc.hub.status(d)}
        for d in svc.settings.device_ids
    ]


@app.get("/api/devices/{device_id}/events", dependencies=[Admin])
def list_events(
    svc: Svc,
    device_id: str,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: str | None = None,
) -> list[dict[str, Any]]:
    _known_device(svc, device_id)
    return svc.store.list_events(device_id, limit, before)


@app.get("/api/devices/{device_id}/events/{event_id}", dependencies=[Admin])
def get_event(svc: Svc, device_id: str, event_id: str) -> dict[str, Any]:
    _known_device(svc, device_id)
    event = svc.store.get_event(device_id, event_id)
    if event is None:
        raise HTTPException(404, "event not found")
    return event


@app.post("/api/devices/{device_id}/events/{event_id}/ack", dependencies=[Admin])
def ack_event(svc: Svc, device_id: str, event_id: str) -> dict[str, bool]:
    _known_device(svc, device_id)
    if not svc.store.acknowledge(device_id, event_id):
        raise HTTPException(404, "event not found")
    return {"acknowledged": True}


@app.get("/api/devices/{device_id}/events/{event_id}/snapshot", dependencies=[Admin])
def event_snapshot(svc: Svc, device_id: str, event_id: str) -> RedirectResponse:
    _known_device(svc, device_id)
    return RedirectResponse(svc.snapshots.presign_get(svc.snapshots.key_for(device_id, event_id)), 302)


@app.get("/api/devices/{device_id}/config", dependencies=[Admin])
def get_config(svc: Svc, device_id: str) -> dict[str, Any]:
    _known_device(svc, device_id)
    shadow = svc.shadow.get(device_id)
    state = shadow.get("state", {})
    reported = dict(state.get("reported", {}))
    return {
        "desired": state.get("desired", {}),
        "reported": {k: v for k, v in reported.items() if k not in ("available_classes", "stats")},
        "delta": state.get("delta", {}),
        "available_classes": reported.get("available_classes", []),
        "config_errors": reported.get("config_errors"),
        "status": device_status(shadow),
        "version": shadow.get("version"),
    }


@app.patch("/api/devices/{device_id}/config", dependencies=[Admin])
def update_config(svc: Svc, device_id: str, patch: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    _known_device(svc, device_id)
    try:
        clean = check_config_patch(patch)
    except ConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not clean:
        raise HTTPException(422, "empty update")
    svc.shadow.set_desired(device_id, clean)
    svc._cooldown_cache.pop(device_id, None)
    return {"desired": clean}


# -- live stream ----------------------------------------------------------------------------


@app.websocket("/ws/ingest/{device_id}")
async def ws_ingest(ws: WebSocket, device_id: str) -> None:
    svc = get_services()
    if device_id not in svc.settings.device_ids or not _token_ok(
        _bearer(ws.headers.get("authorization")), svc.settings.device_token
    ):
        await ws.close(code=4401)
        return
    await ws.accept()
    try:
        await svc.hub.run_device(device_id, ws)
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/view/{device_id}")
async def ws_view(ws: WebSocket, device_id: str, token: str | None = None) -> None:
    svc = get_services()
    if device_id not in svc.settings.device_ids or not _token_ok(token, svc.settings.admin_token):
        await ws.close(code=4401)
        return
    await ws.accept()
    await svc.hub.run_viewer(device_id, ws)


@app.get("/api/devices/{device_id}/stream", dependencies=[Admin])
def stream_status(svc: Svc, device_id: str, request: Request) -> dict[str, Any]:
    _known_device(svc, device_id)
    return svc.hub.status(device_id)
