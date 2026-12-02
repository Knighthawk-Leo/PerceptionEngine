// Time and number formatting. Times are shown in the camera's own timezone.

const DEFAULT_TZ = "Asia/Kolkata";

export function time(iso: string | null | undefined, tz = DEFAULT_TZ, seconds = true): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) });
}

export function dayTime(iso: string | null | undefined, tz = DEFAULT_TZ): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-GB", { timeZone: tz, weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${(s / 3600).toFixed(s < 36000 ? 1 : 0)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export const n = (v: number | null | undefined, d = 0) => (v == null ? "—" : v.toLocaleString("en-GB", { maximumFractionDigits: d, minimumFractionDigits: d }));

export const firstSentence = (s: string | null | undefined, max = 140) => {
  if (!s) return "";
  const m = s.match(/^.*?[.!?](\s|$)/);
  const t = (m ? m[0] : s).trim();
  return t.length > max ? t.slice(0, max - 1) + "…" : t;
};
