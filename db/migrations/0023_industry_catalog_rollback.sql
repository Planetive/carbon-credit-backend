-- Rollback for 0023_industry_catalog.sql. Prepared only. Not applied to production.
-- Run this before 0021_organization_platform_rollback.sql.
-- Restores the Phase B industry CHECK so the schema matches 0021.
-- Precondition: every organization_industries.industry_code is one of the
-- seven codes below. Catalog-only codes must be removed first; this script
-- does not delete customer industry assignments.

ALTER TABLE public.organization_industries
  DROP CONSTRAINT IF EXISTS organization_industries_code_fkey;

ALTER TABLE public.industry_catalog
  DROP CONSTRAINT IF EXISTS industry_catalog_parent_fkey;

DROP TABLE IF EXISTS public.industry_catalog;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'organization_industries_code_check'
  ) AND EXISTS (
    SELECT 1
    FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'organization_industries'
  ) THEN
    ALTER TABLE public.organization_industries
      ADD CONSTRAINT organization_industries_code_check
      CHECK (industry_code IN (
        'financial_services',
        'oil_and_gas',
        'chemical_manufacturing',
        'agriculture',
        'technology',
        'electronics',
        'other'
      ));
  END IF;
END $$;
