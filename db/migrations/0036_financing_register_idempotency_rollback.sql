-- Rolls back 0036 idempotency column. Safe when the column is unused.

DROP INDEX IF EXISTS public.financing_facility_org_idempotency_key;

ALTER TABLE public.financing_facility
  DROP CONSTRAINT IF EXISTS financing_facility_idempotency_key_check;

ALTER TABLE public.financing_facility
  DROP COLUMN IF EXISTS idempotency_key;
