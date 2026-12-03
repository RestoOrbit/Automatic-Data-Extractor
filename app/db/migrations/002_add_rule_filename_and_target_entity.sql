-- ==============================================================================
-- Auto-Data-Extractor Microservice Schema Migration 002
-- Adds filename_pattern and target_entity to extractor_rules for extensible
-- mail + PDF + system field routing definitions.
-- ==============================================================================

ALTER TABLE extractor_rules
  ADD COLUMN IF NOT EXISTS filename_pattern VARCHAR(255) NULL;

ALTER TABLE extractor_rules
  ADD COLUMN IF NOT EXISTS target_entity VARCHAR(100) NOT NULL DEFAULT 'daily_shifts';
