import { useCallback, useEffect, useState } from "react";
import { ApiError, CONFIG, api, clearToken, getToken, setToken, type ConfigView, type Device } from "./api";
import EventsPanel from "./EventsPanel";
import LiveView from "./LiveView";
import SettingsPanel from "./SettingsPanel";

type Tab = "live" | "events" | "settings";

function Login({ onLogin }: { onLogin: () => void }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setToken(value.trim());
    try {
      await api("/api/devices");
      onLogin();
    } catch (err) {
      clearToken();
      setError(err instanceof ApiError && err.status === 401 ? "Wrong access token" : String(err));
    }
  };
  return (
    <form className="login" onSubmit={submit}>
      <h1>Intrusion Detection</h1>
      <p className="muted">Enter the dashboard access token.</p>
      <input type="password" value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
      <button className="primary" type="submit">
        Sign in
      </button>
      {error && <div className="error">{error}</div>}
    </form>
  );
}

function StatusBar({ device }: { device: Device | null }) {
  if (!device) return null;
  const s = device.stats ?? {};
  return (
    <div className="status">
      <span className={`pill ${device.online ? "ok" : "bad"}`}>{device.online ? "device online" : "device offline"}</span>
      {s.loop_fps !== undefined && <span>{s.loop_fps} fps</span>}
      {s.infer_ms != null && <span>YOLO {s.infer_ms} ms/frame</span>}
      {s.cpu_temp_c != null && <span>CPU {s.cpu_temp_c} C</span>}
      {s.rss_mb != null && <span>RAM {s.rss_mb} MB</span>}
      <span>stream {device.stream.device_connected ? "connected" : "idle"}</span>
      {!!s.open_events?.length && <span className="pill bad">intrusion: {s.open_events.join(", ")}</span>}
    </div>
  );
}

export default function App() {
  const params = new URLSearchParams(window.location.search);
  const [authed, setAuthed] = useState(!!getToken());
  const [tab, setTab] = useState<Tab>(params.get("event") ? "events" : "live");
  const deviceId = params.get("device") ?? CONFIG.deviceId;
  const [device, setDevice] = useState<Device | null>(null);
  const [transport, setTransport] = useState<"ws" | "rtsp">("ws");

  const refresh = useCallback(async () => {
    try {
      const devices = await api<Device[]>("/api/devices");
      setDevice(devices.find((d) => d.device_id === deviceId) ?? null);
      const cfg = await api<ConfigView>(`/api/devices/${deviceId}/config`);
      setTransport((cfg.reported.stream_transport ?? cfg.desired.stream_transport ?? "ws") as "ws" | "rtsp");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        setAuthed(false);
      }
    }
  }, [deviceId]);

  useEffect(() => {
    if (!authed) return;
    refresh();
    const t = window.setInterval(refresh, 5000);
    return () => window.clearInterval(t);
  }, [authed, refresh]);

  if (!authed) return <Login onLogin={() => setAuthed(true)} />;

  return (
    <div className="app">
      <header>
        <h1>Intrusion Detection</h1>
        <span className="muted">camera {deviceId}</span>
        <nav>
          {(["live", "events", "settings"] as Tab[]).map((t) => (
            <button key={t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
              {t === "live" ? "Live view" : t === "events" ? "Events" : "Settings"}
            </button>
          ))}
          <button
            onClick={() => {
              clearToken();
              setAuthed(false);
            }}
          >
            Sign out
          </button>
        </nav>
      </header>
      <StatusBar device={device} />
      <main>
        {tab === "live" && <LiveView key={transport} deviceId={deviceId} transport={transport} />}
        {tab === "events" && <EventsPanel deviceId={deviceId} highlight={params.get("event")} />}
        {tab === "settings" && <SettingsPanel deviceId={deviceId} onSaved={refresh} />}
      </main>
    </div>
  );
}
