import { useCallback, useEffect, useState } from "react";
import { api, snapshotUrl, type IntrusionEvent } from "./api";

const fmtTime = (s: number) => new Date(s * 1000).toLocaleString([], { hour12: false });

function Notified({ e }: { e: IntrusionEvent }) {
  if (e.notified) return <span className="pill ok">email sent</span>;
  if (e.notify_reason === "cooldown") return <span className="pill muted">cooldown</span>;
  if (e.notify_reason === "error") return <span className="pill bad">email failed</span>;
  return <span className="pill muted">pending</span>;
}

export default function EventsPanel({ deviceId, highlight }: { deviceId: string; highlight?: string | null }) {
  const [events, setEvents] = useState<IntrusionEvent[]>([]);
  const [error, setError] = useState("");
  const [zoom, setZoom] = useState<IntrusionEvent | null>(null);

  const load = useCallback(() => {
    api<IntrusionEvent[]>(`/api/devices/${deviceId}/events?limit=100`)
      .then((ev) => {
        setEvents(ev);
        setError("");
      })
      .catch((err) => setError(String(err.message ?? err)));
  }, [deviceId]);

  useEffect(() => {
    load();
    const t = window.setInterval(load, 5000);
    return () => window.clearInterval(t);
  }, [load]);

  const ack = async (e: IntrusionEvent) => {
    await api(`/api/devices/${deviceId}/events/${e.event_id}/ack`, { method: "POST" });
    load();
  };

  const open = events.filter((e) => e.status === "open").length;
  return (
    <div>
      <div className="row">
        <h2>Intrusion events</h2>
        <span className="muted">
          {events.length} recorded, {open} ongoing. One row per intrusion (not per frame); emails respect the cooldown.
        </span>
      </div>
      {error && <div className="error">{error}</div>}
      <table className="events">
        <thead>
          <tr>
            <th>Snapshot</th>
            <th>Started</th>
            <th>Object</th>
            <th>Duration</th>
            <th>Max conf.</th>
            <th>Tracks</th>
            <th>Status</th>
            <th>Email</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {events.map((e) => (
            <tr key={e.event_id} className={e.event_id === highlight ? "highlight" : e.acknowledged ? "acked" : ""}>
              <td>
                <img
                  className="thumb"
                  src={snapshotUrl(e)}
                  alt=""
                  loading="lazy"
                  onClick={() => setZoom(e)}
                  onError={(ev) => ((ev.target as HTMLImageElement).style.visibility = "hidden")}
                />
              </td>
              <td>{fmtTime(e.first_seen)}</td>
              <td>
                <strong>{e.class}</strong>
              </td>
              <td>
                {e.status === "open"
                  ? `${Math.round(Date.now() / 1000 - e.first_seen)} s (ongoing)`
                  : `${Math.round(e.duration_s ?? e.last_seen - e.first_seen)} s`}
              </td>
              <td>{Math.round(e.max_conf * 100)}%</td>
              <td>{e.distinct_tracks ?? 1}</td>
              <td>
                <span className={`pill ${e.status === "open" ? "bad" : "muted"}`}>{e.status}</span>
              </td>
              <td>
                <Notified e={e} />
              </td>
              <td>
                {e.acknowledged ? (
                  <span className="muted">acknowledged</span>
                ) : (
                  <button onClick={() => ack(e)}>Acknowledge</button>
                )}
              </td>
            </tr>
          ))}
          {!events.length && (
            <tr>
              <td colSpan={9} className="muted">
                No events yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {zoom && (
        <div className="modal" onClick={() => setZoom(null)}>
          <img src={snapshotUrl(zoom)} alt="snapshot" />
          <div>
            {zoom.class} at {fmtTime(zoom.first_seen)} (click to close)
          </div>
        </div>
      )}
    </div>
  );
}
