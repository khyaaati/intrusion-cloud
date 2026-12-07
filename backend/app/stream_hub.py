"""In-memory WebSocket relay for the live video stream.

Device -> ``/ws/ingest/{device_id}``: binary messages ``[8-byte big-endian capture ms][JPEG]``.
Browser -> ``/ws/view/{device_id}``: receives the same binary messages.

Design points:
* only the newest frame is kept per device; a slow viewer skips frames instead of buffering them
  (each viewer has a 1-slot queue), so one bad connection never adds latency for others
* the device is told how many viewers are watching (``{"viewers": n}``) and stops sending when 0
* in-memory state means the backend runs as a single task (ECS desired count 1), which is fine for
  one camera; scaling out would move this to MediaMTX or a pub/sub layer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field

from fastapi import WebSocket

log = logging.getLogger(__name__)


@dataclass(eq=False)  # identity hash so viewers can live in a set
class _Viewer:
    ws: WebSocket
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))


@dataclass
class _Channel:
    device: WebSocket | None = None
    viewers: set[_Viewer] = field(default_factory=set)
    last_frame_at: float = 0.0
    frames_in: int = 0


class StreamHub:
    def __init__(self) -> None:
        self._channels: dict[str, _Channel] = {}

    def _chan(self, device_id: str) -> _Channel:
        return self._channels.setdefault(device_id, _Channel())

    def status(self, device_id: str) -> dict[str, object]:
        ch = self._chan(device_id)
        return {
            "device_connected": ch.device is not None,
            "viewers": len(ch.viewers),
            "last_frame_age_s": round(time.time() - ch.last_frame_at, 2) if ch.last_frame_at else None,
        }

    async def _notify_device(self, ch: _Channel) -> None:
        if ch.device is not None:
            with contextlib.suppress(Exception):
                await ch.device.send_text(json.dumps({"viewers": len(ch.viewers)}))

    # -- device side --------------------------------------------------------------------------

    async def run_device(self, device_id: str, ws: WebSocket) -> None:
        ch = self._chan(device_id)
        if ch.device is not None:  # a reconnecting device replaces a stale connection
            with contextlib.suppress(Exception):
                await ch.device.close(code=4000)
        ch.device = ws
        log.info("device %s connected to stream", device_id)
        await self._notify_device(ch)
        try:
            while True:
                data = await ws.receive_bytes()
                ch.last_frame_at = time.time()
                ch.frames_in += 1
                for viewer in list(ch.viewers):
                    if viewer.queue.full():  # drop the stale frame, keep the newest
                        with contextlib.suppress(asyncio.QueueEmpty):
                            viewer.queue.get_nowait()
                    viewer.queue.put_nowait(data)
        finally:
            if ch.device is ws:
                ch.device = None
            log.info("device %s disconnected from stream", device_id)

    # -- viewer side --------------------------------------------------------------------------

    async def run_viewer(self, device_id: str, ws: WebSocket) -> None:
        ch = self._chan(device_id)
        viewer = _Viewer(ws)
        ch.viewers.add(viewer)
        await self._notify_device(ch)
        sender = asyncio.create_task(self._pump(viewer))
        try:
            while True:  # we only read to detect disconnects (and allow pings)
                await ws.receive_text()
        except Exception:  # noqa: BLE001 - any receive error means the viewer left
            pass
        finally:
            sender.cancel()
            ch.viewers.discard(viewer)
            await self._notify_device(ch)

    @staticmethod
    async def _pump(viewer: _Viewer) -> None:
        with contextlib.suppress(Exception):
            while True:
                await viewer.ws.send_bytes(await viewer.queue.get())
