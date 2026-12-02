"use client";

import { useState } from "react";
import type { Entity } from "@/lib/api";
import { hintFor, hintVar } from "@/lib/meaning";

/** A camera frame with the VLM's entity boxes drawn in the shape-hint colours (boxes are 0-1000 coordinates).
 *  Structure and unknown things are drawn as ink, dashed. Clicking play swaps the still for the clip. */
export function Scene({ image, video, entities = [], showBoxes = true, autoPlay = false, label }: {
  image: string | null; video?: string | null; entities?: Entity[]; showBoxes?: boolean; autoPlay?: boolean; label?: string;
}) {
  const [playing, setPlaying] = useState(autoPlay);
  const boxes = entities.filter((e) => e.box && e.box.length === 4 && e.box.some((v) => v > 0));
  if (!image && !video) return <div className="placeholder">No frame yet</div>;
  return (
    <div className="scene">
      <div className="scene-frame" aria-label={label}>
        {playing && video ? (
          <video src={video} controls autoPlay muted playsInline onEnded={() => setPlaying(false)} />
        ) : (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={image || ""} alt={label || "camera frame"} />
        )}
        {showBoxes && !playing && boxes.length > 0 && (
          <>
            <svg className="boxes" viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden="true">
              {boxes.map((e) => {
                const [x1, y1, x2, y2] = e.box as number[];
                const h = hintFor(e.canonical_type || e.type);
                return (
                  <rect key={e.ref} x={x1} y={y1} width={Math.max(x2 - x1, 4)} height={Math.max(y2 - y1, 4)}
                    fill="none" stroke={hintVar[h]} strokeWidth={2} vectorEffect="non-scaling-stroke"
                    strokeDasharray={h === "structure" ? "6 4" : undefined} />
                );
              })}
            </svg>
            {boxes.map((e) => {
              const [x1, y1] = e.box as number[];
              const h = hintFor(e.canonical_type || e.type);
              const loc = e.canonical_location || e.location;
              return (
                <span key={`t-${e.ref}`} className="tag" style={{ left: `${x1 / 10}%`, top: `${Math.max(y1 / 10, 3)}%` }}>
                  <span className="swatch" style={{ background: hintVar[h] }} />
                  {(e.canonical_type || e.type)}{e.count > 1 ? ` ×${e.count}` : ""}{loc ? ` · ${loc}` : ""}
                </span>
              );
            })}
          </>
        )}
        {video && !playing && (
          <button className="ib" aria-label="Play clip" title="Play clip"
            style={{ position: "absolute", right: 10, bottom: 10, background: "var(--tag-bg)", color: "var(--tag-t)", zIndex: 3 }}
            onClick={() => setPlaying(true)}>
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5 3.5l7 4.5-7 4.5z" fill="currentColor" /></svg>
          </button>
        )}
      </div>
    </div>
  );
}
