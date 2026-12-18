-- PGT.8.1 portfolio / register performance indexes (isolated apply first).
-- Supports effective-snapshot joins, assessment year filters, and proposal lookups.
-- Does not alter RLS, amounts, or classification semantics.
BEGIN;

CREATE INDEX IF NOT EXISTS financing_snapshot_effective_lookup_idx
  ON public.financing_position_snapshot (
    organization_id,
    reporting_year,
    currency,
    is_effective,
    facility_id
  )
  WHERE superseded_by_id IS NULL AND is_effective = true;

CREATE INDEX IF NOT EXISTS financing_snapshot_facility_effective_idx
  ON public.financing_position_snapshot (
    facility_id,
    organization_id,
    reporting_year,
    as_of_date DESC
  )
  WHERE superseded_by_id IS NULL AND is_effective = true;

CREATE INDEX IF NOT EXISTS financing_facility_org_instance_idx
  ON public.financing_facility (organization_id, instance_key);

CREATE INDEX IF NOT EXISTS pgt_assessment_portfolio_filter_idx
  ON public.pgt_assessment (
    organization_id,
    reporting_year,
    currency,
    amount_basis
  );

CREATE INDEX IF NOT EXISTS pgt_assessment_instance_year_idx
  ON public.pgt_assessment (
    organization_id,
    financing_instance_id,
    reporting_year
  );

CREATE INDEX IF NOT EXISTS pgt_classification_proposal_latest_idx
  ON public.pgt_classification_proposal (
    organization_id,
    assessment_id,
    assessment_activity_id,
    created_at DESC
  )
  WHERE reportable = false AND official = false;

COMMIT;
