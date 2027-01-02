-- ==============================================================================
-- Auto-Data-Extractor Microservice Schema Migration 004
-- Adds archived source PDF path and manual verification metadata to extractor_jobs
-- ==============================================================================

ALTER TABLE extractor_jobs
  ADD COLUMN IF NOT EXISTS file_storage_path TEXT NULL,
  ADD COLUMN IF NOT EXISTS verified_by UUID NULL REFERENCES users(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ NULL,
  ADD COLUMN IF NOT EXISTS verification_note TEXT NULL;

CREATE INDEX IF NOT EXISTS idx_extractor_jobs_target_shift
  ON extractor_jobs (target_daily_shift_id, created_at DESC)
  WHERE target_daily_shift_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_extractor_jobs_store_date_shift
  ON extractor_jobs (store_id, report_date, shift_type, created_at DESC)
  WHERE store_id IS NOT NULL;
