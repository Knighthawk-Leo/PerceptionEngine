CREATE TABLE IF NOT EXISTS kv (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cameras (
    id         text PRIMARY KEY,
    name       text NOT NULL,
    rtsp_url   text NOT NULL,
    timezone   text NOT NULL,
    enabled    boolean NOT NULL DEFAULT true,
    config     jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- The camera card: what this camera looks at. Versioned so a re-pointed camera gets a new profile.
CREATE TABLE IF NOT EXISTS camera_profiles (
    id          bigserial PRIMARY KEY,
    camera_id   text NOT NULL REFERENCES cameras(id),
    version     int NOT NULL,
    card        jsonb NOT NULL,
    card_text   text NOT NULL,
    source      text NOT NULL,
    model       text,
    valid_from  timestamptz NOT NULL DEFAULT now(),
    valid_to    timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (camera_id, version)
);

-- Connected intervals. A gap between chunks inside a session means "no motion"; outside a session means "camera offline".
CREATE TABLE IF NOT EXISTS stream_sessions (
    id          bigserial PRIMARY KEY,
    camera_id   text NOT NULL REFERENCES cameras(id),
    started_at  timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL,
    ended_at    timestamptz,
    end_reason  text,
    width       int,
    height      int,
    fps         real,
    codec       text
);
CREATE INDEX IF NOT EXISTS stream_sessions_camera ON stream_sessions (camera_id, started_at);

CREATE TABLE IF NOT EXISTS chunks (
    id                 bigserial PRIMARY KEY,
    camera_id          text NOT NULL REFERENCES cameras(id),
    session_id         bigint REFERENCES stream_sessions(id),
    started_at         timestamptz NOT NULL,
    ended_at           timestamptz NOT NULL,
    duration_s         real NOT NULL,
    path               text NOT NULL UNIQUE,
    size_bytes         bigint NOT NULL,
    width              int,
    height             int,
    fps                real,
    codec              text,
    motion_mean        real NOT NULL,
    motion_peak        real NOT NULL,
    motion_timeline    jsonb NOT NULL,
    motion_grid        jsonb NOT NULL,
    cut_reason         text NOT NULL,
    continues_chunk_id bigint REFERENCES chunks(id),
    profile_version    int,
    created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chunks_camera_time ON chunks (camera_id, started_at);
CREATE INDEX IF NOT EXISTS chunks_time ON chunks (started_at);

CREATE TABLE IF NOT EXISTS snapshots (
    id           bigserial PRIMARY KEY,
    camera_id    text NOT NULL REFERENCES cameras(id),
    taken_at     timestamptz NOT NULL,
    path         text NOT NULL UNIQUE,
    motion_score real,
    reason       text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS snapshots_camera_time ON snapshots (camera_id, taken_at);

-- One row per (chunk, stage). model_version records what produced the output, so a model swap re-runs only that stage.
CREATE TABLE IF NOT EXISTS jobs (
    id            bigserial PRIMARY KEY,
    chunk_id      bigint NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    stage         text NOT NULL,
    status        text NOT NULL DEFAULT 'pending',
    attempts      int NOT NULL DEFAULT 0,
    run_after     timestamptz NOT NULL DEFAULT now(),
    locked_by     text,
    locked_at     timestamptz,
    model_version text,
    last_error    text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chunk_id, stage)
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (stage, chunk_id) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS chunk_media (
    chunk_id     bigint PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    proxy_path   text NOT NULL,
    proxy_fps    real NOT NULL,
    proxy_frames int NOT NULL,
    proxy_width  int NOT NULL,
    proxy_height int NOT NULL,
    thumbs       jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- Structured VLM facts for a chunk.
CREATE TABLE IF NOT EXISTS observations (
    chunk_id       bigint PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    camera_id      text NOT NULL REFERENCES cameras(id),
    started_at     timestamptz NOT NULL,
    model          text NOT NULL,
    prompt_version text NOT NULL,
    summary        text NOT NULL,
    activity_level text NOT NULL,
    motion_source  text NOT NULL,
    facts          jsonb NOT NULL,
    facts_text     text NOT NULL,
    tags           text[] NOT NULL DEFAULT '{}',
    unusual_count  int NOT NULL DEFAULT 0,
    search         tsvector GENERATED ALWAYS AS (to_tsvector('english', summary || ' ' || facts_text)) STORED,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS observations_search ON observations USING gin (search);
CREATE INDEX IF NOT EXISTS observations_camera_time ON observations (camera_id, started_at);

CREATE TABLE IF NOT EXISTS observation_entities (
    id              bigserial PRIMARY KEY,
    chunk_id        bigint NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    camera_id       text NOT NULL,
    started_at      timestamptz NOT NULL,
    ref             text NOT NULL,
    type            text NOT NULL,
    canonical_type  text,
    count           int NOT NULL,
    attributes      text[] NOT NULL DEFAULT '{}',
    location        text,
    box             int[],
    first_seen_s    real,
    last_seen_s     real
);
CREATE INDEX IF NOT EXISTS observation_entities_camera_time ON observation_entities (camera_id, started_at);
CREATE INDEX IF NOT EXISTS observation_entities_type ON observation_entities (type);

CREATE TABLE IF NOT EXISTS observation_actions (
    id              bigserial PRIMARY KEY,
    chunk_id        bigint NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    camera_id       text NOT NULL,
    started_at      timestamptz NOT NULL,
    actor           text NOT NULL,
    verb            text NOT NULL,
    canonical_verb  text,
    object          text,
    from_location   text,
    to_location     text,
    start_s         real,
    end_s           real,
    description     text NOT NULL
);
CREATE INDEX IF NOT EXISTS observation_actions_camera_time ON observation_actions (camera_id, started_at);
CREATE INDEX IF NOT EXISTS observation_actions_verb ON observation_actions (verb);
