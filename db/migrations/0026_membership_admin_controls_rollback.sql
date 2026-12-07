-- Rollback for 0026. Prepared only. Not applied to production.
-- Restores the Phase C policies. Keeps platform_administrators,
-- platform_admin_secrets, invitation columns, and company-emission ownership.
-- Apply this before 0024_enterprise_rls_rollback.sql.

DROP TRIGGER IF EXISTS user_organizations_identity_guard ON public.user_organizations;
DROP TRIGGER IF EXISTS organization_profiles_protect_access_mode ON public.organization_profiles;
DROP TRIGGER IF EXISTS organization_invitations_field_guard ON public.organization_invitations;
DROP FUNCTION IF EXISTS app.membership_identity_guard();
DROP FUNCTION IF EXISTS app.protect_organization_access_mode();
DROP FUNCTION IF EXISTS app.invitation_field_guard();

DROP POLICY IF EXISTS organization_profiles_select ON public.organization_profiles;
DROP POLICY IF EXISTS organization_profiles_insert ON public.organization_profiles;
DROP POLICY IF EXISTS organization_profiles_update ON public.organization_profiles;
DROP POLICY IF EXISTS organization_modules_select ON public.organization_modules;
DROP POLICY IF EXISTS organization_modules_write ON public.organization_modules;
DROP POLICY IF EXISTS platform_admin_events_select ON public.platform_admin_events;
DROP POLICY IF EXISTS platform_admin_events_insert ON public.platform_admin_events;
DROP POLICY IF EXISTS membership_select ON public.user_organizations;
DROP POLICY IF EXISTS membership_insert ON public.user_organizations;
DROP POLICY IF EXISTS membership_update ON public.user_organizations;
DROP POLICY IF EXISTS membership_delete ON public.user_organizations;
DROP POLICY IF EXISTS organizations_select ON public.organizations;
DROP POLICY IF EXISTS organizations_insert ON public.organizations;
DROP POLICY IF EXISTS organizations_update ON public.organizations;
DROP POLICY IF EXISTS organizations_delete ON public.organizations;
DROP POLICY IF EXISTS invitations_select ON public.organization_invitations;
DROP POLICY IF EXISTS invitations_insert ON public.organization_invitations;
DROP POLICY IF EXISTS invitations_update ON public.organization_invitations;
DROP POLICY IF EXISTS factor_library_audit_tenant ON ref.factor_library_audit;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT n.nspname AS schema_name, c.relname AS table_name
    FROM pg_policy p
    JOIN pg_class c ON c.oid = p.polrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE p.polname = 'tenant_isolation'
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I.%I', rec.schema_name, rec.table_name);
  END LOOP;
END $$;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT c.table_schema, c.table_name
    FROM information_schema.columns c
    WHERE c.column_name = 'organization_id'
      AND c.table_schema IN ('app', 'public', 'ref')
      AND c.udt_name = 'uuid'
      AND NOT (
        c.table_schema = 'public' AND c.table_name IN (
          'user_organizations',
          'emission_activities',
          'emission_assessments',
          'organization_invitations',
          'onboarding_responses'
        )
      )
      AND NOT (
        c.table_schema = 'ref' AND c.table_name IN (
          'factor_library_entries',
          'factor_library_audit'
        )
      )
  LOOP
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I.%I FOR ALL TO rethink_app '
      'USING (organization_id = (SELECT app.current_organization_id())) '
      'WITH CHECK (organization_id = (SELECT app.current_organization_id()))',
      rec.table_schema, rec.table_name
    );
  END LOOP;
END $$;

CREATE POLICY membership_isolation ON public.user_organizations
  FOR ALL TO rethink_app
  USING (
    user_id = (SELECT app.current_user_id())
    OR organization_id = (SELECT app.current_organization_id())
  )
  WITH CHECK (
    user_id = (SELECT app.current_user_id())
    OR organization_id = (SELECT app.current_organization_id())
  );

CREATE POLICY organizations_isolation ON public.organizations
  FOR ALL TO rethink_app
  USING (
    id = (SELECT app.current_organization_id())
    OR id IN (
      SELECT uo.organization_id
      FROM public.user_organizations uo
      WHERE uo.user_id = (SELECT app.current_user_id())
    )
  )
  WITH CHECK (
    id = (SELECT app.current_organization_id())
    OR created_by = (SELECT app.current_user_id())
  );

ALTER TABLE public.organization_invitations NO FORCE ROW LEVEL SECURITY;
ALTER TABLE public.organization_invitations DISABLE ROW LEVEL SECURITY;
ALTER TABLE ref.factor_library_audit NO FORCE ROW LEVEL SECURITY;
ALTER TABLE ref.factor_library_audit DISABLE ROW LEVEL SECURITY;

DROP FUNCTION IF EXISTS app.invitation_by_token(text);
DROP FUNCTION IF EXISTS app.invitation_grants_role(uuid, text);
DROP FUNCTION IF EXISTS app.pending_invitation(uuid);
DROP FUNCTION IF EXISTS app.current_user_is_platform_admin();
DROP FUNCTION IF EXISTS app.platform_admin_session();
DROP FUNCTION IF EXISTS app.organization_has_any_membership(uuid);
DROP FUNCTION IF EXISTS app.user_organization_ids();
DROP FUNCTION IF EXISTS app.is_org_admin(uuid);
DROP FUNCTION IF EXISTS app.is_active_member(uuid);
DROP FUNCTION IF EXISTS app.active_membership_role(uuid);
