-- Drops empty fuel and electricity tables. Refuses when any row exists.
-- Restores the F.2B note kinds. Does not drop production, materials, equipment, or meters.

DO $$
DECLARE
  occupied boolean;
  newer_notes boolean;
BEGIN
  IF to_regclass('public.industrial_fuel_records') IS NULL
     AND to_regclass('public.industrial_electricity_records') IS NULL
     AND to_regclass('public.industrial_meter_readings') IS NULL
     AND to_regclass('public.industrial_operating_records') IS NULL THEN
    RETURN;
  END IF;
  SELECT
    (to_regclass('public.industrial_fuel_records') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_fuel_records))
    OR (to_regclass('public.industrial_electricity_records') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_electricity_records))
    OR (to_regclass('public.industrial_meter_readings') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_meter_readings))
    OR (to_regclass('public.industrial_operating_records') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_operating_records))
    INTO occupied;
  IF occupied THEN
    RAISE EXCEPTION 'industrial fuel or electricity rows exist; refusing to drop them';
  END IF;
  SELECT EXISTS (
    SELECT 1 FROM public.industrial_operational_notes
    WHERE subject_kind IN ('fuel', 'electricity', 'meter_reading', 'operating')
  ) INTO newer_notes;
  IF newer_notes THEN
    RAISE EXCEPTION 'industrial fuel or electricity notes exist; refusing to restore the older note constraint';
  END IF;
END $$;

DROP TABLE IF EXISTS public.industrial_operating_records;
DROP TABLE IF EXISTS public.industrial_meter_readings;
DROP TABLE IF EXISTS public.industrial_electricity_records;
DROP TABLE IF EXISTS public.industrial_fuel_records;

ALTER TABLE public.industrial_operational_notes
  DROP CONSTRAINT IF EXISTS industrial_operational_notes_kind_check;

ALTER TABLE public.industrial_operational_notes
  ADD CONSTRAINT industrial_operational_notes_kind_check CHECK (
    subject_kind IN ('production', 'material_movement')
  );
