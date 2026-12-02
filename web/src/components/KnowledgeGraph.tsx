"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { getJSON } from "@/lib/api";
import { dayTime } from "@/lib/format";
import { hintFor } from "@/lib/meaning";
import { Icon } from "./Icons";

type GNode = { id: string; label: string; group: string; created: string | null; retired?: string | null; value?: number;
  detail?: Record<string, unknown>; examples?: { chunk_id: number; camera_id: string; started_at: string; summary: string | null; thumb_url: string | null }[] };
type GEdge = { id: string; from: string; to: string; kind: string; created: string | null; retired: string | null; value: number; label: string | null };
type Graph = { nodes: GNode[]; edges: GEdge[]; events: { t: string; kind: string; camera_id: string | null; text: string }[]; range: { start: string | null; end: string } };

const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// Every node is a point; type is carried by colour alone (scene-kind and status hues from the meaning table,
// graph-only hues for the rest).
function groups() {
  return {
    camera: { name: "Camera", color: cssVar("--t1") },
    card: { name: "Camera card", color: "#6EC6FF" },
    region: { name: "Region", color: "#2DD4BF" },
    actor_person: { name: "Actor · person", color: cssVar("--h-person") },
    actor_vehicle: { name: "Actor · vehicle", color: cssVar("--h-vehicle") },
    actor_other: { name: "Actor · other", color: cssVar("--h-structure") },
    action: { name: "Action", color: "#A78BFA" },
    pattern: { name: "Pattern (normal)", color: cssVar("--ok") },
    rule: { name: "Rule (abnormal)", color: "#E0A458" },
    day: { name: "Day", color: "#9AA4AE" },
    hour: { name: "Hour", color: "#5A646E" },
    alert_confirmed: { name: "Alert · confirmed", color: cssVar("--bad") },
    alert_review: { name: "Alert · unclear", color: "#F5D06F" },
    alert_candidate: { name: "Alert · checking", color: cssVar("--t2") },
    alert_dismissed: { name: "Alert · dismissed", color: "#5A646E" },
  } as Record<string, { name: string; color: string }>;
}

const shortLabel = (n: { group: string; label: string }) =>
  (n.group === "pattern" || n.group === "rule") && n.label.length > 30 ? n.label.slice(0, 29).trimEnd() + "…" : n.label;

const groupOf = (n: GNode) => (n.group === "actor" ? `actor_${hintFor(n.label) === "person" ? "person" : hintFor(n.label) === "structure" ? "other" : "vehicle"}` : n.group);

/** Hindsight-style memory graph with a time slider that replays how the knowledge grew. */
export function KnowledgeGraph({ camera }: { camera: string | null }) {
  const box = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const vis = useRef<{ network: any; nodes: any; edges: any } | null>(null);
  const [graph, setGraph] = useState<Graph | null>(null);
  const [minClips, setMinClips] = useState(3);
  const [hidden, setHidden] = useState<Set<string>>(new Set(["hour"]));
  const [slider, setSlider] = useState(1000);
  const [playing, setPlaying] = useState(false);
  const [live, setLive] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  // Motion = live physics. Off by default: the layout is settled off-screen and then held still, so the graph
  // does not keep drifting. Replay turns physics on while it runs.
  const [motion, setMotion] = useState(false);
  const motionRef = useRef(false);
  const playingRef = useRef(false);
  const fitNext = useRef(true);
  const settleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const G = useMemo(() => (typeof window === "undefined" ? {} : groups()), []);

  useEffect(() => {
    try { if (localStorage.getItem("vr.graphMotion") === "1") setMotion(true); } catch { /* storage unavailable */ }
  }, []);
  const toggleMotion = () => {
    const next = !motion;
    setMotion(next);
    try { localStorage.setItem("vr.graphMotion", next ? "1" : "0"); } catch { /* ignore */ }
  };

  /** Lay the graph out without animating it, then freeze it unless motion is on or a replay is running. */
  const settle = () => {
    if (settleTimer.current) clearTimeout(settleTimer.current);
    settleTimer.current = setTimeout(() => {
      const v = vis.current;
      if (!v) return;
      const fit = fitNext.current;
      fitNext.current = false;
      v.network.setOptions({ physics: { enabled: true } });
      v.network.stabilize(fit ? 300 : 150);
      // "stabilizationIterationsDone" always fires after the off-screen pass. ("stabilized" may never come: when the
      // layout has not converged, vis falls back to the animated simulation, which is the endless drift.)
      v.network.once("stabilizationIterationsDone", () => {
        if (fit) v.network.fit({ animation: { duration: 500 } });
        if (!motionRef.current && !playingRef.current) v.network.setOptions({ physics: { enabled: false } });
      });
    }, 120);
  };

  // data
  useEffect(() => {
    let alive = true;
    const load = () => getJSON<Graph>(`/api/graph?min_clips=${minClips}${camera ? `&camera=${camera}` : ""}`).then((g) => alive && setGraph(g));
    load();
    const t = setInterval(() => { if (live && document.visibilityState === "visible") load(); }, 30_000);
    return () => { alive = false; clearInterval(t); };
  }, [camera, minClips, live]);

  // network, created once
  useEffect(() => {
    let disposed = false;
    import("vis-network/standalone").then(({ Network, DataSet }) => {
      if (disposed || !box.current) return;
      const nodes = new DataSet([]);
      const edges = new DataSet([]);
      const dark = document.documentElement.dataset.theme !== "light";
      const network = new Network(box.current, { nodes, edges }, {
        groups: Object.fromEntries(Object.entries(G).map(([k, g]) => [k, { shape: "dot",
          color: { background: g.color, border: g.color, highlight: { background: g.color, border: cssVar("--sig") }, hover: { background: g.color, border: cssVar("--t1") } } }])),
        nodes: { shape: "dot", scaling: { min: 6, max: 30, label: { enabled: false } }, borderWidth: 1, borderWidthSelected: 3,
          font: { color: cssVar("--t2"), size: 12, face: `${cssVar("--font-inter") || "IBM Plex Sans"}, system-ui, sans-serif`, strokeWidth: 3, strokeColor: cssVar("--s0") } },
        edges: { arrows: { to: { enabled: true, scaleFactor: 0.45 } }, smooth: { enabled: true, type: "continuous", roundness: 0.5 },
          color: { color: dark ? "rgba(205,203,202,.2)" : "rgba(8,8,8,.22)", highlight: cssVar("--sig"), hover: cssVar("--t2"), inherit: false },
          scaling: { min: 1, max: 6 } },
        physics: { solver: "forceAtlas2Based", forceAtlas2Based: { gravitationalConstant: -60, springLength: 110, springConstant: 0.06, avoidOverlap: 0.4 },
          stabilization: { iterations: 250, fit: false }, maxVelocity: 40 },
        interaction: { hover: true, tooltipDelay: 150 },
      });
      network.on("click", (p: { nodes: string[] }) => setSelected(p.nodes[0] ?? null));
      vis.current = { network, nodes, edges };
      setReady(true);
    });
    return () => {
      disposed = true;
      if (settleTimer.current) clearTimeout(settleTimer.current);
      vis.current?.network.destroy(); vis.current = null;
    };
  }, [G]);

  const byId = useMemo(() => new Map((graph?.nodes ?? []).map((n) => [n.id, n])), [graph]);
  const t = useMemo(() => {
    if (!graph?.range.start) return Date.now();
    const s = new Date(graph.range.start).getTime(), e = new Date(graph.range.end).getTime();
    return s + ((e - s) * slider) / 1000;
  }, [graph, slider]);

  // apply the time slider and group filters by adding/removing (so new knowledge visibly grows in)
  useEffect(() => {
    const v = vis.current;
    if (!v || !graph) return;
    const alive = (o: { created: string | null; retired?: string | null }) =>
      (!o.created || new Date(o.created).getTime() <= t) && (!o.retired || new Date(o.retired).getTime() > t);
    const visible = new Set(graph.nodes.filter((n) => alive(n) && !hidden.has(groupOf(n)) && !hidden.has(n.group)).map((n) => n.id));
    const pos = v.network.getPositions();
    const add = graph.nodes.filter((n) => visible.has(n.id) && !v.nodes.get(n.id)).map((n) => {
      const nb = graph.edges.find((e) => (e.from === n.id && pos[e.to]) || (e.to === n.id && pos[e.from]));
      const p = nb ? pos[nb.from === n.id ? nb.to : nb.from] : null;
      const d = n.detail ?? {};
      return { id: n.id, label: shortLabel(n), group: groupOf(n), value: n.group === "camera" ? 40 : n.value,
        title: [String(d.text ?? n.label), String(d.summary ?? d.description ?? d.explanation ?? ""), `first seen ${dayTime(n.created)}`].filter(Boolean).join("\n"),
        ...(p ? { x: p.x + (Math.random() - 0.5) * 60, y: p.y + (Math.random() - 0.5) * 60 } : {}) };
    });
    v.nodes.add(add);
    const goneNodes = v.nodes.getIds().filter((id: string) => !visible.has(id));
    v.nodes.remove(goneNodes);
    const ve = graph.edges.filter((e) => alive(e) && visible.has(e.from) && visible.has(e.to));
    const ids = new Set(ve.map((e) => e.id));
    const newEdges = ve.filter((e) => !v.edges.get(e.id));
    v.edges.add(newEdges.map((e) => ({ id: e.id, from: e.from, to: e.to, value: e.value,
      dashes: e.kind === "mentions" || e.kind === "learned from",
      title: `${byId.get(e.from)?.label} — ${e.kind} → ${byId.get(e.to)?.label}${e.label ? ` (${e.label} clips)` : ""}` })));
    const goneEdges = v.edges.getIds().filter((id: string) => !ids.has(id));
    v.edges.remove(goneEdges);
    // with motion off, new knowledge is laid out off-screen instead of animating the whole graph
    if ((add.length || goneNodes.length || newEdges.length || goneEdges.length) && !motionRef.current && !playingRef.current) settle();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graph, t, hidden, byId, ready]);

  // first layout and fit after a fresh load
  useEffect(() => {
    if (!vis.current || !graph) return;
    fitNext.current = true;
    settle();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [camera, minClips, graph === null, ready]);

  // motion switch: on resumes the physics; off freezes the layout where it is
  useEffect(() => {
    motionRef.current = motion;
    const v = vis.current;
    if (!v) return;
    if (motion) v.network.setOptions({ physics: { enabled: true } });
    else if (!playingRef.current) v.network.setOptions({ physics: { enabled: false } });
  }, [motion, ready]);

  // replay animates the growth, then settles and freezes again (unless motion is on)
  useEffect(() => {
    playingRef.current = playing;
    const v = vis.current;
    if (v) {
      if (playing) v.network.setOptions({ physics: { enabled: true } });
      else if (!motionRef.current) settle();
    }
    if (!playing) return;
    const timer = setInterval(() => setSlider((s) => {
      if (s >= 1000) { setPlaying(false); setLive(true); return 1000; }
      return Math.min(1000, s + 6);
    }), 90);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing]);

  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const n of graph?.nodes ?? []) c[groupOf(n)] = (c[groupOf(n)] ?? 0) + 1;
    return c;
  }, [graph]);
  const events = (graph?.events ?? []).filter((e) => new Date(e.t).getTime() <= t).slice(-50).reverse();
  const sel = selected ? byId.get(selected) : null;
  const links = sel ? (graph?.edges ?? []).filter((e) => e.from === sel.id || e.to === sel.id) : [];

  return (
    <div style={{ flex: 1, minHeight: 0, display: "grid", gridTemplateRows: "minmax(0, 1fr) auto", gap: 0 }}>
      <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) 1px 340px", minHeight: 0 }}>
        <div ref={box} style={{ minHeight: 0, background: "transparent" }} aria-label="Knowledge graph" />
        <div style={{ background: "var(--line)" }} />
        <aside className="inspector" style={{ background: "var(--s1)" }}>
          <div className="insp-body" style={{ gap: 14 }}>
            {!sel ? (
              <>
                <div>
                  <p className="sec">Show node types</p>
                  <ul className="legend">
                    {Object.entries(G).filter(([k]) => counts[k]).map(([k, g]) => (
                      <li key={k}>
                        <button className="legend-item" aria-pressed={!hidden.has(k)}
                          onClick={() => setHidden((h) => { const n = new Set(h); if (n.has(k)) n.delete(k); else n.add(k); return n; })}>
                          <span className="swatch" style={{ background: g.color }} /><span className="nm">{g.name}</span><span className="n">{counts[k]}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                  <label className="field-row">Minimum clips per concept
                    <select className="chip" value={minClips} onChange={(e) => setMinClips(+e.target.value)} aria-label="Minimum clips per concept">
                      {[1, 2, 3, 5, 10].map((m) => <option key={m} value={m}>{m}</option>)}
                    </select>
                  </label>
                </div>
                <p className="sec">Knowledge graph</p>
                <p className="w">Cameras with their learned cards and regions; the actors and actions seen there; hour and day roll-ups; the patterns and rules induced from them; and alerts with what operator feedback taught. Press replay to watch it being learned, or click any node.</p>
                <p className="sec" style={{ marginTop: 6 }}>Learning events</p>
                <ol className="trace" style={{ paddingLeft: 0, listStyle: "none" }}>
                  {events.slice(0, 24).map((e, i) => <li key={i}><b>{dayTime(e.t).slice(-5)}</b> {e.kind} · {e.camera_id ? `${e.camera_id} · ` : ""}{e.text}</li>)}
                </ol>
              </>
            ) : (
              <>
                <div>
                  <div className="insp-title" style={{ fontSize: 16 }}>{sel.label}</div>
                  <div className="insp-meta">{G[groupOf(sel)]?.name ?? sel.group} · first seen {dayTime(sel.created)}{sel.retired ? ` · retired ${dayTime(sel.retired)}` : ""}</div>
                </div>
                <div className="kv2" style={{ gridTemplateColumns: "96px minmax(0,1fr)" }}>
                  {Object.entries(sel.detail ?? {}).filter(([, v]) => v != null && v !== "" && !(Array.isArray(v) && !v.length)).map(([k, v]) => (
                    <span key={k} style={{ display: "contents" }}><span className="k">{k.replace(/_/g, " ")}</span>
                      <span className="w" style={{ color: "var(--t1)" }}>{Array.isArray(v) ? v.join("; ") : typeof v === "number" ? +v.toFixed(2) : String(v)}</span></span>
                  ))}
                </div>
                {sel.examples?.length ? (
                  <div className="thumbs">
                    {sel.examples.map((x) => (
                      <a key={x.chunk_id} className="thumb" href={`/clips?id=${x.chunk_id}`}>
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        {x.thumb_url && <img src={x.thumb_url} alt="" />}
                        <span><span className="mono">{x.chunk_id}</span> · {x.camera_id}</span>
                      </a>
                    ))}
                  </div>
                ) : null}
                <div>
                  <p className="sec">Connections · {links.length}</p>
                  <ol className="trace" style={{ paddingLeft: 0, listStyle: "none" }}>
                    {links.slice(0, 40).map((e) => {
                      const other = byId.get(e.from === sel.id ? e.to : e.from);
                      return <li key={e.id}>{e.from === sel.id ? "→" : "←"} {e.kind} <b>{other?.label}</b>{e.label ? ` · ${e.label}` : ""}</li>;
                    })}
                  </ol>
                </div>
                <button className="chip" style={{ alignSelf: "flex-start" }} onClick={() => setSelected(null)}>Back to learning events</button>
              </>
            )}
          </div>
        </aside>
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "10px 14px", borderTop: "1px solid var(--line)", background: "var(--s1)", flexWrap: "wrap" }}>
        <button className="btn sig sm" onClick={() => { if (playing) { setPlaying(false); return; } setLive(false); if (slider >= 1000) { setSlider(0); vis.current?.nodes.clear(); vis.current?.edges.clear(); } setPlaying(true); }}>
          <Icon name={playing ? "pause" : "play"} />{playing ? "Pause" : "Replay learning"}
        </button>
        <input type="range" min={0} max={1000} value={slider} aria-label="Point in time"
          onChange={(e) => { setSlider(+e.target.value); setLive(+e.target.value >= 1000); }} style={{ flex: 1, minWidth: 200, accentColor: "var(--sig)" }} />
        <span className="kbd" style={{ minWidth: 150 }}>{dayTime(new Date(t).toISOString())}</span>
        <label className="kbd" style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <input type="checkbox" checked={live} onChange={(e) => { setLive(e.target.checked); if (e.target.checked) setSlider(1000); }} /> live</label>
        <span className="divider" />
        <button className="chip" aria-pressed={motion} onClick={toggleMotion}
          title={motion ? "Freeze the layout where it is" : "Let the layout move freely (physics on)"}>
          <Icon name={motion ? "pause" : "play"} />{motion ? "Stop motion" : "Start motion"}
        </button>
        <button className="chip" onClick={() => vis.current?.network.fit({ animation: true })} title="Fit the whole graph in view">
          <Icon name="fit" />Fit
        </button>
      </div>
    </div>
  );
}
