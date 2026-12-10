-- Removes the business-key identity columns. Refuses when that would make cell
-- coordinates collide. Does not delete source rows, revisions, or operational records.

DO $$
BEGIN
  IF to_regclass('public.industrial_source_values') IS NULL THEN
    RETURN;
  END IF;
  IF EXISTS (
    SELECT 1
    FROM public.industrial_source_values
    GROUP BY organization_id, facility_id, mapping_name, record_type, sheet_name, cell_ref, field_key
    HAVING count(*) > 1
  ) THEN
    RAISE EXCEPTION 'import cell identity is ambiguous; refusing to drop row keys';
  END IF;
END $$;

ALTER TABLE IF EXISTS public.industrial_import_revisions
  DROP CONSTRAINT IF EXISTS industrial_import_revisions_effect_check;

ALTER TABLE IF EXISTS public.industrial_import_revisions
  DROP COLUMN IF EXISTS effect;

ALTER TABLE IF EXISTS public.industrial_source_values
  DROP CONSTRAINT IF EXISTS industrial_source_values_identity_key;

ALTER TABLE IF EXISTS public.industrial_source_values
  DROP COLUMN IF EXISTS row_key;

DO $$
BEGIN
  IF to_regclass('public.industrial_source_values') IS NULL THEN
    RETURN;
  END IF;
  ALTER TABLE public.industrial_source_values
    ADD CONSTRAINT industrial_source_values_identity_key UNIQUE (
      organization_id, facility_id, mapping_name, record_type, sheet_name, cell_ref, field_key
    );
END $$;
