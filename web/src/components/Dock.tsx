"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import type { Status, Timeline } from "@/lib/api";
import { time } from "@/lib/format";
import { usePoll } from "@/lib/hooks";
import { activityVar } from "@/lib/meaning";
import { Status as StatusChip } from "./Status";

const RANGES = [15, 60, 240, 1440];

/** The dock: time runs left to right, "now" is the right edge, and status lives at now. */
export function Dock({ status }: { status: Status | null }) {
  const router = useRouter();
  const [minutes, setMinutes] = useState(60);
  const { data: tl } = usePoll<Timeline>(`/api/console/timeline?minutes=${minutes}`, 15_000);

  const start = tl ? new Date(tl.start).getTime() : 0;
  const end = tl ? new Date(tl.end).getTime() : 1;
  const pct = (iso: string) => Math.min(100, Math.max(0, ((new Date(iso).getTime() - start) / (end - start)) * 100));
  const cams = status?.cameras ?? [];
  const camIndex = (id: string) => Math.max(0, cams.findIndex((c) => c.id === id));
  const tz = cams[0]?.timezone;
  const axis = tl ? Array.from({ length: 5 }, (_, i) => {
    const t = start + ((end - start) * (i + 0.5)) / 5;
    return { x: ((t - start) / (end - start)) * 100, label: time(new Date(t).toISOString(), tz, false) };
  }) : [];

  const active = cams.filter((c) => c.enabled);
  const online = active.filter((c) => c.online).length;
  const paused = cams.length - active.length;
  const clipsHour = cams.reduce((a, c) => a + c.clips_1h, 0);
  const models = status ? Object.values(status.models) : [];
  const reachable = models.filter((m) => m.configured && m.reachable).length;
  const configured = models.filter((m) => m.configured).length;
  const learning = cams.filter((c) => c.learning.learning);
  const minLearn = learning.length ? Math.min(...learning.map((c) => c.learning.online_hours)) : null;
  const t = status?.totals;

  return (
    <footer className="dock">
      <div className="dock-labels">
        <select className="chip" style={{ height: 22, fontSize: 11, alignSelf: "flex-start" }} aria-label="Time range"
          value={minutes} onChange={(e) => setMinutes(+e.target.value)}>
          {RANGES.map((r) => <option key={r} value={r}>{r < 60 ? `${r} min` : `${r / 60} h`}</option>)}
        </select>
        <span style={{ top: 58 }}>Clips</span>
        <span style={{ top: 83 }} title={cams.map((c, i) => `${i === 0 ? "above" : "below"}: ${c.name}`).join(" · ")}>Cameras</span>
        <span style={{ top: 103 }}>Feed</span>
      </div>

      <div className="dock-time" aria-label="Timeline">
        {axis.map((a) => <span key={a.x} className="axis" style={{ left: `${a.x}%` }}>{a.label}</span>)}
        <div style={{ position: "absolute", left: 0, right: 0, top: 34, height: 36, borderBottom: "1px solid var(--line)" }}>
          {tl?.chunks.map((c) => {
            const h = Math.round(6 + Math.min(1, Math.log10(1 + c.motion_peak * 100) / 2) * 22);
            const flagged = c.flagged || c.candidate;
            return (
              <span key={c.id}>
                <button className="bar" title={`Clip ${c.id} · ${time(c.started_at, tz)} · ${c.camera_id}${c.activity_level ? ` · ${c.activity_level}` : ""}`}
                  aria-label={`Open clip ${c.id}`} onClick={() => router.push(`/clips?id=${c.id}`)}
                  style={{ left: `${pct(c.started_at)}%`, height: h, background: activityVar(c.activity_level) }} />
                {flagged && <span style={{ position: "absolute", left: `calc(${pct(c.started_at)}% - 2px)`, bottom: h + 3, width: 7, height: 7, borderRadius: "50%", background: "var(--sig)" }} />}
              </span>
            );
          })}
        </div>
        <div style={{ position: "absolute", left: 0, right: 0, top: 80, height: 18 }}>
          <span style={{ position: "absolute", left: 0, right: 0, top: 9, height: 1, background: "var(--line)" }} />
          {tl?.chunks.map((c) => (
            <span key={c.id} style={{ position: "absolute", left: `${pct(c.started_at)}%`, top: camIndex(c.camera_id) === 0 ? 2 : 10, width: 2, height: 7, background: "var(--t2)" }} />
          ))}
        </div>
        <div style={{ position: "absolute", left: 0, right: 0, top: 104, height: 10 }}>
          {cams.map((cam, i) => {
            const segs = (tl?.sessions ?? []).filter((s) => s.camera_id === cam.id);
            return (
              <span key={cam.id}>
                {segs.map((s, j) => (
                  <span key={j} title={`${cam.name} online ${time(s.started_at, tz, false)}–${s.open ? "now" : time(s.ended_at, tz, false)}`}
                    style={{ position: "absolute", top: 1 + i * 5, left: `${pct(s.started_at)}%`, width: `${Math.max(pct(s.ended_at) - pct(s.started_at), 0.3)}%`, height: 3, borderRadius: 2, background: "var(--ok)" }} />
                ))}
                {cam.enabled && !cam.online && segs.length > 0 && (
                  <span title={`${cam.name} offline`} style={{ position: "absolute", top: 1 + i * 5, left: `${pct(segs[segs.length - 1].ended_at)}%`, right: 0, height: 3, borderRadius: 2, background: "var(--bad)" }} />
                )}
              </span>
            );
          })}
        </div>
        <span className="now" />
      </div>

      <div className="dock-status">
        <div className="row">
          <span style={{ display: "flex", alignItems: "center", gap: 8, font: "600 15px/1 var(--font-inter)" }}>
            <span className="dot" style={{ background: !status || !active.length ? "var(--t3)" : online === active.length ? "var(--ok)" : "var(--bad)" }} />
            {!status ? "Connecting" : !active.length ? "Recording paused"
              : online === active.length ? `Live${paused ? ` · ${paused} paused` : ""}`
              : `${active.length - online} camera${active.length - online > 1 ? "s" : ""} offline`}
          </span>
          <span className="t2" style={{ fontSize: 12 }}>{cams.length} cameras · {clipsHour} clips/h</span>
        </div>
        <div className="row">
          <span style={{ font: "600 13px/1 var(--font-inter)" }}>{t && t.queued > 20 ? `Catching up · ${t.queued} queued` : "Pipeline running"}</span>
          <span className="t2" style={{ fontSize: 12 }}>
            {t ? t.clips.toLocaleString() : "—"} clips
            {t && t.to_review > 0 && <> · <a href="/alerts?queue=review" className="sigt" style={{ fontWeight: 600 }}>{t.to_review} to review</a></>}
          </span>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {minLearn !== null
            ? <StatusChip tone="neutral" icon="clock" title="Statistical alerts start after 24 online hours per camera">Learning {minLearn.toFixed(1)} / 24 h</StatusChip>
            : status && <StatusChip tone="ok" icon="check">Baselines ready</StatusChip>}
          {status && <StatusChip tone={reachable === configured ? "ok" : "bad"} icon={reachable === configured ? "check" : "x"}>Models {reachable}/{configured}</StatusChip>}
          {t && t.failed > 0 && <StatusChip tone="bad" icon="x">{t.failed} failed</StatusChip>}
        </div>
      </div>
    </footer>
  );
}
