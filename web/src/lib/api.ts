// Thin client for the FastAPI backend (same-origin through next.config rewrites).

export async function getJSON<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { cache: "no-store", ...init });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((body as { detail?: string }).detail || `${r.status} ${r.statusText}`);
  return body as T;
}

export function postJSON<T>(url: string, data: unknown): Promise<T> {
  return getJSON<T>(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data) });
}

export type Learning = { online_hours: number; days: number; needed_hours: number; learning: boolean };

export type CameraStatus = {
  id: string; name: string; timezone: string; enabled: boolean; online: boolean; clips_1h: number; last_clip: string | null;
  session: { started_at: string; last_seen_at: string; ended_at: string | null } | null; learning: Learning;
};

export type ModelStatus = { model: string; configured: boolean; reachable?: boolean; status?: number; error?: string };

export type Status = {
  now: string; cameras: CameraStatus[]; kb_tick: string | null;
  totals: { clips: number; clips_today: number; to_review: number; alerts: number; queued: number; failed: number; knowledge_items: number };
  models: Record<string, ModelStatus>;
};

export type Timeline = {
  start: string; end: string;
  chunks: { id: number; camera_id: string; started_at: string; ended_at: string; motion_peak: number; activity_level: string | null;
            motion_source: string | null; flagged: boolean; candidate: boolean }[];
  alerts: { id: number; chunk_id: number; camera_id: string; started_at: string; status: string; feedback: string | null }[];
  sessions: { camera_id: string; started_at: string; ended_at: string; open: boolean }[];
};

export type Entity = { ref: string; type: string; canonical_type?: string | null; count: number; attributes: string[];
  location: string | null; canonical_location?: string | null; box: number[] | null; first_seen_s?: number | null; last_seen_s?: number | null };

export type LiveCamera = {
  id: string; name: string; timezone: string; enabled: boolean; snapshot_url: string | null; snapshot_at: string | null;
  latest: { chunk_id: number; started_at: string; duration_s: number; summary: string; activity_level: string; motion_source: string;
            thumb_url: string | null; thumb_t: number | null; video_url: string; entities: Entity[] } | null;
  recent: { chunk_id: number; started_at: string; summary: string }[];
};

export type ClipRow = {
  id: number; camera_id: string; camera_name: string; timezone: string; started_at: string; duration_s: number; motion_peak: number;
  summary: string | null; activity_level: string | null; motion_source: string | null; unusual: number; score: number | null;
  candidate: boolean; alert_id: number | null; alert_status: string | null; actors: string[]; people: number;
  thumb_url?: string | null; events?: string[];
};

export type ViewEvent = { kind: string; start_s: number; end_s: number; samples: number; worst: Record<string, number> };

export type CameraAdmin = {
  id: string; name: string; rtsp_url: string; timezone: string; enabled: boolean; clock_masked: boolean;
  created_at: string; clips: number; bytes: number;
};

export type Signal = { value: number | string | null; score: number | null; explanation: string; neighbours?: number[] };

export type Alert = {
  id: number; chunk_id: number; camera_id: string; started_at: string; score: number; status: string;
  reasons: ({ signal: string } & Signal & { also_chunks?: number[] })[];
  verdict: { comparison?: string; verdict?: string; severity?: string; category?: string; explanation?: string; difference_from_normal?: string } | null;
  severity: string | null; category: string | null; explanation: string | null; references_: number[] | null;
  feedback: string | null; feedback_note: string | null; feedback_at: string | null; created_at: string; updated_at: string;
};

export type ClipDetail = {
  id: number; camera_id: string; camera_name: string; timezone: string; started_at: string; ended_at: string; duration_s: number;
  size_bytes: number; width: number; height: number; fps: number;
  motion: { mean: number; peak: number; timeline: number[]; grid: number[][]; cut_reason: string };
  continues_chunk_id: number | null; profile_version: number | null; events: ViewEvent[];
  video_url: string; proxy_url: string | null; small_url: string | null; thumbs: { name: string; t: number; url: string }[];
  proxy: { fps: number; frames: number } | null;
  observation: { summary: string; activity_level: string; motion_source: string; model: string; prompt_version: string; created_at: string;
                 facts: { scene?: { lighting?: string; state_notes?: string[] }; unusual?: { what: string; why: string; severity: string }[]; tags?: string[];
                          motion_source_model?: string; camera_view?: string; camera_view_note?: string } } | null;
  entities: Entity[];
  actions: { actor: string; verb: string; canonical_verb: string | null; object: string | null; from_location: string | null;
             to_location: string | null; start_s: number | null; end_s: number | null; description: string }[];
  score: { slot: string; signals: Record<string, Signal>; score: number; learning: boolean; candidate: boolean; version: string } | null;
  alert: Alert | null;
  jobs: { stage: string; status: string; attempts: number; model_version: string | null; last_error: string | null; updated_at: string }[];
  nav: { prev: number | null; next: number | null };
};

export type KnowledgeItem = {
  id: number; camera_id: string; kind: "pattern" | "rule"; text: string; time_scope: string | null; confidence: number | null;
  evidence: { note?: string } | null; status: string; source: string; first_seen: string; last_confirmed: string;
};
