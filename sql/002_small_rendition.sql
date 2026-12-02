-- A second, cheaper rendition (512px, <=16 frames) so several clips fit one 10k-token request.
ALTER TABLE chunk_media ADD COLUMN IF NOT EXISTS small_path text;
ALTER TABLE chunk_media ADD COLUMN IF NOT EXISTS small_frames int;
