-- Rollback PGT.8.1 portfolio performance indexes only.
BEGIN;

DROP INDEX IF EXISTS public.pgt_classification_proposal_latest_idx;
DROP INDEX IF EXISTS public.pgt_assessment_instance_year_idx;
DROP INDEX IF EXISTS public.pgt_assessment_portfolio_filter_idx;
DROP INDEX IF EXISTS public.financing_facility_org_instance_idx;
DROP INDEX IF EXISTS public.financing_snapshot_facility_effective_idx;
DROP INDEX IF EXISTS public.financing_snapshot_effective_lookup_idx;

COMMIT;
