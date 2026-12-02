"use client";

import { CalendarDays, Cctv, Clock, Film, Flag, History, LayoutDashboard, LayoutGrid, Layers, List, Timer, TimerReset } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import { ClipInspector } from "@/components/ClipInspector";
import { Icon } from "@/components/Icons";
import { Scene } from "@/components/Scene";
import { useShell } from "@/components/Shell";
import { SideNav } from "@/components/SideNav";
import type { ClipDetail, ClipRow } from "@/lib/api";
import { getJSON, postJSON } from "@/lib/api";
import { firstSentence, n, time } from "@/lib/format";
import { useKeys, usePoll } from "@/lib/hooks";
import { activityVar, hintFor, hintVar, VIEW_EVENT } from "@/lib/meaning";

type Hit = { chunk_id: number; camera_id: string; camera_name: string; started_at: string; duration_s: number; summary: string | null;
  activity_level: string | null; motion_source: string | null; unusual: unknown[]; score: number; motion_peak: number };

const RANGES: [string, number | null, typeof Timer][] = [["Last 15 minutes", 15, TimerReset], ["Last hour", 60, Timer], ["Last 4 hours", 240, Clock],
  ["Last 24 hours", 1440, CalendarDays], ["All time", null, History]];

function ClipsInner() {
  const params = useSearchParams();
  const router = useRouter();
  const { status } = useShell();
  const [camera, setCamera] = useState("");
  const [queue, setQueue] = useState<"all" | "flagged">("all");
  const [range, setRange] = useState<number | null>(null);
  const [query, setQuery] = useState(params.get("q") ?? "");
  const [results, setResults] = useState<ClipRow[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [clip, setClip] = useState<ClipDetail | null>(null);
  const [view, setViewState] = useState<"list" | "grid">("list");
  const [limit, setLimit] = useState(200);
  const selected = params.get("id") ? Number(params.get("id")) : null;
  useEffect(() => {
    const fromUrl = params.get("view");
    if (fromUrl === "grid" || fromUrl === "list") { setViewState(fromUrl); return; }
    try { const v = localStorage.getItem("vr.clipsView"); if (v === "grid" || v === "list") setViewState(v); } catch { /* ignore */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const setView = (v: "list" | "grid") => { setViewState(v); try { localStorage.setItem("vr.clipsView", v); } catch { /* ignore */ } };

  const listUrl = `/api/console/clips?limit=${limit}${camera ? `&camera=${camera}` : ""}${queue === "flagged" ? "&flagged=true" : ""}${range ? `&minutes=${range}` : ""}`;
  const { data } = usePoll<{ counts: { all: number; flagged: number }; rows: ClipRow[] }>(listUrl, 15_000);
  const rows = results ?? data?.rows ?? [];

  const runSearch = async (q: string) => {
    if (!q.trim()) { setResults(null); return; }
    setSearching(true);
    try {
      const r = await postJSON<{ hits: Hit[] }>("/api/search", { query: q, cameras: camera ? [camera] : null, limit: 40 });
      setResults(r.hits.map((h) => ({ id: h.chunk_id, camera_id: h.camera_id, camera_name: h.camera_name, timezone: "Asia/Kolkata",
        started_at: h.started_at, duration_s: h.duration_s, motion_peak: h.motion_peak, summary: h.summary, activity_level: h.activity_level,
        motion_source: h.motion_source, unusual: h.unusual?.length ?? 0, score: h.score, candidate: false, alert_id: null, alert_status: null,
        actors: [], people: 0 })));
    } finally { setSearching(false); }
  };
  useEffect(() => { if (params.get("q")) runSearch(params.get("q")!); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  useEffect(() => {
    if (!selected) { setClip(null); return; }
    let live = true;
    getJSON<ClipDetail>(`/api/console/clips/${selected}`).then((c) => live && setClip(c)).catch(() => live && setClip(null));
    return () => { live = false; };
  }, [selected]);

  const select = (id: number | null) => {
    const p = new URLSearchParams(params.toString());
    if (id) p.set("id", String(id)); else p.delete("id");
    router.replace(`/clips?${p.toString()}`, { scroll: false });
  };
  const idx = useMemo(() => rows.findIndex((r) => r.id === selected), [rows, selected]);
  useKeys({
    j: () => select(rows[Math.min(idx + 1, rows.length - 1)]?.id ?? null),
    k: () => select(rows[Math.max(idx - 1, 0)]?.id ?? null),
    Escape: () => select(null),
  }, [rows, idx, params]);

  const cams = status?.cameras ?? [];
  const nav = (
    <SideNav title="Clips" subtitle="Every recorded clip, analysed" icon={Film} sections={[
      { label: "Queue", items: [
        { key: "all", label: "All clips", icon: Layers, active: queue === "all" && !results, count: data ? n(data.counts.all) : null, countTone: "muted",
          onClick: () => { setQueue("all"); setResults(null); } },
        { key: "flagged", label: "Flagged", icon: Flag, active: queue === "flagged" && !results, count: data?.counts.flagged ?? null, countTone: "sig",
          onClick: () => { setQueue("flagged"); setResults(null); } },
      ] },
      { label: "Cameras", items: [
        { key: "", label: "All cameras", icon: LayoutDashboard, active: camera === "", onClick: () => setCamera("") },
        ...cams.map((c) => ({ key: c.id, label: c.name, icon: Cctv, active: camera === c.id, onClick: () => setCamera(c.id),
          dot: !c.enabled ? "var(--neutral)" : c.online ? "var(--ok)" : "var(--bad)" })),
      ] },
      { label: "Time range", items: RANGES.map(([l, v, ico]) => ({ key: l, label: l, icon: ico, active: range === v, onClick: () => setRange(v) })) },
      { label: "Display", items: [
        { key: "list", label: "List", icon: List, active: view === "list", onClick: () => setView("list") },
        { key: "grid", label: "Grid", icon: LayoutGrid, active: view === "grid", onClick: () => setView("grid") },
      ] },
    ]} />
  );
  return (
    <>
    {nav}
    <div className={`main split${clip ? " with-inspector" : ""}`}>
      <div className="column">
        <section className="column panel" aria-label="Clip ledger" style={{ flex: clip && view === "list" ? "0 0 52%" : 1, minHeight: 0 }}>
          <div className="toolbar">
            <form className="searchbar" onSubmit={(e) => { e.preventDefault(); runSearch(query); }}>
              <Icon name="search" />
              <input value={query} onChange={(e) => setQuery(e.target.value)}
                placeholder="Search what happened, e.g. person carrying a box" aria-label="Search clips" />
              {results && <button className="chip" type="button" onClick={() => { setResults(null); setQuery(""); }}>Clear</button>}
              <button className="btn sig sm" type="submit" disabled={searching}>{searching ? "Searching" : "Search"}</button>
            </form>
            <span className="grow" />
            <span className="kbd">{results ? `${results.length} best matches · video + caption + text, reranked`
              : `${queue === "flagged" ? "Flagged" : "All"} · ${camera ? cams.find((c) => c.id === camera)?.name ?? camera : "all cameras"} · ${RANGES.find(([, v]) => v === range)?.[0].toLowerCase()} · newest first`}</span>
          </div>
          {view === "grid" ? (
            <div className="clipgrid">
              {rows.map((r) => {
                const review = r.unusual > 0 || r.candidate || (r.alert_status && r.alert_status !== "dismissed");
                return (
                  <button key={r.id} className="clipcard" aria-selected={r.id === selected} onClick={() => select(r.id)}>
                    <div className="img">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      {r.thumb_url ? <img src={r.thumb_url} alt="" loading="lazy" /> : <div className="placeholder">Processing…</div>}
                      <div className="tl">
                        <span className="tag"><span className="swatch" style={{ background: activityVar(r.activity_level) }} />{r.activity_level ?? "…"}</span>
                        {review && <span className="tag" style={{ color: "var(--sigt)", fontWeight: 600 }}><span className="dot" style={{ background: "var(--sig)", width: 7, height: 7 }} />Review</span>}
                        {(r.events ?? []).filter((e, i, a) => a.indexOf(e) === i).map((e) => (
                          <span key={e} className="tag" style={{ color: "var(--bad)", fontWeight: 600 }}>{VIEW_EVENT[e] ?? e}</span>))}
                      </div>
                      <span className="br tag">{n(r.duration_s, 0)} s</span>
                    </div>
                    <div className="meta2"><span><span className="mono">{r.id}</span> · {time(r.started_at, r.timezone)}</span><span>{r.camera_name}</span></div>
                    <div className="sum">{r.summary ?? <span className="t3">Analysing…</span>}</div>
                    <div className="actors">{r.actors.slice(0, 3).map((a) => (
                      <span key={a} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                        <span className="swatch" style={{ background: hintVar[hintFor(a)] }} />{a}{a === "person" && r.people > 1 ? ` ×${r.people}` : ""}</span>))}</div>
                  </button>
                );
              })}
              {!rows.length && <div className="placeholder">{data || results ? "No clips match." : "Loading…"}</div>}
              {!results && data && rows.length >= limit && <div className="more" style={{ gridColumn: "1 / -1" }}><button className="chip" onClick={() => setLimit((l) => l + 200)}>Load more</button></div>}
            </div>
          ) : (
          <div className="ledger">
            <table>
              <colgroup>
                <col style={{ width: 70 }} /><col style={{ width: 86 }} /><col style={{ width: 128 }} /><col />
                <col style={{ width: 150 }} /><col style={{ width: 80 }} /><col style={{ width: 70 }} /><col style={{ width: 96 }} />
              </colgroup>
              <thead><tr><th>Clip</th><th>Time</th><th>Camera</th><th>What happened</th><th>Actors</th><th className="num">Motion</th><th className="num">Length</th><th>Review</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id} aria-selected={r.id === selected} onClick={() => select(r.id)}>
                    <td className="idc">{r.id}</td>
                    <td className="idc">{time(r.started_at, r.timezone)}</td>
                    <td>{r.camera_name}</td>
                    <td title={r.summary ?? ""}>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                        <span className="swatch" style={{ background: activityVar(r.activity_level) }} title={`${r.activity_level ?? "unknown"} activity`} />
                        {r.summary ? firstSentence(r.summary, 160) : <span className="t3">Analysing…</span>}
                      </span>
                    </td>
                    <td>{r.actors.slice(0, 3).map((a) => (
                      <span key={a} style={{ display: "inline-flex", alignItems: "center", gap: 5, marginRight: 8 }}>
                        <span className="swatch" style={{ background: hintVar[hintFor(a)] }} />{a}{a === "person" && r.people > 1 ? ` ×${r.people}` : ""}</span>))}</td>
                    <td className="num">{n(r.motion_peak, 3)}</td>
                    <td className="num">{n(r.duration_s, 0)} s</td>
                    <td>{(r.unusual > 0 || r.candidate || (r.alert_status && r.alert_status !== "dismissed")) ? <span className="review">Review</span> : ""}
                      {(r.events ?? []).length > 0 && <span style={{ color: "var(--bad)", fontWeight: 600, fontSize: 12, marginLeft: 6 }} title={(r.events ?? []).join(", ")}>Tamper</span>}</td>
                  </tr>
                ))}
                {!rows.length && <tr><td className="empty" colSpan={8}>{data || results ? "No clips match." : "Loading…"}</td></tr>}
              </tbody>
            </table>
            {!results && data && rows.length >= limit && <div className="more"><button className="chip" onClick={() => setLimit((l) => l + 200)}>Load more</button></div>}
          </div>
          )}
        </section>
        {clip && view === "list" && (
          <>
            <div style={{ height: 1, background: "var(--line)" }} />
            <section className="tile" style={{ flex: 1 }} aria-label="Selected clip">
              <Scene key={clip.id} image={clip.thumbs.find((t) => t.name === "peak")?.url ?? clip.thumbs[0]?.url ?? null}
                video={clip.video_url} entities={clip.entities} label={`Clip ${clip.id}`} />
              <div className="tl"><span className="chip" style={{ cursor: "default" }}>{clip.camera_name}</span>
                <span className="meta">Clip <span className="mono">{clip.id}</span> · peak frame · boxes from the VLM</span></div>
            </section>
          </>
        )}
      </div>
      {clip && <><div className="rule" /><ClipInspector clip={clip} showScene={view === "grid"} onClose={() => select(null)} onNav={(id) => select(id)} /></>}
    </div>
    </>
  );
}

export default function ClipsPage() {
  return <Suspense fallback={<div className="placeholder">Loading…</div>}><ClipsInner /></Suspense>;
}
