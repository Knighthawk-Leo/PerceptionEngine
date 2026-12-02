"use client";

import { Cctv, Grid2x2, LayoutDashboard, Rows2, Settings2, Square } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Icon } from "@/components/Icons";
import { Scene } from "@/components/Scene";
import { useShell } from "@/components/Shell";
import { SideNav } from "@/components/SideNav";
import { Status } from "@/components/Status";
import type { LiveCamera } from "@/lib/api";
import { ago, time } from "@/lib/format";
import { usePoll } from "@/lib/hooks";
import { activityVar } from "@/lib/meaning";

/** Live: one tile per camera showing its latest analysed clip with the VLM's boxes, in single / split / quad. */
export default function LivePage() {
  const { data, error } = usePoll<LiveCamera[]>("/api/console/live", 8_000);
  const { layout, setLayout, status } = useShell();
  const [focus, setFocus] = useState<string | null>(null);
  const cams = data ?? [];
  const shown = layout === "single" ? cams.filter((c) => c.id === (focus ?? cams[0]?.id)).slice(0, 1) : cams.slice(0, layout === "split" ? 2 : 4);
  const cols = layout === "quad" ? "1fr 1fr" : "1fr";
  const rows = layout === "quad" ? "1fr 1fr" : layout === "split" ? `repeat(${Math.max(shown.length, 1)}, 1fr)` : "1fr";

  const camState = (id: string) => {
    const c = cams.find((x) => x.id === id), st = status?.cameras.find((x) => x.id === id);
    if (c && !c.enabled) return { dot: "var(--neutral)", meta: "Paused" };
    if (!st) return { dot: "var(--t4)", meta: "" };
    return st.online ? { dot: "var(--ok)", meta: `Recording · ${st.clips_1h} clips/h` } : { dot: "var(--bad)", meta: "Offline" };
  };
  const nav = (
    <SideNav title="Live" subtitle="Latest analysed clip per camera" icon={Cctv} sections={[
      { label: "Layout", items: [
        { key: "single", label: "Single camera", icon: Square, active: layout === "single", onClick: () => setLayout("single") },
        { key: "split", label: "Split · 2", icon: Rows2, active: layout === "split", onClick: () => setLayout("split") },
        { key: "quad", label: "Quad · 4", icon: Grid2x2, active: layout === "quad", onClick: () => setLayout("quad") },
      ] },
      { label: "Cameras", items: [
        { key: "all", label: "All cameras", icon: LayoutDashboard, active: layout !== "single", count: cams.length || null, countTone: "muted",
          onClick: () => setLayout(cams.length > 2 ? "quad" : "split") },
        ...cams.map((c) => ({ key: c.id, label: c.name, icon: Cctv, ...camState(c.id),
          active: layout === "single" && (focus ?? cams[0]?.id) === c.id, onClick: () => { setFocus(c.id); setLayout("single"); } })),
      ] },
      { label: "Manage", items: [{ key: "manage", label: "Add or remove cameras", icon: Settings2, href: "/settings#cameras" }] },
    ]} />
  );

  if (error && !data) return <>{nav}<div className="main"><div className="placeholder">Could not reach the API: {error}</div></div></>;
  return (
    <>
    {nav}
    <div className="main">
    <div className="tiles" style={{ gridTemplateColumns: cols, gridTemplateRows: rows }}>
      {shown.map((c) => {
        const st = status?.cameras.find((s) => s.id === c.id);
        const l = c.latest;
        return (
          <section key={c.id} className="tile" aria-label={c.name}>
            <Scene image={l?.thumb_url ?? c.snapshot_url} video={l?.video_url} entities={l?.entities ?? []} label={`${c.name} latest clip`} />
            <div className="tl">
              <span className="tile-name">{c.name}</span>
              {!c.enabled ? <Status tone="neutral" icon="pause">Paused</Status> : st && (st.online
                ? <Status tone="ok" icon="dot">Recording</Status>
                : <Status tone="bad" icon="x">Offline · seen {ago(st.session?.last_seen_at)}</Status>)}
              {l && <span className="meta">Clip <span className="mono">{l.chunk_id}</span> · {time(l.started_at, c.timezone)} · {l.duration_s} s{st ? ` · ${st.clips_1h} clips/h` : ""}</span>}
            </div>
            <div className="tr">
              <div className="group on-scene">
                {l && <Link className="ib" href={`/clips?id=${l.chunk_id}`} aria-label="Open clip in Clips" title="Open in Clips"><Icon name="external" /></Link>}
                <Link className="ib" href={`/knowledge?camera=${c.id}`} aria-label="Camera knowledge" title="What this camera has learned"><Icon name="page" /></Link>
                <button className="ib" aria-label="Show only this camera" title="Single" onClick={() => { setFocus(c.id); setLayout("single"); }}><Icon name="maximise" /></button>
              </div>
            </div>
            <div className="bl">
              {l ? (
                <div className="caption">
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6, marginRight: 8, fontWeight: 600 }}>
                    <span className="swatch" style={{ background: activityVar(l.activity_level) }} />{l.activity_level} activity
                  </span>
                  {l.summary}
                </div>
              ) : <span className="caption">No analysed clips yet</span>}
            </div>
          </section>
        );
      })}
      {layout === "quad" && shown.length < 4 && Array.from({ length: 4 - shown.length }).map((_, i) => (
        <section key={`empty-${i}`} className="tile"><div className="placeholder"><div>No camera in this tile.<br /><br />
          <Link className="btn sig sm" href="/settings#cameras"><Icon name="plus" />Add camera</Link></div></div></section>
      ))}
      {data && !cams.length && <div className="placeholder"><div>No cameras yet.<br /><br /><Link className="btn sig sm" href="/settings#cameras"><Icon name="plus" />Add camera</Link></div></div>}
      {!data && <div className="placeholder">Loading cameras…</div>}
    </div>
    </div>
    </>
  );
}
