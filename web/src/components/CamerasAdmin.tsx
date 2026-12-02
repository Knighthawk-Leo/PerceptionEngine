"use client";

import { useRef, useState } from "react";
import type { CameraAdmin, CameraStatus } from "@/lib/api";
import { getJSON, postJSON } from "@/lib/api";
import { ago } from "@/lib/format";
import { usePoll } from "@/lib/hooks";
import { Icon } from "./Icons";
import { useShell } from "./Shell";
import { Status } from "./Status";

type Probe = { ok: boolean; error?: string; codec?: string; width?: number; height?: number; fps?: number | null; snapshot?: string | null };
const TIMEZONES = ["Asia/Kolkata", "UTC", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York"];
const gb = (b: number) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);

/** Add, pause, resume and remove cameras. The recorder picks changes up within a few seconds. */
export function CamerasAdmin() {
  const { status, reloadStatus } = useShell();
  const { data: cams, reload } = usePoll<CameraAdmin[]>("/api/console/cameras", 15_000);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<CameraAdmin | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const live = (id: string): CameraStatus | undefined => status?.cameras.find((c) => c.id === id);
  const refresh = () => { reload(); reloadStatus(); setTimeout(() => { reload(); reloadStatus(); }, 8000); };

  const toggle = async (c: CameraAdmin) => {
    setBusy(c.id);
    try { await getJSON(`/api/console/cameras/${c.id}`, { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify({ enabled: !c.enabled }) }); refresh(); }
    finally { setBusy(null); }
  };

  return (
    <section id="cameras">
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
        <p className="sec" style={{ margin: 0 }}>Cameras</p>
        <button className="btn sig sm" onClick={() => setAdding(true)}><Icon name="plus" />Add camera</button>
      </div>
      <div className="card ledger" style={{ overflow: "hidden" }}>
        <table>
          <colgroup><col style={{ width: 170 }} /><col style={{ width: 150 }} /><col /><col style={{ width: 200 }} /><col style={{ width: 120 }} /><col style={{ width: 220 }} /></colgroup>
          <thead><tr><th>Camera</th><th>State</th><th>Stream</th><th>Learning</th><th>Clips</th><th></th></tr></thead>
          <tbody>
            {(cams ?? []).map((c) => {
              const s = live(c.id);
              const pct = s ? Math.min(100, (s.learning.online_hours / s.learning.needed_hours) * 100) : 0;
              return (
                <tr key={c.id} style={{ cursor: "default" }}>
                  <td><b style={{ fontWeight: 600 }}>{c.name}</b><div className="kbd mono">{c.id}</div></td>
                  <td>{!c.enabled ? <Status tone="neutral" icon="pause">Paused</Status>
                    : s?.online ? <Status tone="ok" icon="dot">Recording</Status>
                    : <Status tone="bad" icon="x">Offline</Status>}</td>
                  <td className="mono" style={{ fontSize: 12 }} title={c.rtsp_url}>{c.rtsp_url}<div className="kbd">{c.timezone}{c.clock_masked ? " · clock masked" : ""}{s?.last_clip ? ` · last clip ${ago(s.last_clip)}` : ""}</div></td>
                  <td>{s && <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <div className="progress" style={{ width: 90 }}><span style={{ width: `${pct}%`, background: s.learning.learning ? "var(--t2)" : "var(--ok)" }} /></div>
                    <span className="kbd">{s.learning.online_hours}/{s.learning.needed_hours} h</span></div>}</td>
                  <td>{c.clips.toLocaleString()}<div className="kbd">{gb(c.bytes)}</div></td>
                  <td style={{ textAlign: "right" }}>
                    <button className="chip" disabled={busy === c.id} onClick={() => toggle(c)}><Icon name={c.enabled ? "pause" : "play"} />{c.enabled ? "Pause" : "Resume"}</button>{" "}
                    <button className="chip" onClick={() => setRemoving(c)}><Icon name="trash" />Remove</button>
                  </td>
                </tr>
              );
            })}
            {cams && !cams.length && <tr><td className="empty" colSpan={6}>No cameras yet. Add one to start recording.</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="w" style={{ marginTop: 8 }}>Changes reach the recorder within about 5 seconds: new cameras start recording, paused or removed ones finish their open clip and stop. Passwords in stream URLs are never shown.</p>
      {adding && <AddCamera onClose={() => setAdding(false)} onAdded={() => { setAdding(false); refresh(); }} />}
      {removing && <RemoveCamera cam={removing} onClose={() => setRemoving(null)} onDone={() => { setRemoving(null); refresh(); }} />}
    </section>
  );
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  return (
    <dialog className="modal" ref={(el) => { ref.current = el; if (el && !el.open) el.showModal(); }} onClose={onClose} onCancel={onClose} aria-label={title}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "16px 20px", borderBottom: "1px solid var(--line)" }}>
        <span style={{ font: "600 16px/1.2 var(--font-inter)" }}>{title}</span>
        <button className="ib" aria-label="Close" onClick={onClose}><Icon name="close" /></button>
      </div>
      <div className="modal-body">{children}</div>
    </dialog>
  );
}

function AddCamera({ onClose, onAdded }: { onClose: () => void; onAdded: () => void }) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [tz, setTz] = useState("Asia/Kolkata");
  const [mask, setMask] = useState(true);
  const [probe, setProbe] = useState<Probe | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const test = async () => {
    setTesting(true); setProbe(null);
    try { setProbe(await postJSON<Probe>("/api/console/cameras/probe", { rtsp_url: url })); }
    catch (e) { setProbe({ ok: false, error: (e as Error).message }); }
    finally { setTesting(false); }
  };
  const save = async () => {
    setSaving(true); setErr(null);
    try { await postJSON("/api/console/cameras", { name, rtsp_url: url, timezone: tz, mask_clock: mask }); onAdded(); }
    catch (e) { setErr((e as Error).message); }
    finally { setSaving(false); }
  };
  return (
    <Modal title="Add camera" onClose={onClose}>
      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--t2)" }}>Name
        <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Loading Bay" autoFocus />
      </label>
      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--t2)" }}>Stream URL
        <input className="input mono" value={url} onChange={(e) => { setUrl(e.target.value); setProbe(null); }} placeholder="rtsp://user:password@192.168.0.10:554/stream1" />
      </label>
      <div style={{ display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" }}>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--t2)" }}>Timezone
          <select className="chip" value={tz} onChange={(e) => setTz(e.target.value)} style={{ height: 32 }}>{TIMEZONES.map((t) => <option key={t}>{t}</option>)}</select>
        </label>
        <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, height: 32 }}>
          <input type="checkbox" checked={mask} onChange={(e) => setMask(e.target.checked)} /> Ignore the on-screen clock (top-left)
        </label>
      </div>
      <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
        <button className="btn sm" onClick={test} disabled={testing || url.length < 8}><Icon name="camera" />{testing ? "Connecting…" : "Test connection"}</button>
        {probe?.ok && <Status tone="ok" icon="check">{probe.codec} · {probe.width}×{probe.height}{probe.fps ? ` · ${probe.fps} fps` : ""}</Status>}
        {probe && !probe.ok && <Status tone="bad" icon="x">Could not connect</Status>}
      </div>
      {probe && !probe.ok && <p className="w" style={{ color: "var(--bad)", margin: 0 }}>{probe.error}</p>}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      {probe?.snapshot && <img src={probe.snapshot} alt="Frame from the camera" style={{ width: "100%", borderRadius: 8, border: "1px solid var(--line)" }} />}
      {err && <p className="w" style={{ color: "var(--bad)", margin: 0 }}>Not added: {err}</p>}
      <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
        <button className="btn sm" onClick={onClose}>Cancel</button>
        <button className="btn sig sm" onClick={save} disabled={saving || !name.trim() || url.length < 8}>{saving ? "Adding…" : probe?.ok ? "Add camera" : "Add without testing"}</button>
      </div>
      <p className="w" style={{ margin: 0 }}>The camera starts recording within a few seconds. Its first camera card is learned from its snapshots, and it gets its own 24-hour learning period.</p>
    </Modal>
  );
}

function RemoveCamera({ cam, onClose, onDone }: { cam: CameraAdmin; onClose: () => void; onDone: () => void }) {
  const [mode, setMode] = useState<"keep" | "purge">("keep");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    setBusy(true); setErr(null);
    try { await getJSON(`/api/console/cameras/${cam.id}?purge=${mode === "purge"}`, { method: "DELETE" }); onDone(); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(false); }
  };
  const ok = mode === "keep" || confirm.trim() === cam.name;
  return (
    <Modal title={`Remove ${cam.name}`} onClose={onClose}>
      <label className="radio">
        <input type="radio" name="mode" checked={mode === "keep"} onChange={() => setMode("keep")} />
        <span><b style={{ fontWeight: 600 }}>Stop recording, keep history</b><br />
          <span className="w">Its {cam.clips.toLocaleString()} clips, summaries and knowledge stay searchable. The camera disappears from Live and Settings.</span></span>
      </label>
      <label className="radio">
        <input type="radio" name="mode" checked={mode === "purge"} onChange={() => setMode("purge")} />
        <span><b style={{ fontWeight: 600, color: "var(--bad)" }}>Delete everything</b><br />
          <span className="w">Deletes {cam.clips.toLocaleString()} clips ({gb(cam.bytes)}), their vectors, summaries, patterns, rules, alerts and the knowledge page. This cannot be undone.</span></span>
      </label>
      {mode === "purge" && (
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--t2)" }}>Type <b style={{ color: "var(--t1)" }}>{cam.name}</b> to confirm
          <input className="input" value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={!ok} />
        </label>
      )}
      {err && <p className="w" style={{ color: "var(--bad)", margin: 0 }}>Not removed: {err}</p>}
      <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
        <button className="btn sm" onClick={onClose}>Cancel</button>
        <button className="btn sm" disabled={busy || !ok} onClick={go}
          style={mode === "purge" ? { borderColor: "var(--bad)", color: "var(--bad)" } : undefined}>
          <Icon name="trash" />{busy ? "Removing…" : mode === "purge" ? "Delete camera and data" : "Remove camera"}</button>
      </div>
    </Modal>
  );
}
