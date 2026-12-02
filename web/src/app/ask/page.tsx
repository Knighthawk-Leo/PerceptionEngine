"use client";

import { Lightbulb, MessageSquare, MessageSquareText, SquarePen } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { Icon } from "@/components/Icons";
import { SideNav } from "@/components/SideNav";
import { Status } from "@/components/Status";
import { postJSON } from "@/lib/api";
import { dayTime } from "@/lib/format";

type Citation = { chunk_id: number; camera_name: string; local_time: string; summary: string | null; thumb_url: string | null; why: string };
type Answer = {
  question: string; answer: string; confidence: "low" | "medium" | "high"; citations: Citation[]; watched: number[];
  plan: { search_query: string; intent: string; applied_cameras: string[] | null; applied_start: string | null; applied_end: string | null };
  search: { sources_used: string[]; reranked: boolean; errors: Record<string, string> };
};
type Turn = { id: number; q: string; a?: Answer; error?: string; ms?: number };

const EXAMPLES = [
  "What happened in the server room in the last hour?",
  "Is it normal for people to go into the server room?",
  "Did anyone carry boxes out of the storage room today?",
  "When was the corridor busiest today?",
];

function AskInner() {
  const params = useSearchParams();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [focus, setFocus] = useState<number | null>(null);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    try { const s = sessionStorage.getItem("vr.ask"); if (s) setTurns(JSON.parse(s)); } catch { /* ignore */ }
    const initial = params.get("q");
    if (initial) ask(initial);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    try { sessionStorage.setItem("vr.ask", JSON.stringify(turns.slice(-20))); } catch { /* ignore */ }
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  async function ask(question: string) {
    const text = question.trim();
    if (!text || busy) return;
    const id = Date.now();
    setTurns((t) => [...t, { id, q: text }]);
    setFocus(id); setQ(""); setBusy(true);
    const t0 = performance.now();
    try {
      const a = await postJSON<Answer>("/api/ask", { question: text });
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, a, ms: performance.now() - t0 } : x)));
    } catch (e) {
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, error: (e as Error).message } : x)));
    } finally { setBusy(false); }
  }

  const focused = turns.find((t) => t.id === focus) ?? turns[turns.length - 1];
  const confTone = (c: string) => (c === "high" ? "ok" : c === "medium" ? "neutral" : "warn") as "ok" | "neutral" | "warn";

  const clip = (t: string) => (t.length > 46 ? `${t.slice(0, 45).trimEnd()}…` : t);
  return (
    <>
    <SideNav title="Ask" subtitle="Questions about what the cameras saw" icon={MessageSquareText} sections={[
      { label: "Conversation", items: [
        { key: "new", label: "New conversation", icon: SquarePen, disabled: busy || !turns.length,
          onClick: () => { setTurns([]); setFocus(null); setQ(""); } },
      ] },
      { label: "This session", items: [...turns].reverse().map((t) => ({ key: String(t.id), label: clip(t.q), icon: MessageSquare,
        active: focused?.id === t.id, meta: t.a ? `${t.a.citations.length} clip${t.a.citations.length === 1 ? "" : "s"} cited · ${t.a.confidence}` : t.error ? "not answered" : "answering…",
        onClick: () => { setFocus(t.id); document.getElementById(`turn-${t.id}`)?.scrollIntoView({ behavior: "smooth", block: "start" }); } })) },
      { label: "Try asking", items: EXAMPLES.map((e) => ({ key: e, label: e, icon: Lightbulb, disabled: busy, onClick: () => ask(e) })) },
    ]} />
    <div className="main split with-inspector">
      <section className="column" aria-label="Conversation">
        <div className="scroll">
          <div style={{ maxWidth: 920, margin: "0 auto", padding: "24px 24px 12px", display: "flex", flexDirection: "column", gap: 22 }}>
            {!turns.length && (
              <div style={{ paddingTop: "8vh" }}>
                <p className="eyebrow" style={{ margin: "0 0 14px" }}>Ask the cameras</p>
                <h1 className="h1">What did the cameras see?</h1>
                <p className="t2" style={{ margin: "12px 0 22px", maxWidth: 620, fontWeight: 300, fontSize: 16 }}>Questions are answered from the knowledge base first, then the hour and day summaries, then the clips themselves — the model watches the best three before answering, and every answer cites its clips.</p>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                  {EXAMPLES.map((e) => <button key={e} className="chip" style={{ height: 32 }} onClick={() => ask(e)}>{e}</button>)}
                </div>
              </div>
            )}
            {turns.map((t) => (
              <article key={t.id} id={`turn-${t.id}`} onClick={() => setFocus(t.id)} style={{ display: "flex", flexDirection: "column", gap: 10, cursor: "pointer" }}>
                <div style={{ alignSelf: "flex-end", maxWidth: "80%", background: "var(--s2)", border: "1px solid var(--line)", borderRadius: 8, padding: "10px 14px" }}>{t.q}</div>
                <div className="card" style={{ padding: "14px 16px", borderColor: focused?.id === t.id ? "var(--sig)" : "var(--line)" }}>
                  {!t.a && !t.error && <span className="t2">Planning, searching and watching the best clips…</span>}
                  {t.error && <Status tone="bad" icon="x">Not answered: {t.error}</Status>}
                  {t.a && (
                    <>
                      <p className="body" style={{ whiteSpace: "pre-wrap" }}>{t.a.answer}</p>
                      <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
                        <Status tone={confTone(t.a.confidence)} icon={t.a.confidence === "low" ? "warn" : "check"}>{t.a.confidence} confidence</Status>
                        <span className="kbd">{t.a.citations.length} clip{t.a.citations.length === 1 ? "" : "s"} cited · {((t.ms ?? 0) / 1000).toFixed(1)} s</span>
                      </div>
                      {t.a.citations.length > 0 && (
                        <div className="thumbs" style={{ marginTop: 12 }}>
                          {t.a.citations.map((c) => (
                            <Link key={c.chunk_id} className="thumb" href={`/clips?id=${c.chunk_id}`} title={c.why}>
                              {/* eslint-disable-next-line @next/next/no-img-element */}
                              {c.thumb_url && <img src={c.thumb_url} alt="" />}
                              <span><span className="mono">{c.chunk_id}</span> · {c.camera_name} · {c.local_time.slice(-8, -3)}<br />{c.why}</span>
                            </Link>
                          ))}
                        </div>
                      )}
                    </>
                  )}
                </div>
              </article>
            ))}
            <div ref={end} />
          </div>
        </div>
        <form onSubmit={(e) => { e.preventDefault(); ask(q); }}
          style={{ borderTop: "1px solid var(--line)", background: "var(--s1)", padding: 12, display: "flex", gap: 10, justifyContent: "center" }}>
          <textarea className="input" rows={2} value={q} onChange={(e) => setQ(e.target.value)} aria-label="Question"
            placeholder="Ask about what the cameras saw — e.g. Did anyone enter the server room after 6 pm yesterday?"
            style={{ flex: 1, maxWidth: 820 }}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(q); } }} />
          <button className="btn sig" type="submit" disabled={busy || !q.trim()} style={{ alignSelf: "stretch" }}><Icon name="send" />{busy ? "Asking" : "Ask"}</button>
        </form>
      </section>
      <div className="rule" />
      <aside className="inspector" aria-label="How this was answered">
        <div className="insp-head"><div><div className="insp-title" style={{ fontSize: 16 }}>How this was answered</div>
          <div className="insp-meta">Knowledge → summaries → clips, then the model watches the top three</div></div></div>
        <div className="insp-body">
          {!focused?.a ? <p className="t3" style={{ fontSize: 13 }}>Ask a question to see the retrieval plan.</p> : (
            <>
              <div>
                <p className="sec">Plan</p>
                <div className="kv2">
                  <span className="k">Looking for</span><span className="v" style={{ fontSize: 14 }}>{focused.a.plan.search_query}</span>
                  <span className="k">Intent</span><span className="v" style={{ fontSize: 14 }}>{focused.a.plan.intent.replace(/_/g, " ")}</span>
                  <span className="k">Cameras</span><span className="v" style={{ fontSize: 14 }}>{focused.a.plan.applied_cameras?.join(", ") || "all"}</span>
                  <span className="k">Window</span><span className="v" style={{ fontSize: 14 }}>{focused.a.plan.applied_start ? `${dayTime(focused.a.plan.applied_start)} → ${focused.a.plan.applied_end ? dayTime(focused.a.plan.applied_end) : "now"}` : "any time"}</span>
                </div>
              </div>
              <div>
                <p className="sec">Retrieval</p>
                <ol className="trace">
                  <li><b>sources</b> · {focused.a.search.sources_used.join(" + ")}{focused.a.search.reranked ? " · reranked" : ""}</li>
                  <li><b>watched</b> · clips {focused.a.watched.join(", ") || "none"}</li>
                  {Object.entries(focused.a.search.errors).map(([k, v]) => <li key={k} className="hit"><b>{k} failed</b> · {v.slice(0, 160)}</li>)}
                </ol>
              </div>
              <p className="foot">Answers come only from recorded clips and what the system has learned about each camera. Times burned into the video image are ignored.</p>
            </>
          )}
        </div>
      </aside>
    </div>
    </>
  );
}

export default function AskPage() {
  return <Suspense fallback={<div className="placeholder">Loading…</div>}><AskInner /></Suspense>;
}
