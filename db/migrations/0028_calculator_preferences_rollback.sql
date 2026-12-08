-- Removes the calculator-preferences table only when it is empty.
-- A table that already holds rows is left in place.

DO $$
BEGIN
  IF to_regclass('public.emission_calculator_preferences') IS NULL THEN
    RETURN;
  END IF;
  IF (SELECT count(*) FROM public.emission_calculator_preferences) > 0 THEN
    RAISE EXCEPTION 'emission_calculator_preferences has rows; refusing to drop it';
  END IF;
END $$;

DROP TABLE IF EXISTS public.emission_calculator_preferences;
