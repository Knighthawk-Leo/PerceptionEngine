"use client";

import { Cctv, Inbox, LayoutDashboard, Layers, ShieldAlert, ShieldCheck, ShieldOff } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import { Icon } from "@/components/Icons";
import { Scene } from "@/components/Scene";
import { useShell } from "@/components/Shell";
import { SideNav } from "@/components/SideNav";
import { Status } from "@/components/Status";
import type { Alert, ClipDetail } from "@/lib/api";
import { getJSON, postJSON } from "@/lib/api";
import { dayTime, n, time } from "@/lib/format";
import { useKeys, usePoll } from "@/lib/hooks";
import { alertTone, SIGNALS } from "@/lib/meaning";

type AlertRow = Alert & { clip: { camera_name?: string; summary?: string | null; thumb_url?: string | null } };
type Queue = "review" | "confirmed" | "dismissed" | "all";
const needsReview = (a: Alert) => !a.feedback && ["candidate", "review", "confirmed"].includes(a.status);

function AlertsInner() {
  const params = useSearchParams();
  const router = useRouter();
  const { status, reloadStatus } = useShell();
  const [queue, setQueue] = useState<Queue>((params.get("queue") as Queue) || "review");
  const [camera, setCamera] = useState("");
  const { data, reload } = usePoll<AlertRow[]>(`/api/anomalies?limit=300${camera ? `&camera=${camera}` : ""}`, 15_000);
  const all = data ?? [];
  const rows = all.filter((a) => queue === "all" ? true : queue === "review" ? needsReview(a) : queue === "confirmed" ? a.status === "confirmed" : a.status === "dismissed");
  const selected = params.get("id") ? Number(params.get("id")) : null;
  const alert = all.find((a) => a.id === selected) ?? null;

  const select = (id: number | null) => {
    const p = new URLSearchParams(params.toString());
    if (id) p.set("id", String(id)); else p.delete("id");
    router.replace(`/alerts?${p.toString()}`, { scroll: false });
  };
  const idx = useMemo(() => rows.findIndex((r) => r.id === selected), [rows, selected]);
  useKeys({
    j: () => select(rows[Math.min(idx + 1, rows.length - 1)]?.id ?? null),
    k: () => select(rows[Math.max(idx - 1, 0)]?.id ?? null),
    Escape: () => select(null),
  }, [rows, idx, params]);

  const counts = { review: all.filter(needsReview).length, confirmed: all.filter((a) => a.status === "confirmed").length,
    dismissed: all.filter((a) => a.status === "dismissed").length, all: all.length };
  const learning = status?.cameras.some((c) => c.learning.learning);

  const QUEUES = { review: "To review", confirmed: "Confirmed", dismissed: "Dismissed", all: "All alerts" } as const;
  return (
    <>
    <SideNav title="Alerts" subtitle="What the system thinks is not normal" icon={ShieldAlert} sections={[
      { label: "Queues", items: [
        { key: "review", label: "To review", icon: Inbox, active: queue === "review", count: counts.review, countTone: counts.review ? "sig" : "muted", onClick: () => setQueue("review") },
        { key: "confirmed", label: "Confirmed", icon: ShieldCheck, active: queue === "confirmed", count: counts.confirmed, countTone: "muted", onClick: () => setQueue("confirmed") },
        { key: "dismissed", label: "Dismissed", icon: ShieldOff, active: queue === "dismissed", count: counts.dismissed, countTone: "muted", onClick: () => setQueue("dismissed") },
        { key: "all", label: "All alerts", icon: Layers, active: queue === "all", count: counts.all, countTone: "muted", onClick: () => setQueue("all") },
      ] },
      { label: "Cameras", items: [
        { key: "", label: "All cameras", icon: LayoutDashboard, active: camera === "", onClick: () => setCamera("") },
        ...(status?.cameras ?? []).map((c) => ({ key: c.id, label: c.name, icon: Cctv, active: camera === c.id, onClick: () => setCamera(c.id) })),
      ] },
    ]}>
      {learning && <p className="sn-note">Still learning: until a camera has 24 online hours, only clearly visible incidents are raised.</p>}
    </SideNav>
    <div className={`main split${alert ? " with-inspector" : ""}`}>
      <section className="column panel" aria-label="Alert ledger">
        <div className="toolbar">
          <span className="toolbar-title">{QUEUES[queue]}</span>
          <span className="kbd">{rows.length} alert{rows.length === 1 ? "" : "s"}{camera ? ` · ${status?.cameras.find((c) => c.id === camera)?.name ?? camera}` : ""} · newest first</span>
        </div>
        <div className="ledger">
          <table>
            <colgroup><col style={{ width: 64 }} /><col style={{ width: 156 }} /><col style={{ width: 128 }} /><col style={{ width: 140 }} /><col /><col style={{ width: 70 }} /><col style={{ width: 96 }} /></colgroup>
            <thead><tr><th>Alert</th><th>Time</th><th>Camera</th><th>Verdict</th><th>What was flagged</th><th className="num">Score</th><th>Review</th></tr></thead>
            <tbody>
              {rows.map((a) => {
                const t = alertTone(a.status);
                return (
                  <tr key={a.id} aria-selected={a.id === selected} onClick={() => select(a.id)}>
                    <td className="idc">{a.id}</td>
                    <td className="idc">{dayTime(a.started_at)}</td>
                    <td>{a.clip?.camera_name ?? a.camera_id}</td>
                    <td><Status tone={t.tone} icon={t.icon}>{t.label}</Status></td>
                    <td title={a.explanation ?? ""}>{a.category && a.category !== "none" && <b style={{ fontWeight: 600, marginRight: 8 }}>{a.category}</b>}{a.reasons[0]?.explanation}</td>
                    <td className="num">{n(a.score, 2)}</td>
                    <td>{needsReview(a) ? <span className="review">Review</span> : a.feedback ? <span className="t2" style={{ fontSize: 12 }}>{a.feedback === "real" ? "Real" : "Normal"}</span> : ""}</td>
                  </tr>
                );
              })}
              {!rows.length && <tr><td className="empty" colSpan={7}>{data ? (queue === "review" ? "Nothing to review." : "No alerts here.") : "Loading…"}</td></tr>}
            </tbody>
          </table>
        </div>
      </section>
      {alert && <><div className="rule" /><AlertInspector key={alert.id} alert={alert} onClose={() => select(null)}
        onChanged={() => { reload(); reloadStatus(); }} /></>}
    </div>
    </>
  );
}

function AlertInspector({ alert, onClose, onChanged }: { alert: AlertRow; onClose: () => void; onChanged: () => void }) {
  const [clip, setClip] = useState<ClipDetail | null>(null);
  const [refs, setRefs] = useState<ClipDetail[]>([]);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    getJSON<ClipDetail>(`/api/console/clips/${alert.chunk_id}`).then(setClip).catch(() => setClip(null));
    Promise.all((alert.references_ ?? []).map((id) => getJSON<ClipDetail>(`/api/console/clips/${id}`).catch(() => null)))
      .then((r) => setRefs(r.filter(Boolean) as ClipDetail[]));
  }, [alert.chunk_id, alert.references_]);

  const t = alertTone(alert.status);
  const v = alert.verdict;
  const tz = clip?.timezone;
  const send = async (label: "real" | "normal") => {
    setBusy(true); setErr(null);
    try { await postJSON(`/api/anomalies/${alert.id}/feedback`, { label, note: note || null }); onChanged(); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(false); }
  };
  return (
    <aside className="inspector" aria-label={`Alert ${alert.id}`}>
      <div className="insp-head">
        <div style={{ minWidth: 0 }}>
          <div className="insp-title">{alert.category && alert.category !== "none" ? alert.category : SIGNALS[alert.reasons[0]?.signal] ?? "Alert"}</div>
          <div className="insp-meta">Alert {alert.id} · clip <Link className="mono" href={`/clips?id=${alert.chunk_id}`}>{alert.chunk_id}</Link> · {alert.clip?.camera_name ?? alert.camera_id} · {dayTime(alert.started_at, tz)} · score {n(alert.score, 2)}</div>
          <div style={{ display: "flex", gap: 6, marginTop: 10 }}>
            <Status tone={t.tone} icon={t.icon}>{t.label}</Status>
            {alert.severity && <Status tone="neutral" icon="dot">{alert.severity} severity</Status>}
          </div>
        </div>
        <button className="ib" aria-label="Close" title="Close · Esc" onClick={onClose}><Icon name="close" /></button>
      </div>
      <div className="insp-body">
        <div style={{ position: "relative", height: 240, borderRadius: 8, overflow: "hidden", border: "1px solid var(--line)", flex: "none", background: "var(--s0)" }}>
          {clip && <Scene image={clip.thumbs.find((x) => x.name === "peak")?.url ?? null} video={clip.small_url ?? clip.video_url} entities={clip.entities} label="Flagged clip" />}
        </div>

        <div>
          <p className="sec">{alert.status === "candidate" ? "Being checked by the deep model" : "Verdict"}</p>
          <p className="body">{alert.explanation ?? "The deep model is comparing this clip with ordinary clips from the same camera."}</p>
        </div>
        {v?.comparison && (
          <div>
            <p className="sec">Compared with ordinary clips</p>
            <p className="body t2" style={{ fontSize: 13 }}>{v.comparison}</p>
            {v.difference_from_normal && <p className="w" style={{ marginTop: 8 }}>What differs: {v.difference_from_normal}</p>}
          </div>
        )}
        <div>
          <p className="sec">Why it was flagged</p>
          <ol className="trace">
            {alert.reasons.map((r, i) => (
              <li key={i}><b>{SIGNALS[r.signal] ?? r.signal}</b> · {n(r.score, 2)}<br />{r.explanation}
                {r.also_chunks?.length ? <><br /><span className="t3">also clips {r.also_chunks.join(", ")}</span></> : null}</li>
            ))}
          </ol>
        </div>
        {refs.length > 0 && (
          <div>
            <p className="sec">Ordinary clips it was compared with</p>
            <div className="thumbs">
              {refs.map((r) => (
                <Link key={r.id} className="thumb" href={`/clips?id=${r.id}`}>
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={r.thumbs.find((x) => x.name === "peak")?.url ?? r.thumbs[0]?.url} alt="" />
                  <span><span className="mono">{r.id}</span> · {time(r.started_at, r.timezone, false)}</span>
                </Link>
              ))}
            </div>
          </div>
        )}

        <div style={{ borderTop: "1px solid var(--line)", paddingTop: 16 }}>
          <p className="sec">Your call</p>
          {alert.feedback ? (
            <p className="body">You marked this <b>{alert.feedback === "real" ? "a real incident" : "normal"}</b>{alert.feedback_note ? ` — “${alert.feedback_note}”` : ""}{alert.feedback_at ? ` · ${dayTime(alert.feedback_at, tz)}` : ""}.</p>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--t2)" }}>Note (optional)
                <input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. staff moving stock after hours is expected" />
              </label>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <button className="btn sig" disabled={busy} onClick={() => send("real")}>Real incident</button>
                <button className="btn" disabled={busy} onClick={() => send("normal")}>This is normal</button>
              </div>
              {err && <span style={{ color: "var(--bad)", fontSize: 12 }}>Not saved: {err}</span>}
            </div>
          )}
        </div>
        <p className="foot">Your answer becomes fixed knowledge for this camera. Clips that look like one you marked normal are not raised again.</p>
      </div>
    </aside>
  );
}

export default function AlertsPage() {
  return <Suspense fallback={<div className="placeholder">Loading…</div>}><AlertsInner /></Suspense>;
}
