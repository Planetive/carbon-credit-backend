-- PGT.4A.3 facility creation idempotency.
-- Prepared only. Do not apply to production or the shared development database.
-- Depends on 0035_financing_register.sql.

ALTER TABLE public.financing_facility
  ADD COLUMN IF NOT EXISTS idempotency_key text;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'financing_facility_idempotency_key_check'
  ) THEN
    ALTER TABLE public.financing_facility
      ADD CONSTRAINT financing_facility_idempotency_key_check
      CHECK (
        idempotency_key IS NULL
        OR (
          char_length(btrim(idempotency_key)) BETWEEN 1 AND 128
          AND idempotency_key = btrim(idempotency_key)
        )
      );
  END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS financing_facility_org_idempotency_key
  ON public.financing_facility (organization_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;

COMMENT ON COLUMN public.financing_facility.idempotency_key IS
  'Optional Idempotency-Key from facility creation. Unique per organisation when present.';
