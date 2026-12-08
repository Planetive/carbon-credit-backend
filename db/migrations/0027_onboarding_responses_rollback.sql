-- Rollback for 0027_onboarding_responses.sql. Prepared only.
-- Apply this before 0026_membership_admin_controls_rollback.sql.
-- Drops the table only when it is empty. Saved answers are customer information and stay.
-- Does not change grants or access_mode.

DO $$
BEGIN
  IF to_regclass('public.onboarding_responses') IS NULL THEN
    RETURN;
  END IF;
  IF (SELECT count(*) FROM public.onboarding_responses) > 0 THEN
    RAISE EXCEPTION 'onboarding_responses has rows; refusing to drop customer answers';
  END IF;
END $$;

DROP POLICY IF EXISTS onboarding_select ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_insert ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_update ON public.onboarding_responses;
DROP POLICY IF EXISTS onboarding_delete ON public.onboarding_responses;
DROP POLICY IF EXISTS tenant_isolation ON public.onboarding_responses;
DROP TABLE IF EXISTS public.onboarding_responses;
