-- Phase D onboarding answers. Prepared only. Do not apply to production.
-- Apply after 0026_membership_admin_controls.sql.
-- Stores questionnaire answers. Does not grant modules and does not change access_mode.

CREATE TABLE IF NOT EXISTS public.onboarding_responses (
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  question_code text NOT NULL,
  answer jsonb NOT NULL,
  answered_by uuid REFERENCES public.users (id) ON DELETE SET NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (organization_id, question_code),
  CONSTRAINT onboarding_responses_code_check CHECK (
    char_length(question_code) BETWEEN 1 AND 80
  )
);

REVOKE ALL ON TABLE public.onboarding_responses FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.onboarding_responses TO rethink_app;

ALTER TABLE public.onboarding_responses ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_responses FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_select ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_insert ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_update ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_delete ON public.onboarding_responses;

CREATE POLICY onboarding_select ON public.onboarding_responses
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );

CREATE POLICY onboarding_insert ON public.onboarding_responses
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_org_admin((SELECT app.current_organization_id())))
  );

CREATE POLICY onboarding_update ON public.onboarding_responses
  FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_org_admin((SELECT app.current_organization_id())))
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_org_admin((SELECT app.current_organization_id())))
  );

CREATE POLICY onboarding_delete ON public.onboarding_responses
  FOR DELETE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_org_admin((SELECT app.current_organization_id())))
  );
