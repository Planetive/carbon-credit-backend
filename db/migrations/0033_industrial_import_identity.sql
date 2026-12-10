-- F.2E: a workbook row is identified by its business key, not by the cell coordinate.
-- Does not delete operational records or source evidence.

ALTER TABLE public.industrial_source_values
  ADD COLUMN IF NOT EXISTS row_key text;

UPDATE public.industrial_source_values
  SET row_key = 'row:' || row_number::text
  WHERE row_key IS NULL;

ALTER TABLE public.industrial_source_values
  ALTER COLUMN row_key SET NOT NULL;

ALTER TABLE public.industrial_source_values
  DROP CONSTRAINT IF EXISTS industrial_source_values_identity_key;

ALTER TABLE public.industrial_source_values
  ADD CONSTRAINT industrial_source_values_identity_key UNIQUE (
    organization_id, facility_id, mapping_name, record_type, sheet_name, row_key, field_key
  );

ALTER TABLE public.industrial_import_revisions
  ADD COLUMN IF NOT EXISTS effect text NOT NULL DEFAULT 'replace';

ALTER TABLE public.industrial_import_revisions
  DROP CONSTRAINT IF EXISTS industrial_import_revisions_effect_check;

ALTER TABLE public.industrial_import_revisions
  ADD CONSTRAINT industrial_import_revisions_effect_check
  CHECK (effect IN ('replace', 'unlinked'));
