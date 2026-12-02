-- Phase 2: knowledge base (vocabulary, summaries, patterns/rules, pages) and the normality model.

-- Free-text labels from the VLM mapped to countable canonical labels.
CREATE TABLE IF NOT EXISTS vocabulary (
    kind        text NOT NULL,              -- entity | verb
    label       text NOT NULL,
    canonical   text NOT NULL,
    similarity  real,
    occurrences int NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, label)
);
ALTER TABLE observation_entities ADD COLUMN IF NOT EXISTS canonical_location text;
CREATE INDEX IF NOT EXISTS observation_entities_canonical ON observation_entities (camera_id, canonical_type);
CREATE INDEX IF NOT EXISTS observation_actions_canonical ON observation_actions (camera_id, canonical_verb);

-- Hourly and daily roll-ups: statistics plus a written summary. The hour rows are the unit the normality
-- baselines are computed from.
CREATE TABLE IF NOT EXISTS summaries (
    id           bigserial PRIMARY KEY,
    camera_id    text NOT NULL REFERENCES cameras(id),
    level        text NOT NULL,             -- hour | day
    period_start timestamptz NOT NULL,
    period_end   timestamptz NOT NULL,
    slot         text,                      -- hour rows: weekday-14 / weekend-03 ...
    online_s     real NOT NULL,
    stats        jsonb NOT NULL,
    summary      text,
    model        text,
    complete     boolean NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (camera_id, level, period_start)
);
CREATE INDEX IF NOT EXISTS summaries_camera_level ON summaries (camera_id, level, period_start);

-- Per-chunk normality signals.
CREATE TABLE IF NOT EXISTS chunk_scores (
    chunk_id    bigint PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    camera_id   text NOT NULL,
    started_at  timestamptz NOT NULL,
    slot        text NOT NULL,
    signals     jsonb NOT NULL,
    score       real NOT NULL,
    learning    boolean NOT NULL,
    candidate   boolean NOT NULL,
    version     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chunk_scores_camera_time ON chunk_scores (camera_id, started_at);

CREATE TABLE IF NOT EXISTS anomalies (
    id            bigserial PRIMARY KEY,
    chunk_id      bigint NOT NULL UNIQUE REFERENCES chunks(id) ON DELETE CASCADE,
    camera_id     text NOT NULL,
    started_at    timestamptz NOT NULL,
    score         real NOT NULL,
    reasons       jsonb NOT NULL,
    status        text NOT NULL DEFAULT 'candidate',   -- candidate | confirmed | review | dismissed
    verdict       jsonb,
    severity      text,
    category      text,
    explanation   text,
    references_   bigint[],
    feedback      text,                                -- real | normal
    feedback_note text,
    feedback_at   timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS anomalies_camera_time ON anomalies (camera_id, started_at);
CREATE INDEX IF NOT EXISTS anomalies_status ON anomalies (status);

-- Learned knowledge: patterns (what normally happens) and rules (what would be abnormal), with evidence.
-- Operators can approve, reject or edit; induction never overwrites approved or rejected items.
CREATE TABLE IF NOT EXISTS knowledge_items (
    id              bigserial PRIMARY KEY,
    camera_id       text NOT NULL REFERENCES cameras(id),
    kind            text NOT NULL,                     -- pattern | rule
    text            text NOT NULL,
    time_scope      text,
    confidence      real,
    evidence        jsonb NOT NULL DEFAULT '{}',
    status          text NOT NULL DEFAULT 'learned',   -- learned | approved | rejected | retired
    source          text NOT NULL,                     -- induced | operator | feedback
    first_seen      timestamptz NOT NULL DEFAULT now(),
    last_confirmed  timestamptz NOT NULL DEFAULT now(),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS knowledge_items_camera ON knowledge_items (camera_id, status);

-- The rendered per-camera knowledge page (also written to data/kb/<camera>.md).
CREATE TABLE IF NOT EXISTS knowledge_pages (
    id          bigserial PRIMARY KEY,
    camera_id   text NOT NULL REFERENCES cameras(id),
    version     int NOT NULL,
    markdown    text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (camera_id, version)
);
