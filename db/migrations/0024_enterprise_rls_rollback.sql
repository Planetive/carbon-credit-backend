-- Rollback for 0024_enterprise_rls.sql. Prepared only. Not applied to production.
-- Drops policies, the new-organization trigger, and the runtime role grants.
-- Keeps company_emissions.organization_id and platform_admin_events so a
-- rollback does not discard ownership evidence. Dropping those is a separate
-- reviewed step after a backup.

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, p.polname AS policy_name
    FROM pg_policy p
    JOIN pg_class c ON c.oid = p.polrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('app', 'public', 'ref')
      AND p.polname IN (
        'tenant_isolation',
        'membership_isolation',
        'organizations_isolation',
        'users_self',
        'users_update_self',
        'users_register',
        'profiles_self',
        'factor_datasets_read',
        'factor_rows_read',
        'factor_library_read',
        'factor_library_insert',
        'factor_library_update',
        'factor_library_delete'
      )
  LOOP
    EXECUTE format(
      'DROP POLICY IF EXISTS %I ON %I.%I',
      rec.policy_name, rec.schema_name, rec.table_name
    );
  END LOOP;
END $$;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT n.nspname AS schema_name, c.relname AS table_name
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('app', 'public', 'ref')
      AND c.relkind = 'r'
      AND c.relrowsecurity
  LOOP
    EXECUTE format(
      'ALTER TABLE %I.%I NO FORCE ROW LEVEL SECURITY',
      rec.schema_name, rec.table_name
    );
    EXECUTE format(
      'ALTER TABLE %I.%I DISABLE ROW LEVEL SECURITY',
      rec.schema_name, rec.table_name
    );
  END LOOP;
END $$;

DROP TRIGGER IF EXISTS organizations_protect_new ON public.organizations;
DROP FUNCTION IF EXISTS app.protect_new_organization();
DROP FUNCTION IF EXISTS app.lookup_user_by_email(text);
DROP FUNCTION IF EXISTS app.current_organization_id();
DROP FUNCTION IF EXISTS app.current_user_id();

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_app') THEN
    REVOKE ALL ON SCHEMA app, public, ref FROM rethink_app;
  END IF;
END $$;
