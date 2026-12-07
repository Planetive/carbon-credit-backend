-- Rollback for 0021_organization_platform.sql. Prepared only. Not applied to production.
-- Run 0023_industry_catalog_rollback.sql first when 0023 has been applied.
-- Drops platform tables and the activity columns added by 0021.
-- Does not drop app.emission_activities or app.emission_assessments.
-- Does not change roles, row-level security, grants, or formulas.

ALTER TABLE app.emission_activities
  DROP CONSTRAINT IF EXISTS emission_activities_facility_same_org_fkey;

ALTER TABLE app.emission_activities
  DROP CONSTRAINT IF EXISTS emission_activities_assessment_same_org_fkey;

DROP INDEX IF EXISTS app.emission_activities_idempotency_key;
DROP INDEX IF EXISTS app.emission_assessments_id_organization_key;

ALTER TABLE app.emission_activities
  DROP COLUMN IF EXISTS facility_id;

ALTER TABLE app.emission_activities
  DROP COLUMN IF EXISTS idempotency_key;

DROP TABLE IF EXISTS public.facilities;
DROP TABLE IF EXISTS public.organization_modules;
DROP TABLE IF EXISTS public.organization_industries;
DROP TABLE IF EXISTS public.organization_profiles;
