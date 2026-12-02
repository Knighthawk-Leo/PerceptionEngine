// The meaning-colour table (shared by both looks): scene-box hues by kind, ordered steps for activity, four
// status tones. Orange is never a status — it is selection, review and the primary action only.

const VEHICLE = ["car", "vehicle", "van", "bike", "bicycle", "motorcycle", "scooter", "auto", "cart", "trolley"];
const LARGE = ["truck", "bus", "forklift", "lorry", "tractor"];
const PEOPLE = ["person", "man", "woman", "people", "child", "staff", "worker", "guard", "visitor", "pedestrian", "rider", "driver"];

export type Hint = "person" | "vehicle" | "large" | "structure";

export function hintFor(type: string | null | undefined): Hint {
  const t = (type || "").toLowerCase();
  if (PEOPLE.some((w) => t.includes(w))) return "person";
  if (LARGE.some((w) => t.includes(w))) return "large";
  if (VEHICLE.some((w) => t.includes(w))) return "vehicle";
  return "structure";
}

export const hintVar: Record<Hint, string> = {
  person: "var(--h-person)", vehicle: "var(--h-vehicle)", large: "var(--h-large)", structure: "var(--h-structure)",
};

export const ACTIVITY = ["none", "low", "medium", "high"] as const;

/** Activity is ordered, so it takes one hue in steps (bigger = further from the ground), like toll classes. */
export function activityVar(level: string | null | undefined): string {
  const i = ACTIVITY.indexOf((level || "none") as (typeof ACTIVITY)[number]);
  return ["var(--r0)", "var(--r2)", "var(--r4)", "var(--r6)"][Math.max(0, i)];
}

export type Tone = "ok" | "warn" | "bad" | "neutral";

export function alertTone(status: string): { tone: Tone; label: string; icon: "x" | "warn" | "clock" | "check" | "dot" } {
  switch (status) {
    case "confirmed": return { tone: "bad", label: "Confirmed", icon: "x" };
    case "review": return { tone: "warn", label: "Unclear", icon: "warn" };
    case "candidate": return { tone: "neutral", label: "Checking", icon: "clock" };
    case "dismissed": return { tone: "neutral", label: "Dismissed", icon: "check" };
    default: return { tone: "neutral", label: status, icon: "dot" };
  }
}

export const SIGNALS: Record<string, string> = {
  activity_time: "activity at this hour",
  rare_fact: "rare actor / action",
  dynamics_novelty: "unusual motion (V-JEPA)",
  semantic_novelty: "unusual content",
  vlm_flag: "VLM flag",
  feedback_suppressed: "matches operator 'normal'",
  camera_tamper: "camera tampering",
};

export const VIEW_EVENT: Record<string, string> = {
  view_lost: "View lost",
  large_occlusion: "Lens covered",
  global_change: "Whole view changed",
};

export function describeViewEvent(e: { kind: string; start_s: number; end_s: number; worst: Record<string, number> }): string {
  const w = e.worst || {};
  const when = e.end_s > e.start_s ? `${e.start_s.toFixed(0)}–${e.end_s.toFixed(0)} s` : `${e.start_s.toFixed(0)} s`;
  if (e.kind === "large_occlusion") return `Something close to the lens covered ${Math.round((w.covered ?? 0) * 100)}% of the frame · ${when}`;
  if (e.kind === "global_change") return `${Math.round((w.changed ?? 0) * 100)}% of the picture changed at once · ${when}`;
  if (e.kind === "view_lost") return `Contrast ×${w.contrast_ratio ?? "?"}, sharpness ×${w.sharpness_ratio ?? "?"} of normal · ${when}`;
  return `${e.kind} · ${when}`;
}
