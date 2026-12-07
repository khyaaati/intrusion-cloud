import { useEffect, useRef, useState } from "react";
import { CONFIG, WS_API, getToken, measureClockOffset } from "./api";

/**
 * Live stream viewer.
 *
 * - WebSocket transport: binary frames [8-byte big-endian capture ms][JPEG] drawn on a canvas.
 *   Latency per frame = (browser clock + server offset) - capture time; the Pi and the backend are
 *   NTP-synced, so this approximates camera-to-screen latency (excluding sensor exposure).
 * - RTSP/MediaMTX transport: WebRTC playback through WHEP. Latency is measured visually: the Pi burns
 *   its capture time into each frame and this page shows the synced clock next to the video, so a
 *   screenshot gives both numbers.
 */
export default function LiveView({ deviceId, transport }: { deviceId: string; transport: "ws" | "rtsp" }) {
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    measureClockOffset().then(setOffset).catch(() => setOffset(0));
  }, []);

  return (
    <div className="live">
      {transport === "ws" ? (
        <WsPlayer deviceId={deviceId} offset={offset} />
      ) : (
        <WhepPlayer deviceId={deviceId} />
      )}
      <SyncedClock offset={offset} />
    </div>
  );
}

function SyncedClock({ offset }: { offset: number }) {
  const [now, setNow] = useState(Date.now() + offset);
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      setNow(Date.now() + offset);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [offset]);
  const d = new Date(now);
  const text = `${d.toLocaleTimeString([], { hour12: false })}.${String(d.getMilliseconds()).padStart(3, "0")}`;
  return (
    <div className="clock" title="Server-synced clock: compare with the timestamp burned into the video">
      viewer clock <strong>{text}</strong> (offset {offset.toFixed(0)} ms)
    </div>
  );
}

function percentile(values: number[], p: number) {
  if (!values.length) return NaN;
  const s = [...values].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor((p / 100) * s.length))];
}

function WsPlayer({ deviceId, offset }: { deviceId: string; offset: number }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const offsetRef = useRef(offset);
  offsetRef.current = offset;
  const [state, setState] = useState("connecting");
  const [metrics, setMetrics] = useState({ fps: 0, last: NaN, p50: NaN, p95: NaN, kbps: 0 });

  useEffect(() => {
    let ws: WebSocket | null = null;
    let closed = false;
    let retry: number | undefined;
    const latencies: number[] = [];
    let frames = 0;
    let bytes = 0;
    let last = NaN;
    let decoding = false;

    const timer = window.setInterval(() => {
      setMetrics({
        fps: frames,
        last,
        p50: percentile(latencies, 50),
        p95: percentile(latencies, 95),
        kbps: Math.round((bytes * 8) / 1000),
      });
      frames = 0;
      bytes = 0;
    }, 1000);

    const connect = () => {
      ws = new WebSocket(`${WS_API}/ws/view/${deviceId}?token=${encodeURIComponent(getToken())}`);
      ws.binaryType = "arraybuffer";
      ws.onopen = () => setState("waiting for frames");
      ws.onclose = (ev) => {
        setState(ev.code === 4401 ? "unauthorized" : "disconnected - retrying");
        if (!closed && ev.code !== 4401) retry = window.setTimeout(connect, 2000);
      };
      ws.onmessage = async (ev) => {
        const buf = ev.data as ArrayBuffer;
        bytes += buf.byteLength;
        if (decoding) return; // still drawing the previous frame: drop this one (newest wins)
        decoding = true;
        try {
          const captureMs = Number(new DataView(buf).getBigUint64(0));
          const bitmap = await createImageBitmap(new Blob([buf.slice(8)], { type: "image/jpeg" }));
          const c = canvas.current;
          if (c) {
            if (c.width !== bitmap.width || c.height !== bitmap.height) {
              c.width = bitmap.width;
              c.height = bitmap.height;
            }
            c.getContext("2d")!.drawImage(bitmap, 0, 0);
          }
          bitmap.close();
          last = Date.now() + offsetRef.current - captureMs;
          latencies.push(last);
          if (latencies.length > 300) latencies.shift();
          frames++;
          setState("live");
        } finally {
          decoding = false;
        }
      };
    };
    connect();
    return () => {
      closed = true;
      window.clearInterval(timer);
      window.clearTimeout(retry);
      ws?.close();
    };
  }, [deviceId]);

  const fmt = (v: number) => (Number.isFinite(v) ? `${v.toFixed(0)} ms` : "-");
  return (
    <div>
      <canvas ref={canvas} className="video" width={480} height={360} />
      <div className="metrics">
        <span className={`pill ${state === "live" ? "ok" : "warn"}`}>{state}</span>
        <span>WebSocket JPEG</span>
        <span>{metrics.fps} fps</span>
        <span>{metrics.kbps} kbit/s</span>
        <span>
          latency now {fmt(metrics.last)} / median {fmt(metrics.p50)} / p95 {fmt(metrics.p95)}
        </span>
      </div>
    </div>
  );
}

/** Minimal WHEP (WebRTC-HTTP Egress Protocol) client for MediaMTX. */
function WhepPlayer({ deviceId }: { deviceId: string }) {
  const video = useRef<HTMLVideoElement>(null);
  const [state, setState] = useState("connecting");
  const base = (CONFIG.mediamtxUrl ?? "").replace(/\/$/, "");

  useEffect(() => {
    if (!base) {
      setState("MEDIAMTX_URL not configured");
      return;
    }
    const pc = new RTCPeerConnection({ iceServers: [{ urls: "stun:stun.l.google.com:19302" }] });
    pc.addTransceiver("video", { direction: "recvonly" });
    pc.ontrack = (ev) => {
      if (video.current) video.current.srcObject = ev.streams[0];
      setState("live");
    };
    pc.onconnectionstatechange = () => setState(pc.connectionState);
    (async () => {
      try {
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        const res = await fetch(`${base}/${deviceId}/whep`, {
          method: "POST",
          headers: { "Content-Type": "application/sdp" },
          body: offer.sdp,
        });
        if (!res.ok) throw new Error(`WHEP ${res.status}`);
        await pc.setRemoteDescription({ type: "answer", sdp: await res.text() });
      } catch (err) {
        setState(String(err));
      }
    })();
    return () => pc.close();
  }, [base, deviceId]);

  return (
    <div>
      <video ref={video} className="video" autoPlay muted playsInline />
      <div className="metrics">
        <span className={`pill ${state === "live" || state === "connected" ? "ok" : "warn"}`}>{state}</span>
        <span>WebRTC via MediaMTX (latency: compare burned-in time with the viewer clock)</span>
      </div>
    </div>
  );
}
