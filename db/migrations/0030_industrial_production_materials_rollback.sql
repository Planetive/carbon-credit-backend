-- Drops an empty production and material register. Refuses when any row exists.
-- Does not drop equipment, meters, or the functions owned by migration 0029.

DO $$
DECLARE
  occupied boolean;
BEGIN
  IF to_regclass('public.industrial_products') IS NULL
     AND to_regclass('public.industrial_materials') IS NULL
     AND to_regclass('public.industrial_production_records') IS NULL
     AND to_regclass('public.industrial_material_movements') IS NULL
     AND to_regclass('public.industrial_operational_notes') IS NULL THEN
    RETURN;
  END IF;
  SELECT
    (to_regclass('public.industrial_products') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_products))
    OR (to_regclass('public.industrial_materials') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_materials))
    OR (to_regclass('public.industrial_production_records') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_production_records))
    OR (to_regclass('public.industrial_material_movements') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_material_movements))
    OR (to_regclass('public.industrial_operational_notes') IS NOT NULL AND EXISTS (SELECT 1 FROM public.industrial_operational_notes))
    INTO occupied;
  IF occupied THEN
    RAISE EXCEPTION 'industrial production or material rows exist; refusing to drop them';
  END IF;
END $$;

DROP TABLE IF EXISTS public.industrial_operational_notes;
DROP TABLE IF EXISTS public.industrial_material_movements;
DROP TABLE IF EXISTS public.industrial_production_records;
DROP TABLE IF EXISTS public.industrial_materials;
DROP TABLE IF EXISTS public.industrial_products;
