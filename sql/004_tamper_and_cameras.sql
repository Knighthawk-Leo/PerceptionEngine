-- Camera-view events seen by the recorder (view lost, large occlusion, global change), per chunk.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS events jsonb NOT NULL DEFAULT '[]';
-- Cameras are managed from the console; the database is the source of truth after the first seed.
ALTER TABLE cameras ADD COLUMN IF NOT EXISTS deleted_at timestamptz;
