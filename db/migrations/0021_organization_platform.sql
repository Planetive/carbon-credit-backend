-- Phase B organization platform. Prepared only. Do not apply to production
-- from this change set. Apply on a reviewed copy before any deploy that
-- selects the new activity columns.
--
-- Does not insert industries, grants, or facilities.
-- Does not read profiles.user_type.
-- Does not enable RLS or change database roles.

CREATE TABLE IF NOT EXISTS public.organization_profiles (
  organization_id uuid PRIMARY KEY REFERENCES public.organizations (id) ON DELETE CASCADE,
  customer_type text NOT NULL,
  access_mode text NOT NULL DEFAULT 'legacy',
  countries jsonb NOT NULL DEFAULT '[]'::jsonb,
  configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT organization_profiles_customer_type_check
    CHECK (customer_type IN ('corporate_operator', 'financial_institution', 'mixed')),
  CONSTRAINT organization_profiles_access_mode_check
    CHECK (access_mode IN ('legacy', 'enforced'))
);

CREATE TABLE IF NOT EXISTS public.organization_industries (
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  industry_code text NOT NULL,
  is_primary boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (organization_id, industry_code),
  CONSTRAINT organization_industries_code_check
    CHECK (industry_code IN (
      'financial_services',
      'oil_and_gas',
      'chemical_manufacturing',
      'agriculture',
      'technology',
      'electronics',
      'other'
    ))
);

CREATE UNIQUE INDEX IF NOT EXISTS organization_industries_one_primary
  ON public.organization_industries (organization_id)
  WHERE is_primary;

CREATE TABLE IF NOT EXISTS public.organization_modules (
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  module_code text NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  granted_at timestamptz NOT NULL DEFAULT now(),
  granted_by uuid,
  review_note text NOT NULL DEFAULT '',
  PRIMARY KEY (organization_id, module_code)
);

CREATE TABLE IF NOT EXISTS public.facilities (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  name text NOT NULL,
  country_code text,
  status text NOT NULL DEFAULT 'active',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT facilities_status_check
    CHECK (status IN ('active', 'inactive'))
);

CREATE UNIQUE INDEX IF NOT EXISTS facilities_id_organization_key
  ON public.facilities (id, organization_id);

CREATE INDEX IF NOT EXISTS facilities_organization_id_idx
  ON public.facilities (organization_id);

ALTER TABLE app.emission_activities
  ADD COLUMN IF NOT EXISTS facility_id uuid;

ALTER TABLE app.emission_activities
  ADD COLUMN IF NOT EXISTS idempotency_key text;

CREATE UNIQUE INDEX IF NOT EXISTS emission_assessments_id_organization_key
  ON app.emission_assessments (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS emission_activities_idempotency_key
  ON app.emission_activities (organization_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'emission_activities_facility_same_org_fkey'
  ) THEN
    ALTER TABLE app.emission_activities
      ADD CONSTRAINT emission_activities_facility_same_org_fkey
      FOREIGN KEY (facility_id, organization_id)
      REFERENCES public.facilities (id, organization_id)
      ON DELETE RESTRICT;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'emission_activities_assessment_same_org_fkey'
  ) THEN
    ALTER TABLE app.emission_activities
      ADD CONSTRAINT emission_activities_assessment_same_org_fkey
      FOREIGN KEY (assessment_id, organization_id)
      REFERENCES app.emission_assessments (id, organization_id)
      ON DELETE CASCADE;
  END IF;
END $$;
