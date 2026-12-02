"use client";

import Link from "next/link";
import type { ClipDetail } from "@/lib/api";
import { dayTime, n } from "@/lib/format";
import { activityVar, alertTone, describeViewEvent, hintFor, hintVar, SIGNALS, VIEW_EVENT } from "@/lib/meaning";
import { Icon } from "./Icons";
import { Scene } from "./Scene";
import { Status } from "./Status";

const s1 = (v: number | null | undefined) => (v == null ? "" : `${v.toFixed(1)}`);

export function ClipInspector({ clip, onClose, onNav, showScene = false }: { clip: ClipDetail; onClose: () => void; onNav: (id: number) => void; showScene?: boolean }) {
  const o = clip.observation;
  const sc = clip.score;
  const tz = clip.timezone;
  const peak = clip.motion.timeline.length ? clip.motion.timeline.indexOf(Math.max(...clip.motion.timeline)) : null;
  return (
    <aside className="inspector" aria-label={`Clip ${clip.id}`}>
      <div className="insp-head">
        <div style={{ minWidth: 0 }}>
          <div className="insp-title">
            <span className="swatch" style={{ width: 12, height: 12, borderRadius: 3, background: activityVar(o?.activity_level) }} />
            Clip {clip.id}
          </div>
          <div className="insp-meta">
            {clip.camera_name} · {dayTime(clip.started_at, tz)} · {clip.duration_s} s · <span className="mono">{clip.motion.cut_reason}</span>
            {clip.continues_chunk_id && <> · continues <button className="mono" style={{ border: 0, background: "none", color: "var(--sigt)", cursor: "pointer", padding: 0 }} onClick={() => onNav(clip.continues_chunk_id!)}>{clip.continues_chunk_id}</button></>}
          </div>
        </div>
        <div style={{ display: "flex", gap: 4 }}>
          <button className="ib" aria-label="Previous clip on this camera" title="Previous · K" disabled={!clip.nav.prev} onClick={() => clip.nav.prev && onNav(clip.nav.prev)}><Icon name="up" /></button>
          <button className="ib" aria-label="Next clip on this camera" title="Next · J" disabled={!clip.nav.next} onClick={() => clip.nav.next && onNav(clip.nav.next)}><Icon name="down" /></button>
          <button className="ib" aria-label="Close" title="Close · Esc" onClick={onClose}><Icon name="close" /></button>
        </div>
      </div>
      <div className="insp-body">
        {showScene && (
          <div style={{ position: "relative", height: 260, flex: "none", borderRadius: 8, overflow: "hidden", border: "1px solid var(--line)", background: "var(--s0)" }}>
            <Scene key={clip.id} image={clip.thumbs.find((t) => t.name === "peak")?.url ?? clip.thumbs[0]?.url ?? null} video={clip.video_url} entities={clip.entities} label={`Clip ${clip.id}`} />
          </div>
        )}
        {(clip.events.length > 0 || (o?.facts.camera_view && o.facts.camera_view !== "clear")) && (
          <div>
            <p className="sec">Camera view</p>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {clip.events.map((e, i) => (
                <span key={i} style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
                  <Status tone="bad" icon="warn">{VIEW_EVENT[e.kind] ?? e.kind}</Status><span className="w">{describeViewEvent(e)}</span>
                </span>
              ))}
              {o?.facts.camera_view && o.facts.camera_view !== "clear" && (
                <span style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
                  <Status tone="bad" icon="warn">VLM: {o.facts.camera_view.replace(/_/g, " ")}</Status><span className="w">{o.facts.camera_view_note}</span>
                </span>
              )}
            </div>
          </div>
        )}
        <div>
          <p className="sec">What happened</p>
          <p className="body">{o?.summary ?? "Not analysed yet."}</p>
          <div style={{ display: "flex", gap: 6, marginTop: 10, flexWrap: "wrap" }}>
            {o && <Status tone="neutral" icon="dot">{o.motion_source}</Status>}
            {clip.alert && (() => { const a = alertTone(clip.alert.status); return <Link href={`/alerts?id=${clip.alert.id}`}><Status tone={a.tone} icon={a.icon}>Alert · {a.label}</Status></Link>; })()}
            {(o?.facts.unusual ?? []).map((u, i) => <span key={i} className="review" title={u.why}>{u.what}</span>)}
          </div>
        </div>

        {clip.entities.length > 0 && (
          <div>
            <p className="sec">Entities <span className="t3">· {clip.entities.length} seen</span></p>
            <div className="kvw">
              {clip.entities.map((e) => (
                <span key={e.ref} style={{ display: "contents" }}>
                  <span className="k mono">{e.ref}</span>
                  <span className="v" style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 14 }}>
                    <span className="swatch" style={{ background: hintVar[hintFor(e.canonical_type || e.type)] }} />
                    {e.canonical_type || e.type}{e.count > 1 && <span className="u">×{e.count}</span>}
                  </span>
                  <span className="w">{[e.canonical_location || e.location, ...(e.attributes || [])].filter(Boolean).join(" · ")}</span>
                </span>
              ))}
            </div>
          </div>
        )}

        {clip.actions.length > 0 && (
          <div>
            <p className="sec">Actions</p>
            <ol className="trace">
              {clip.actions.map((a, i) => (
                <li key={i}>
                  {s1(a.start_s)}–{s1(a.end_s)} s · <b>{a.actor} {a.canonical_verb || a.verb}</b>
                  {a.object ? ` ${a.object}` : ""}{a.from_location || a.to_location ? ` · ${a.from_location ?? "?"} → ${a.to_location ?? "?"}` : ""}
                  <br /><span className="t3">{a.description}</span>
                </li>
              ))}
            </ol>
          </div>
        )}

        <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 16 }}>
          <div>
            <p className="sec">Motion</p>
            <div className="kv2" style={{ gridTemplateColumns: "64px minmax(0,1fr)" }}>
              <span className="k">Peak</span><span className="v">{n(clip.motion.peak, 3)}{peak !== null && <span className="u">at {peak} s</span>}</span>
              <span className="k">Mean</span><span className="v">{n(clip.motion.mean, 3)}</span>
            </div>
          </div>
          <div>
            <p className="sec">Scene</p>
            <div className="kv2" style={{ gridTemplateColumns: "64px minmax(0,1fr)" }}>
              <span className="k">Light</span><span className="v" style={{ fontSize: 14 }}>{o?.facts.scene?.lighting ?? "—"}</span>
              <span className="k">Card</span><span className="v" style={{ fontSize: 14 }}>{clip.profile_version ? `v${clip.profile_version}` : "—"}</span>
            </div>
          </div>
        </div>

        {sc && (
          <details className="fold" open>
            <summary>Normality · score {n(sc.score, 2)} · {sc.slot}{sc.learning ? " · learning" : ""}{sc.candidate ? " · raised" : ""}</summary>
            <ol className="trace" style={{ marginTop: 12 }}>
              {Object.entries(sc.signals).map(([k, v]) => (
                <li key={k} className={sc.candidate && v.score != null && v.score >= 0.8 ? "hit" : ""}>
                  <b>{SIGNALS[k] ?? k}</b> {v.score != null ? `· ${n(v.score, 2)}` : "· not scored"}<br />{v.explanation}
                </li>
              ))}
              {Object.keys(sc.signals).length === 0 && <li>No signal had enough history yet.</li>}
            </ol>
            {sc.learning && <p className="w" style={{ marginTop: 8 }}>Still learning: only clearly visible incidents can raise an alert until this camera has 24 online hours.</p>}
          </details>
        )}

        <details className="fold">
          <summary>Pipeline · {clip.jobs.filter((j) => j.status === "done").length} of {clip.jobs.length} stages done</summary>
          <ol className="trace" style={{ marginTop: 12 }}>
            {clip.jobs.map((j) => (
              <li key={j.stage}><b>{j.stage}</b> · {j.status}{j.attempts > 1 ? ` · ${j.attempts} attempts` : ""}<br />
                <span className="t3">{j.model_version ?? j.last_error ?? ""}</span></li>
            ))}
          </ol>
        </details>

        <p className="foot">From the observation record{o ? ` (${o.model.split("/").pop()} · ${o.prompt_version})` : ""}. Nothing here can change it.</p>
      </div>
    </aside>
  );
}
