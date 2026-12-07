-- Rollback for 0027_onboarding_responses.sql. Prepared only.
-- Apply this before 0026_membership_admin_controls_rollback.sql.
-- Drops saved questionnaire answers. Does not change grants or access_mode.

DROP POLICY IF EXISTS onboarding_select ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_insert ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_update ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_delete ON public.onboarding_responses;
DROP POLICY IF EXISTS tenant_isolation ON public.onboarding_responses;
DROP TABLE IF EXISTS public.onboarding_responses;
