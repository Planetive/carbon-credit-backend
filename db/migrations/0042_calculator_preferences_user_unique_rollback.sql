-- Restores UNIQUE (user_id) only when each user still has a single preference row.
-- Do not run this against production from the application change set.

BEGIN;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM public.emission_calculator_preferences
    GROUP BY user_id
    HAVING count(*) > 1
  ) THEN
    RAISE EXCEPTION 'Cannot restore UNIQUE (user_id): a user already has more than one preference row';
  END IF;
END $$;

ALTER TABLE public.emission_calculator_preferences
  ADD CONSTRAINT emission_calculator_preferences_user_id_key UNIQUE (user_id);

COMMIT;
