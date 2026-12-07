import { useCallback, useEffect, useMemo, useState } from "react";
import { api, type ConfigView, type RuntimeConfig } from "./api";

const DEFAULTS: RuntimeConfig = {
  enabled: true,
  classes: ["person"],
  conf_threshold: 0.5,
  event_timeout_s: 10,
  update_interval_s: 10,
  cooldown_s: 60,
  stream_enabled: true,
  stream_transport: "ws",
  stream_fps: 10,
  stream_quality: 70,
  rotation: 180,
  overlay_timestamp: true,
};

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Remote device configuration through the AWS IoT Device Shadow.
 * "Saved" values are written to shadow.desired; the Pi applies them and echoes them in
 * shadow.reported, so each row shows whether the device has caught up.
 */
export default function SettingsPanel({ deviceId, onSaved }: { deviceId: string; onSaved?: () => void }) {
  const [view, setView] = useState<ConfigView | null>(null);
  const [draft, setDraft] = useState<RuntimeConfig>(DEFAULTS);
  const [dirty, setDirty] = useState(false);
  const [filter, setFilter] = useState("");
  const [message, setMessage] = useState("");

  const load = useCallback(async () => {
    const v = await api<ConfigView>(`/api/devices/${deviceId}/config`);
    setView(v);
    return v;
  }, [deviceId]);

  useEffect(() => {
    load()
      .then((v) => setDraft({ ...DEFAULTS, ...v.reported, ...v.desired }))
      .catch((e) => setMessage(String(e.message ?? e)));
    const t = window.setInterval(() => load().catch(() => {}), 3000);
    return () => window.clearInterval(t);
  }, [load]);

  const effective = useMemo(
    () => ({ ...DEFAULTS, ...(view?.reported ?? {}), ...(view?.desired ?? {}) }) as RuntimeConfig,
    [view],
  );
  const set = <K extends keyof RuntimeConfig>(k: K, v: RuntimeConfig[K]) => {
    setDraft((d) => ({ ...d, [k]: v }));
    setDirty(true);
  };

  const save = async () => {
    const patch: Partial<RuntimeConfig> = {};
    (Object.keys(draft) as (keyof RuntimeConfig)[]).forEach((k) => {
      if (!same(draft[k], effective[k])) (patch as Record<string, unknown>)[k] = draft[k];
    });
    if (!Object.keys(patch).length) {
      setMessage("Nothing changed.");
      return;
    }
    try {
      await api(`/api/devices/${deviceId}/config`, { method: "PATCH", body: JSON.stringify(patch) });
      setMessage(`Sent to device: ${Object.keys(patch).join(", ")}. Waiting for it to report back...`);
      setDirty(false);
      await load();
      onSaved?.();
    } catch (e) {
      setMessage(`Save failed: ${(e as Error).message}`);
    }
  };

  const classes = view?.available_classes ?? [];
  const shown = classes.filter((c) => c.includes(filter.toLowerCase()));
  const toggleClass = (c: string) =>
    set("classes", draft.classes.includes(c) ? draft.classes.filter((x) => x !== c) : [...draft.classes, c].sort());

  const rows: { key: keyof RuntimeConfig; label: string }[] = [
    { key: "enabled", label: "Armed" },
    { key: "classes", label: "Watched objects" },
    { key: "conf_threshold", label: "Confidence threshold" },
    { key: "cooldown_s", label: "Email cooldown (s)" },
    { key: "event_timeout_s", label: "Event ends after (s) unseen" },
    { key: "stream_enabled", label: "Live stream" },
    { key: "stream_transport", label: "Stream transport" },
    { key: "stream_fps", label: "Stream FPS" },
    { key: "stream_quality", label: "JPEG quality" },
    { key: "rotation", label: "Rotation" },
    { key: "overlay_timestamp", label: "Timestamp overlay" },
  ];

  return (
    <div className="settings">
      <div className="row">
        <h2>Device configuration</h2>
        <span className={`pill ${view?.status.online ? "ok" : "bad"}`}>{view?.status.online ? "online" : "offline"}</span>
        <span className="muted">Changes are delivered through the AWS IoT Device Shadow, also if the Pi is offline.</span>
      </div>

      <div className="grid2">
        <section>
          <h3>Detection</h3>
          <label className="switch">
            <input type="checkbox" checked={draft.enabled} onChange={(e) => set("enabled", e.target.checked)} />
            Armed (run detection and send alerts)
          </label>
          <label>
            Confidence threshold: <strong>{draft.conf_threshold.toFixed(2)}</strong>
            <input
              type="range"
              min={0.1}
              max={0.9}
              step={0.05}
              value={draft.conf_threshold}
              onChange={(e) => set("conf_threshold", Number(e.target.value))}
            />
          </label>
          <label>
            Email cooldown per object type (seconds)
            <input
              type="number"
              min={0}
              value={draft.cooldown_s}
              onChange={(e) => set("cooldown_s", Number(e.target.value))}
            />
          </label>
          <label>
            Event ends after the object is unseen for (seconds)
            <input
              type="number"
              min={1}
              value={draft.event_timeout_s}
              onChange={(e) => set("event_timeout_s", Number(e.target.value))}
            />
          </label>

          <h3>Stream</h3>
          <label className="switch">
            <input
              type="checkbox"
              checked={draft.stream_enabled}
              onChange={(e) => set("stream_enabled", e.target.checked)}
            />
            Live stream enabled
          </label>
          <label>
            Transport
            <select
              value={draft.stream_transport}
              onChange={(e) => set("stream_transport", e.target.value as RuntimeConfig["stream_transport"])}
            >
              <option value="ws">WebSocket JPEG (via backend)</option>
              <option value="rtsp">RTSP to MediaMTX (WebRTC playback)</option>
            </select>
          </label>
          <label>
            FPS: <strong>{draft.stream_fps}</strong>
            <input
              type="range"
              min={1}
              max={20}
              value={draft.stream_fps}
              onChange={(e) => set("stream_fps", Number(e.target.value))}
            />
          </label>
          <label>
            JPEG quality: <strong>{draft.stream_quality}</strong>
            <input
              type="range"
              min={20}
              max={95}
              step={5}
              value={draft.stream_quality}
              onChange={(e) => set("stream_quality", Number(e.target.value))}
            />
          </label>
          <label>
            Rotation
            <select
              value={draft.rotation}
              onChange={(e) => set("rotation", Number(e.target.value) as RuntimeConfig["rotation"])}
            >
              {[0, 90, 180, 270].map((r) => (
                <option key={r} value={r}>
                  {r} degrees
                </option>
              ))}
            </select>
          </label>
          <label className="switch">
            <input
              type="checkbox"
              checked={draft.overlay_timestamp}
              onChange={(e) => set("overlay_timestamp", e.target.checked)}
            />
            Burn capture time into video (latency measurement)
          </label>
        </section>

        <section>
          <h3>Watched objects ({draft.classes.length} selected)</h3>
          <div className="chips">
            {draft.classes.map((c) => (
              <button key={c} className="chip on" onClick={() => toggleClass(c)} title="remove">
                {c} x
              </button>
            ))}
          </div>
          {classes.length ? (
            <>
              <input placeholder="Search classes..." value={filter} onChange={(e) => setFilter(e.target.value)} />
              <div className="classgrid">
                {shown.map((c) => (
                  <label key={c} className="check">
                    <input type="checkbox" checked={draft.classes.includes(c)} onChange={() => toggleClass(c)} />
                    {c}
                  </label>
                ))}
              </div>
            </>
          ) : (
            <p className="muted">The class list appears once the device has connected and reported its model.</p>
          )}
        </section>
      </div>

      <div className="row">
        <button className="primary" onClick={save} disabled={!dirty}>
          Save to device
        </button>
        {message && <span className="muted">{message}</span>}
      </div>
      {view?.config_errors && (
        <div className="error">
          Device rejected:{" "}
          {Object.entries(view.config_errors)
            .map(([k, v]) => `${k} (${v})`)
            .join(", ")}
        </div>
      )}

      <h3>Desired vs reported</h3>
      <table className="events">
        <thead>
          <tr>
            <th>Setting</th>
            <th>Desired (web app)</th>
            <th>Reported (device)</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ key, label }) => {
            const d = view?.desired[key];
            const r = view?.reported[key];
            const pending = d !== undefined && !same(d, r);
            return (
              <tr key={key}>
                <td>{label}</td>
                <td>{d === undefined ? <span className="muted">-</span> : JSON.stringify(d)}</td>
                <td>{r === undefined ? <span className="muted">-</span> : JSON.stringify(r)}</td>
                <td>{pending ? <span className="pill warn">pending</span> : <span className="pill ok">in sync</span>}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
