-- Roll back PGT.5C.1 activity eligibility + measurement tables only.
-- Isolated local pilot. Does not modify assessments or classification proposals.
BEGIN;

DROP POLICY IF EXISTS pgt_activity_measurement_tenant ON public.pgt_activity_measurement;
DROP POLICY IF EXISTS pgt_activity_eligibility_tenant ON public.pgt_activity_eligibility;

DROP TABLE IF EXISTS public.pgt_activity_measurement;
DROP TABLE IF EXISTS public.pgt_activity_eligibility;

COMMIT;
