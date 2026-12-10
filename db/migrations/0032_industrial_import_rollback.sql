-- Drops empty import tables. Refuses when provenance or review rows exist.
-- Does not drop equipment, production, fuel, electricity, or other operational records.

DO $$
DECLARE
  occupied boolean;
BEGIN
  IF to_regclass('public.industrial_import_files') IS NULL
     AND to_regclass('public.industrial_import_mappings') IS NULL
     AND to_regclass('public.industrial_import_batches') IS NULL
     AND to_regclass('public.industrial_source_values') IS NULL
     AND to_regclass('public.industrial_import_revisions') IS NULL THEN
    RETURN;
  END IF;
  SELECT
    (to_regclass('public.industrial_import_files') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_import_files))
    OR (to_regclass('public.industrial_import_mappings') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_import_mappings))
    OR (to_regclass('public.industrial_import_batches') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_import_batches))
    OR (to_regclass('public.industrial_source_values') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_source_values))
    OR (to_regclass('public.industrial_import_revisions') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_import_revisions))
    INTO occupied;
  IF occupied THEN
    RAISE EXCEPTION 'industrial import rows exist; refusing to drop them';
  END IF;
END $$;

DROP TABLE IF EXISTS public.industrial_import_revisions;
DROP TABLE IF EXISTS public.industrial_source_values;
DROP TABLE IF EXISTS public.industrial_import_batches;
DROP TABLE IF EXISTS public.industrial_import_mappings;
DROP TABLE IF EXISTS public.industrial_import_files;
