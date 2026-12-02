"use client";

import { Activity, Boxes, BrainCircuit, Cpu, Database, Film, Gauge, ScanEye, ShieldCheck, Sparkles, Type, Workflow } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { SideNav } from "@/components/SideNav";
import { getJSON } from "@/lib/api";
import { ago } from "@/lib/format";
import { useSectionSpy } from "@/lib/hooks";

type Lineage = {
  now: string;
  cameras: { id: string; name: string; online: boolean; clips_1h: number; session: { last_seen_at: string } | null }[];
  stages: Record<string, { counts: Record<string, number>; last_done: string | null; model_role: string | null; model: string | null }>;
  stores: Record<string, number | string | null> & { qdrant: Record<string, number> };
  recent: { stage: string; chunk_id: number; camera_id: string; updated_at: string }[];
  kb_tick: { at: string; hours: number; induced: number; pages: number; vocab_chunks: number } | null;
};

const W = 186, H = 100;
type Box = { x: number; y: number; kind: "src" | "stage" | "kb"; title: string };
const BOX: Record<string, Box> = {
  rec: { x: 250, y: 92, kind: "src", title: "Motion recorder" },
  proxy: { x: 470, y: 92, kind: "stage", title: "proxy" },
  analyze: { x: 690, y: 28, kind: "stage", title: "analyze" },
  embed_video: { x: 690, y: 152, kind: "stage", title: "embed_video" },
  embed_dynamics: { x: 690, y: 276, kind: "stage", title: "embed_dynamics" },
  embed_text: { x: 910, y: 28, kind: "stage", title: "embed_text" },
  score: { x: 1124, y: 28, kind: "stage", title: "score" },
  verify: { x: 1124, y: 152, kind: "stage", title: "verify" },
  facts: { x: 1124, y: 430, kind: "kb", title: "Facts" },
  vocab: { x: 910, y: 430, kind: "kb", title: "Vocabulary" },
  summ: { x: 690, y: 430, kind: "kb", title: "Hour / day summaries" },
  items: { x: 470, y: 430, kind: "kb", title: "Patterns & rules" },
  pages: { x: 250, y: 430, kind: "kb", title: "Knowledge pages" },
  ask: { x: 30, y: 430, kind: "src", title: "Ask · operators" },
};
const EDGES: [string, string, string?][] = [
  ["rec", "proxy"], ["proxy", "analyze"], ["proxy", "embed_video"], ["proxy", "embed_dynamics"], ["analyze", "embed_text"],
  ["embed_text", "score"], ["score", "verify", "candidates"], ["verify", "facts", "observations · scores · alerts"],
  ["facts", "vocab"], ["vocab", "summ"], ["summ", "items"], ["items", "pages"], ["pages", "ask"],
];

function path(A: Box, B: Box): string {
  let x1, y1, x2, y2;
  if (Math.abs(A.y - B.y) < 20) { x1 = A.x < B.x ? A.x + W : A.x; x2 = A.x < B.x ? B.x : B.x + W; y1 = A.y + H / 2; y2 = B.y + H / 2; }
  else if (Math.abs(A.x - B.x) < 20) { x1 = x2 = A.x + W / 2; y1 = A.y < B.y ? A.y + H : A.y; y2 = A.y < B.y ? B.y : B.y + H; }
  else { x1 = A.x + W; y1 = A.y + H / 2; x2 = B.x; y2 = B.y + H / 2; }
  const mx = (x1 + x2) / 2;
  return Math.abs(y1 - y2) < 2 || x1 === x2 ? `M${x1},${y1} L${x2},${y2}` : `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
}
const LOOPS = [
  { id: "items-score", d: `M${470 + W / 2 + 20},${430 + H} L${470 + W / 2 + 20},${430 + H + 26} L1336,${430 + H + 26} L1336,${28 + H / 2} L${1124 + W + 4},${28 + H / 2}` },
  { id: "items-verify", d: `M1336,${152 + H / 2} L${1124 + W + 4},${152 + H / 2}` },
  { id: "ask-items", d: `M${30 + W / 2},${430 + H} L${30 + W / 2},${430 + H + 14} L${470 + 30},${430 + H + 14} L${470 + 30},${430 + H + 4}` },
];
const short = (m: string | null) => (m || "").replace(/^.*\//, "").replace("-Instruct-FP8", "").replace("-FP8", "");

/** CocoIndex-style lineage: every clip flows right through the transforms; knowledge consolidates leftwards and
 *  feeds back into scoring. Arrows animate when data has just moved along them. */
const STAGE_ICON: Record<string, typeof Film> = { proxy: Film, analyze: ScanEye, embed_video: Boxes, embed_dynamics: Activity,
  embed_text: Type, score: Gauge, verify: ShieldCheck };
const SECTIONS = ["lineage", "latest", "maintenance"];

export default function PipelinePage() {
  const [L, setL] = useState<Lineage | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [section, go] = useSectionSpy(SECTIONS, scroller, !!L);
  const [flow, setFlow] = useState<Set<string>>(new Set());
  const prev = useRef<Record<string, number | string | null>>({});

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const d = await getJSON<Lineage>("/api/lineage");
        if (!alive) return;
        const p = prev.current, pulse = new Set<string>();
        const into: Record<string, string> = { proxy: "rec-proxy", analyze: "proxy-analyze", embed_video: "proxy-embed_video",
          embed_dynamics: "proxy-embed_dynamics", embed_text: "analyze-embed_text", score: "embed_text-score", verify: "score-verify" };
        for (const [name, s] of Object.entries(d.stages)) {
          const done = s.counts.done || 0;
          if (p[name] != null && done > (p[name] as number) && into[name]) pulse.add(into[name]);
          p[name] = done;
        }
        const kb: [string, string][] = [["last_observation", "verify-facts"], ["last_vocab", "facts-vocab"], ["last_summary", "vocab-summ"], ["last_item", "summ-items"], ["last_page", "items-pages"]];
        for (const [k, e] of kb) { if (p[k] !== undefined && d.stores[k] !== p[k]) pulse.add(e); p[k] = d.stores[k]; }
        setL(d); setFlow(pulse);
      } catch { /* keep last */ }
    };
    load();
    const t = setInterval(load, 4000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  const stageItems = Object.entries(L?.stages ?? {}).map(([name, s]) => {
    const pend = (s.counts.pending || 0) + (s.counts.running || 0), fail = s.counts.failed || 0;
    return { key: name, label: name.replace("_", " "), icon: STAGE_ICON[name] ?? Cpu, onClick: () => go("lineage"),
      count: pend || null, countTone: "muted" as const,
      dot: fail ? "var(--bad)" : pend ? "var(--warn)" : "var(--ok)",
      meta: `${(s.counts.done || 0).toLocaleString()} done${pend ? ` · ${pend} queued` : ""}${fail ? ` · ${fail} failed` : ""}` };
  });
  const nav = (
    <SideNav title="Pipeline" subtitle="How every clip becomes knowledge" icon={Workflow} sections={[
      { label: "Sections", items: [
        { key: "lineage", label: "Processing lineage", icon: Workflow, active: section === "lineage", onClick: () => go("lineage") },
        { key: "latest", label: "Latest work", icon: Sparkles, active: section === "latest", onClick: () => go("latest") },
        { key: "maintenance", label: "Knowledge maintenance", icon: BrainCircuit, active: section === "maintenance", onClick: () => go("maintenance") },
      ] },
      { label: "Stages", items: stageItems },
      { label: "Stores", items: L ? [
        { key: "clips", label: "Clips", icon: Database, meta: `${Number(L.stores.chunks).toLocaleString()} · ${(Number(L.stores.bytes) / 1e9).toFixed(1)} GB`, onClick: () => go("lineage") },
        { key: "knowledge", label: "Patterns & rules", icon: BrainCircuit, meta: `${L.stores.items} active · ${L.stores.items_retired} retired`, onClick: () => go("maintenance") },
      ] : [] },
    ]} />
  );
  if (!L) return <>{nav}<div className="main"><div className="placeholder">Loading pipeline…</div></div></>;
  const st = L.stores, q = st.qdrant;
  const lines: Record<string, [string, string, string]> = {
    rec: ["CPU · motion-adaptive chunks", `${st.chunks} clips · ${(Number(st.seconds) / 3600).toFixed(1)} h`, `${(Number(st.bytes) / 1e9).toFixed(2)} GB · last ${ago(st.last_chunk as string)}`],
    facts: ["observations · entities · actions", `${st.observations} · ${st.entities} · ${st.actions}`, `last ${ago(st.last_observation as string)}`],
    vocab: ["labels → concepts (embeddings)", `${st.vocab_labels} labels → ${st.vocab_concepts}`, `last new label ${ago(st.last_vocab as string)}`],
    summ: ["stats + written log per camera", `${st.hours} hours · ${st.days} days`, `last ${ago(st.last_summary as string)}`],
    items: ["induced every 3 h / daily", `${st.items} active · ${st.items_retired} retired`, `last change ${ago(st.last_item as string)}`],
    pages: ["data/kb/<camera>.md", `${st.page_versions} versions · ${st.card_versions} cards`, `last ${ago(st.last_page as string)}`],
    ask: ["questions · alerts · feedback", "reads knowledge first", "feedback → fixed knowledge"],
  };
  const writes: Record<string, string> = { proxy: "proxies + thumbs", analyze: `${st.observations} observations`, embed_video: `${q.clip_video} vectors`,
    embed_dynamics: `${q.clip_dynamics} vectors`, embed_text: `${q.clip_text} vectors`, score: `${st.scores} scored`, verify: `${st.anomalies} alerts · ${st.confirmed} conf.` };
  for (const [name, s] of Object.entries(L.stages)) {
    const done = s.counts.done || 0, pend = (s.counts.pending || 0) + (s.counts.running || 0), fail = s.counts.failed || 0;
    const label = name === "score" ? "5 normality signals" : name === "verify" ? `${short(s.model)} vs normal clips` : short(s.model);
    lines[name] = [label || "—", `${done} done${pend ? ` · ${pend} queued` : ""}${fail ? ` · ${fail} failed` : ""}`, `→ ${writes[name] ?? ""} · ${ago(s.last_done)}`];
  }
  const cams = L.cameras.map((c, i) => ({ id: `cam:${c.id}`, box: { x: 30, y: 40 + i * 120, kind: "src" as const, title: c.name }, c }));
  const all: Record<string, Box> = { ...BOX, ...Object.fromEntries(cams.map((c) => [c.id, c.box])) };
  for (const c of cams) lines[c.id] = [c.c.online ? "● recording" : "○ offline", `${c.c.clips_1h} clips last hour`, c.c.session ? `seen ${ago(c.c.session.last_seen_at)}` : ""];
  const stroke = { src: "var(--t3)", stage: "var(--t2)", kb: "var(--ok)" };

  return (
    <>
    {nav}
    <div className="main scroll pad" ref={scroller} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div id="lineage" className="page-head">
        <h1 className="h1">Processing lineage</h1>
        <p className="t2">Every clip flows right through the transforms; knowledge consolidates below and feeds back into scoring. Arrows animate when data has just moved.</p>
      </div>
      <svg viewBox="0 0 1350 580" style={{ flex: "none", width: "100%", height: "auto", background: "var(--s1)", border: "1px solid var(--line)", borderRadius: 10 }} role="img"
        aria-label="Processing lineage and knowledge consolidation">
        <defs>
          <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="var(--t3)" /></marker>
          <style>{`.e{fill:none;stroke:var(--line);stroke-width:1.6;marker-end:url(#arr)}.e.back{stroke:var(--ok);stroke-dasharray:4 4;opacity:.8}
            .e.flow{stroke:var(--sig);stroke-width:2.6;stroke-dasharray:8 6;animation:dash .8s linear infinite}@keyframes dash{to{stroke-dashoffset:-14}}`}</style>
        </defs>
        <text x="30" y="20" fill="var(--t3)" style={{ font: "600 12px var(--font-inter)", letterSpacing: ".04em" }}>PROCESSING LINEAGE — EVERY CLIP, INCREMENTALLY (SOURCE → TRANSFORMS → STORES)</text>
        <text x="30" y="412" fill="var(--t3)" style={{ font: "600 12px var(--font-inter)", letterSpacing: ".04em" }}>KNOWLEDGE — CONSOLIDATED CONTINUOUSLY AND FED BACK INTO SCORING</text>
        {[...cams.map((c) => [c.id, "rec"] as [string, string, string?]), ...EDGES].map(([a, b, label]) => {
          const A = all[a], B = all[b];
          const vertical = Math.abs(A.x - B.x) < 20;
          return (
            <g key={`${a}-${b}`}>
              <path className={`e${flow.has(`${a}-${b}`) ? " flow" : ""}`} d={path(A, B)} />
              {label && <text x={vertical ? A.x + W / 2 - 8 : (A.x + B.x + W) / 2 + 6} y={vertical ? (A.y + H + B.y) / 2 + 4 : (A.y + B.y + H) / 2 - 6}
                textAnchor={vertical ? "end" : "start"} fill="var(--t3)" style={{ font: "400 10.5px var(--font-inter)" }}>{label}</text>}
            </g>
          );
        })}
        {LOOPS.map((l) => <path key={l.id} className="e back" d={l.d} />)}
        <text x="760" y="551" fill="var(--t3)" style={{ font: "400 10.5px var(--font-inter)" }}>learned knowledge → baselines for scoring, context for verification</text>
        <text x="150" y="560" fill="var(--t3)" style={{ font: "400 10.5px var(--font-inter)" }}>operator feedback &amp; edits → fixed knowledge</text>
        {Object.entries(all).map(([id, b]) => {
          const s = L.stages[id];
          const busy = s && ((s.counts.pending || 0) + (s.counts.running || 0)) > 0;
          const failed = s && (s.counts.failed || 0) > 0;
          const [m1, m2, m3] = lines[id] ?? ["", "", ""];
          return (
            <g key={id}>
              <rect x={b.x} y={b.y} width={W} height={H} rx={8} fill="var(--s0)" stroke={failed ? "var(--bad)" : stroke[b.kind]} strokeWidth={busy || failed ? 2.2 : 1.2} />
              <text x={b.x + 12} y={b.y + 22} fill="var(--t1)" style={{ font: "700 13px var(--font-inter)" }}>{b.title}</text>
              <text x={b.x + 12} y={b.y + 41} fill="var(--t3)" style={{ font: "400 11px var(--font-inter)" }}>{m1}</text>
              <text x={b.x + 12} y={b.y + 61} fill="var(--t1)" style={{ font: "500 12px var(--font-inter)" }}>{m2}</text>
              <text x={b.x + 12} y={b.y + 80} fill="var(--t3)" style={{ font: "400 11px var(--font-inter)" }}>{m3}</text>
            </g>
          );
        })}
      </svg>
      <div className="grid2" style={{ flex: "none" }}>
        <div id="latest" className="card" style={{ padding: "14px 16px" }}>
          <p className="sec">Latest work</p>
          <ol className="trace" style={{ paddingLeft: 0, listStyle: "none" }}>
            {L.recent.map((r, i) => <li key={i}>{ago(r.updated_at)} · <b>{r.stage}</b> · clip {r.chunk_id} · {r.camera_id}</li>)}
          </ol>
        </div>
        <div id="maintenance" className="card" style={{ padding: "14px 16px" }}>
          <p className="sec">Knowledge maintenance</p>
          <p className="body" style={{ fontSize: 13 }}>{L.kb_tick ? `Last tick ${ago(L.kb_tick.at)}: ${L.kb_tick.hours} hour(s) rolled up, ${L.kb_tick.induced} induction(s), ${L.kb_tick.pages} page(s) re-rendered, ${L.kb_tick.vocab_chunks} clip(s) canonicalised.` : "No tick recorded yet."}</p>
          <p className="w" style={{ marginTop: 8 }}>Every minute: vocabulary → finished hours → day summaries → patterns and rules (every 3 h while learning, daily after) → pages. Green dashed arrows are the feedback loop.</p>
        </div>
      </div>
    </div>
    </>
  );
}
