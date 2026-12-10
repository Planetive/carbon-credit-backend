-- Drops an empty industrial register. Refuses when any row exists.

DO $$
DECLARE
  occupied boolean;
BEGIN
  IF to_regclass('public.industrial_equipment') IS NULL THEN
    RETURN;
  END IF;
  SELECT EXISTS (SELECT 1 FROM public.industrial_equipment)
      OR EXISTS (SELECT 1 FROM public.industrial_equipment_status)
      OR EXISTS (SELECT 1 FROM public.industrial_meters)
      OR EXISTS (SELECT 1 FROM public.industrial_process_streams)
    INTO occupied;
  IF occupied THEN
    RAISE EXCEPTION 'industrial register has rows; refusing to drop equipment or meters';
  END IF;
END $$;

DROP TABLE IF EXISTS public.industrial_process_streams;
DROP TABLE IF EXISTS public.industrial_meters;
DROP TABLE IF EXISTS public.industrial_equipment_status;
DROP TABLE IF EXISTS public.industrial_equipment;
DROP FUNCTION IF EXISTS app.reject_industrial_delete();
DROP FUNCTION IF EXISTS app.membership_can_edit(uuid);
