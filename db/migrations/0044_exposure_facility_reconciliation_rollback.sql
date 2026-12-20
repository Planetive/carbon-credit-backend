-- Roll back FI.3 exposure reconciliation confirmations only.
-- Exposures, financing facilities, snapshots, PCAF inputs and results are preserved.

BEGIN;

DROP POLICY IF EXISTS exposure_reconciliation_delete ON public.exposure_facility_reconciliation;
DROP POLICY IF EXISTS exposure_reconciliation_update ON public.exposure_facility_reconciliation;
DROP POLICY IF EXISTS exposure_reconciliation_insert ON public.exposure_facility_reconciliation;
DROP POLICY IF EXISTS exposure_reconciliation_select ON public.exposure_facility_reconciliation;
DROP TABLE IF EXISTS public.exposure_facility_reconciliation;

COMMIT;
