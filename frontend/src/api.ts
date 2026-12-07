// Small typed client for the FastAPI backend.

declare global {
  interface Window {
    APP_CONFIG: { apiUrl: string; deviceId: string; mediamtxUrl?: string };
  }
}

export const CONFIG = window.APP_CONFIG;
export const API = CONFIG.apiUrl.replace(/\/$/, "");
export const WS_API = API.replace(/^http/, "ws");

const TOKEN_KEY = "intrusion.adminToken";
export const getToken = () => localStorage.getItem(TOKEN_KEY) ?? "";
export const setToken = (t: string) => localStorage.setItem(TOKEN_KEY, t);
export const clearToken = () => localStorage.removeItem(TOKEN_KEY);

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${getToken()}`,
      ...(init.headers ?? {}),
    },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, String(detail));
  }
  return res.json() as Promise<T>;
}

export interface Stats {
  loop_fps?: number;
  infer_ms?: number;
  cpu_temp_c?: number;
  rss_mb?: number;
  load1?: number;
  open_events?: string[];
  stream?: { connected: boolean; viewers: number; fps: number; kbps: number } | null;
  ts?: number;
}

export interface Device {
  device_id: string;
  online: boolean;
  last_seen?: number;
  stats: Stats;
  stream: { device_connected: boolean; viewers: number; last_frame_age_s: number | null };
}

export interface IntrusionEvent {
  device_id: string;
  event_id: string;
  class: string;
  status: "open" | "closed";
  first_seen: number;
  last_seen: number;
  max_conf: number;
  duration_s?: number;
  distinct_tracks?: number;
  frames?: number;
  notified?: boolean;
  notify_reason?: "sent" | "cooldown" | "error";
  acknowledged?: boolean;
  snapshot_key?: string;
}

export interface RuntimeConfig {
  enabled: boolean;
  classes: string[];
  conf_threshold: number;
  event_timeout_s: number;
  update_interval_s: number;
  cooldown_s: number;
  stream_enabled: boolean;
  stream_transport: "ws" | "rtsp";
  stream_fps: number;
  stream_quality: number;
  rotation: 0 | 90 | 180 | 270;
  overlay_timestamp: boolean;
}

export interface ConfigView {
  desired: Partial<RuntimeConfig>;
  reported: Partial<RuntimeConfig>;
  delta: Partial<RuntimeConfig>;
  available_classes: string[];
  config_errors: Record<string, string> | null;
  status: { online: boolean; last_seen?: number; stats: Stats };
  version: number;
}

export const snapshotUrl = (e: IntrusionEvent) =>
  `${API}/api/devices/${e.device_id}/events/${e.event_id}/snapshot?token=${encodeURIComponent(getToken())}`;

/** Estimate (server clock - browser clock) in ms, NTP-style, using the best of a few samples. */
export async function measureClockOffset(samples = 5): Promise<number> {
  let best = { rtt: Infinity, offset: 0 };
  for (let i = 0; i < samples; i++) {
    const t0 = Date.now();
    const { now_ms } = await api<{ now_ms: number }>("/api/time");
    const t1 = Date.now();
    if (t1 - t0 < best.rtt) best = { rtt: t1 - t0, offset: now_ms - (t0 + t1) / 2 };
  }
  return best.offset;
}
