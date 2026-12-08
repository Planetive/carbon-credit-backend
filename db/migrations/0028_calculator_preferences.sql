-- Calculator mode and Scope 1 screening, one row per user and organization.
-- Prepared only. Do not apply to production from this change set.
--
-- 0013 and 0024 alter public.emission_calculator_preferences only when the
-- table already exists. A database built from 0021 onward never received it,
-- and the calculator then failed with a missing relation. This file creates
-- the current shape. It does not grant modules and does not change access_mode.
-- A user-only primary key is removed so the same person can keep a separate
-- row in each organization. Existing rows are not assigned to an organization.

CREATE TABLE IF NOT EXISTS public.emission_calculator_preferences (
  user_id uuid NOT NULL,
  organization_id uuid,
  has_lca_data boolean,
  calculation_mode text,
  initial_questionnaire_completed boolean NOT NULL DEFAULT false,
  scope1_screening jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.emission_calculator_preferences
  ADD COLUMN IF NOT EXISTS organization_id uuid,
  ADD COLUMN IF NOT EXISTS has_lca_data boolean,
  ADD COLUMN IF NOT EXISTS calculation_mode text,
  ADD COLUMN IF NOT EXISTS initial_questionnaire_completed boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS scope1_screening jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();

DO $$
DECLARE
  constraint_name text;
  key_columns text;
BEGIN
  SELECT c.conname,
         string_agg(a.attname, ',' ORDER BY k.ord)
    INTO constraint_name, key_columns
  FROM pg_constraint c
  JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
  JOIN pg_attribute a
    ON a.attrelid = c.conrelid
   AND a.attnum = k.attnum
  WHERE c.conrelid = 'public.emission_calculator_preferences'::regclass
    AND c.contype = 'p'
  GROUP BY c.conname;
  IF key_columns = 'user_id' THEN
    EXECUTE format(
      'ALTER TABLE public.emission_calculator_preferences DROP CONSTRAINT %I',
      constraint_name
    );
  END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS emission_calculator_preferences_user_org
  ON public.emission_calculator_preferences (user_id, organization_id)
  WHERE organization_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS emission_calculator_preferences_user_unassigned
  ON public.emission_calculator_preferences (user_id)
  WHERE organization_id IS NULL;

REVOKE ALL ON TABLE public.emission_calculator_preferences FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.emission_calculator_preferences TO rethink_app;

ALTER TABLE public.emission_calculator_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.emission_calculator_preferences FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation ON public.emission_calculator_preferences;
CREATE POLICY tenant_isolation ON public.emission_calculator_preferences
  FOR ALL TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND user_id = (SELECT app.current_user_id())
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND user_id = (SELECT app.current_user_id())
  );
