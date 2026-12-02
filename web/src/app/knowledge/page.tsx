"use client";

import { BrainCircuit, Cctv, FileText, LayoutDashboard, RefreshCw, Share2 } from "lucide-react";
import dynamic from "next/dynamic";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Icon } from "@/components/Icons";
import { Markdown } from "@/components/Markdown";
import { useShell } from "@/components/Shell";
import { SideNav } from "@/components/SideNav";
import { Status } from "@/components/Status";
import type { KnowledgeItem, Learning } from "@/lib/api";
import { postJSON } from "@/lib/api";
import { ago } from "@/lib/format";
import { usePoll } from "@/lib/hooks";

const KnowledgeGraph = dynamic(() => import("@/components/KnowledgeGraph").then((m) => m.KnowledgeGraph), { ssr: false });

type KB = { camera_id: string; page: { version: number; markdown: string; created_at: string } | null; items: KnowledgeItem[]; learning: Learning };

function KnowledgeInner() {
  const params = useSearchParams();
  const router = useRouter();
  const { status } = useShell();
  const cams = status?.cameras ?? [];
  const view = params.get("view") === "graph" ? "graph" : "page";
  const camera = params.get("camera") ?? (view === "page" ? cams[0]?.id ?? null : null);
  const set = (k: string, v: string | null) => {
    const p = new URLSearchParams(params.toString());
    if (v) p.set(k, v); else p.delete(k);
    router.replace(`/knowledge?${p.toString()}`, { scroll: false });
  };

  const [relearn, setRelearn] = useState<string | null>(null);
  return (
    <>
    <SideNav title="Knowledge" subtitle="What each camera has learned" icon={BrainCircuit} sections={[
      { label: "View", items: [
        { key: "page", label: "Knowledge page", icon: FileText, active: view === "page", onClick: () => set("view", null) },
        { key: "graph", label: "Knowledge graph", icon: Share2, active: view === "graph", onClick: () => set("view", "graph") },
      ] },
      { label: "Cameras", items: [
        ...(view === "graph" ? [{ key: "", label: "All cameras", icon: LayoutDashboard, active: !params.get("camera"), onClick: () => set("camera", null) }] : []),
        ...cams.map((c) => ({ key: c.id, label: c.name, icon: Cctv, active: camera === c.id, onClick: () => set("camera", c.id),
          meta: c.learning.learning ? `Learning · ${c.learning.online_hours.toFixed(1)} / ${c.learning.needed_hours} h` : "Baseline ready",
          dot: c.learning.learning ? "var(--warn)" : "var(--ok)" })),
      ] },
      { label: "Actions", items: [
        { key: "relearn", label: relearn ? "Re-learning…" : "Re-learn now", icon: RefreshCw, disabled: !!relearn,
          meta: relearn ?? "Rebuild patterns, rules and pages",
          onClick: async () => { await postJSON("/api/kb/refresh", { induce: true }); setRelearn("In the background · about a minute"); setTimeout(() => setRelearn(null), 60_000); } },
      ] },
    ]} />
    <div className="main column">
      {view === "graph" ? <KnowledgeGraph camera={params.get("camera")} /> : camera ? <CameraKnowledge camera={camera} /> : <div className="placeholder">Loading…</div>}
    </div>
    </>
  );
}

function CameraKnowledge({ camera }: { camera: string }) {
  const { data, reload } = usePoll<KB>(`/api/kb/${camera}`, 30_000);
  const [kind, setKind] = useState<"pattern" | "rule">("rule");
  const [text, setText] = useState("");
  const [scope, setScope] = useState("");
  const items = data?.items ?? [];
  const update = async (id: number, body: object) => { await postJSON(`/api/kb/items/${id}`, body); reload(); setTimeout(reload, 4000); };
  const add = async () => {
    if (text.trim().length < 3) return;
    await postJSON(`/api/kb/${camera}/items`, { kind, text, time_scope: scope || null });
    setText(""); setScope(""); reload(); setTimeout(reload, 4000);
  };
  const tone = (s: string) => (s === "approved" ? { t: "ok", i: "check", l: "Approved" } : s === "rejected" ? { t: "bad", i: "x", l: "Rejected" } : { t: "neutral", i: "clock", l: "Learned" }) as { t: "ok" | "bad" | "neutral"; i: "check" | "x" | "clock"; l: string };

  return (
    <div className="split with-inspector" style={{ gridTemplateColumns: "minmax(0, 1fr) 1px minmax(380px, 520px)" }}>
      <div className="scroll pad">
        <div style={{ maxWidth: 980 }}>
          {data?.page ? <Markdown source={data.page.markdown} /> : <p className="t3">No knowledge page yet — it appears after the first finished hour.</p>}
          {data?.page && <p className="kbd" style={{ marginTop: 18 }}>Page v{data.page.version} · rebuilt {ago(data.page.created_at)} · also in data/kb/{camera}.md</p>}
        </div>
      </div>
      <div className="rule" />
      <aside className="inspector">
        <div className="insp-head"><div>
          <div className="insp-title" style={{ fontSize: 16 }}>Patterns and rules</div>
          <div className="insp-meta">{data ? `${data.learning.online_hours} online hours over ${data.learning.days} day(s)${data.learning.learning ? " · still learning" : ""}` : ""}</div>
        </div></div>
        <div className="insp-body" style={{ gap: 12 }}>
          {(["rule", "pattern"] as const).map((k) => (
            <div key={k}>
              <p className="sec">{k === "rule" ? "What would be abnormal" : "Normal routine"} <span className="t3">· {items.filter((i) => i.kind === k).length}</span></p>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {items.filter((i) => i.kind === k).map((it) => {
                  const s = tone(it.status);
                  return (
                    <div key={it.id} className="card" style={{ padding: "10px 12px", opacity: it.status === "rejected" ? 0.6 : 1 }}>
                      <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 6, flexWrap: "wrap" }}>
                        <Status tone={s.t} icon={s.i}>{s.l}</Status>
                        {it.source !== "induced" && <Status tone="neutral" icon="dot">{it.source === "feedback" ? "From alert feedback" : "Operator"}</Status>}
                        {it.confidence != null && <span className="kbd">confidence {it.confidence.toFixed(1)}</span>}
                        <span className="kbd mono" style={{ marginLeft: "auto" }}>#{it.id}</span>
                      </div>
                      <div style={{ fontSize: 13, lineHeight: 1.45 }}>{it.text}</div>
                      {(it.time_scope || it.evidence?.note) && <div className="w" style={{ marginTop: 6 }}>{it.time_scope}{it.time_scope && it.evidence?.note ? " · " : ""}{it.evidence?.note}</div>}
                      <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
                        {it.status !== "approved" && <button className="chip" onClick={() => update(it.id, { status: "approved" })}><Icon name="check" />Approve</button>}
                        {it.status !== "rejected" && <button className="chip" onClick={() => update(it.id, { status: "rejected" })}><Icon name="close" />Reject</button>}
                        <button className="chip" onClick={() => { const t = prompt("Edit", it.text); if (t && t !== it.text) update(it.id, { text: t }); }}>Edit</button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
          <form onSubmit={(e) => { e.preventDefault(); add(); }} style={{ borderTop: "1px solid var(--line)", paddingTop: 14, display: "flex", flexDirection: "column", gap: 8 }}>
            <p className="sec" style={{ margin: 0 }}>Add what you know</p>
            <div className="group" role="group" aria-label="Kind" style={{ alignSelf: "flex-start" }}>
              <button type="button" className="seg" aria-pressed={kind === "rule"} onClick={() => setKind("rule")}>Abnormal rule</button>
              <button type="button" className="seg" aria-pressed={kind === "pattern"} onClick={() => setKind("pattern")}>Normal pattern</button>
            </div>
            <input className="input" value={text} onChange={(e) => setText(e.target.value)} aria-label="Knowledge text"
              placeholder={kind === "rule" ? "e.g. Nobody should be in the server room after 21:00" : "e.g. Deliveries arrive through the main door around 11:00"} />
            <input className="input" value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Time scope" placeholder="Time scope (optional), e.g. weekday evenings" />
            <button className="btn sig sm" type="submit" style={{ alignSelf: "flex-start" }} disabled={text.trim().length < 3}>Add as fixed knowledge</button>
            <p className="w">Items you add, approve, reject or edit are never overwritten by re-learning.</p>
          </form>
        </div>
      </aside>
    </div>
  );
}

export default function KnowledgePage() {
  return <Suspense fallback={<div className="placeholder">Loading…</div>}><KnowledgeInner /></Suspense>;
}
