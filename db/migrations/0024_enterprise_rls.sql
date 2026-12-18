-- Phase C enterprise isolation. Prepared only. Do not apply to production
-- from this change set.
--
-- Apply after 0021 and 0023. Does not grant modules and does not change
-- access_mode on existing organizations.
--
-- rethink_app is the runtime role: LOGIN, NOSUPERUSER, NOBYPASSRLS.
-- No password is set here. The operator sets it out of band.
-- rethink_migrate is the migration role and is NOLOGIN until an operator
-- uses it for a reviewed release. The API must not connect as that role.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_migrate') THEN
    CREATE ROLE rethink_migrate NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_app') THEN
    CREATE ROLE rethink_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  ELSE
    ALTER ROLE rethink_app NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS app;

CREATE OR REPLACE FUNCTION app.current_organization_id()
RETURNS uuid
LANGUAGE sql
STABLE
AS $$
  SELECT CASE
    WHEN current_setting('app.current_organization_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN current_setting('app.current_organization_id', true)::uuid
    ELSE NULL
  END
$$;

CREATE OR REPLACE FUNCTION app.current_user_id()
RETURNS uuid
LANGUAGE sql
STABLE
AS $$
  SELECT CASE
    WHEN current_setting('app.current_user_id', true)
         ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN current_setting('app.current_user_id', true)::uuid
    ELSE NULL
  END
$$;

-- Email lookup for login, before a user id exists. The owner of this
-- function reads users. public.users is not FORCE RLS so that owner can
-- read it. rethink_app still cannot.
CREATE OR REPLACE FUNCTION app.lookup_user_by_email(p_email text)
RETURNS TABLE (id uuid, email text, password_hash text, email_confirmed boolean)
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT u.id, u.email::text, u.password_hash, u.email_confirmed
  FROM public.users u
  WHERE lower(u.email::text) = lower(p_email)
  LIMIT 1
$$;

REVOKE ALL ON FUNCTION app.lookup_user_by_email(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.lookup_user_by_email(text) TO rethink_app;
GRANT EXECUTE ON FUNCTION app.current_organization_id() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.current_user_id() TO rethink_app;

-- New organizations from any insert path start enforced, with no grants.
CREATE OR REPLACE FUNCTION app.protect_new_organization()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  PERFORM set_config('app.current_organization_id', NEW.id::text, true);
  INSERT INTO public.organization_profiles (
    organization_id, customer_type, access_mode, countries, configuration
  ) VALUES (
    NEW.id,
    'corporate_operator',
    'enforced',
    '[]'::jsonb,
    jsonb_build_object('source', 'organization_insert')
  )
  ON CONFLICT (organization_id) DO NOTHING;
  RETURN NEW;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'organizations'
  ) AND NOT EXISTS (
    SELECT 1 FROM pg_trigger WHERE tgname = 'organizations_protect_new'
  ) THEN
    CREATE TRIGGER organizations_protect_new
      AFTER INSERT ON public.organizations
      FOR EACH ROW
      EXECUTE FUNCTION app.protect_new_organization();
  END IF;
END $$;

-- Historical company emissions stay unassigned until 0025.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'company_emissions'
  ) THEN
    ALTER TABLE public.company_emissions
      ADD COLUMN IF NOT EXISTS organization_id uuid;
    ALTER TABLE public.company_emissions
      ADD COLUMN IF NOT EXISTS ownership_status text;
    UPDATE public.company_emissions
      SET ownership_status = 'review'
      WHERE organization_id IS NULL
        AND (ownership_status IS NULL OR ownership_status = '');
    CREATE INDEX IF NOT EXISTS company_emissions_organization_id_idx
      ON public.company_emissions (organization_id);
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'company_emissions_ownership_status_check'
  ) AND EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'company_emissions'
  ) THEN
    ALTER TABLE public.company_emissions
      ADD CONSTRAINT company_emissions_ownership_status_check
      CHECK (ownership_status IS NULL OR ownership_status IN ('assigned', 'review'));
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'emission_calculator_preferences'
  ) THEN
    ALTER TABLE public.emission_calculator_preferences
      ADD COLUMN IF NOT EXISTS organization_id uuid;
    CREATE UNIQUE INDEX IF NOT EXISTS emission_calculator_preferences_user_org
      ON public.emission_calculator_preferences (user_id, organization_id)
      WHERE organization_id IS NOT NULL;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.platform_admin_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  actor text NOT NULL,
  action text NOT NULL,
  review_note text NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT platform_admin_events_actor_check CHECK (char_length(actor) >= 3),
  CONSTRAINT platform_admin_events_note_check CHECK (char_length(review_note) >= 8)
);

CREATE INDEX IF NOT EXISTS platform_admin_events_organization_id_idx
  ON public.platform_admin_events (organization_id, created_at);

-- Tenant tables that carry organization_id. Membership, shared factors,
-- and the authentication tables are handled separately below.
-- Skip views (relkind <> 'r'): production exposes public.financed_emissions as a
-- VIEW over app.financed_emissions. ENABLE ROW LEVEL SECURITY is invalid on views.
-- If an older 0024 already failed mid-loop, apply 0024b_enterprise_rls_view_safe_resume.sql.
DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT c.table_schema, c.table_name
    FROM information_schema.columns c
    JOIN pg_namespace n ON n.nspname = c.table_schema
    JOIN pg_class cls ON cls.relnamespace = n.oid AND cls.relname = c.table_name
    WHERE c.column_name = 'organization_id'
      AND c.table_schema IN ('app', 'public', 'ref')
      AND c.udt_name = 'uuid'
      AND cls.relkind = 'r'
      AND NOT (
        c.table_schema = 'public' AND c.table_name IN (
          'user_organizations',
          'emission_activities',
          'emission_assessments'
        )
      )
      AND NOT (
        c.table_schema = 'ref' AND c.table_name IN (
          'factor_library_entries',
          'factor_library_audit'
        )
      )
  LOOP
    EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', rec.table_schema, rec.table_name);
    EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY', rec.table_schema, rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I.%I', rec.table_schema, rec.table_name);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I.%I FOR ALL TO rethink_app '
      'USING (organization_id = (SELECT app.current_organization_id())) '
      'WITH CHECK (organization_id = (SELECT app.current_organization_id()))',
      rec.table_schema, rec.table_name
    );
  END LOOP;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'user_organizations'
  ) THEN
    ALTER TABLE public.user_organizations ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.user_organizations FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS membership_isolation ON public.user_organizations;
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
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'organizations'
  ) THEN
    ALTER TABLE public.organizations ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.organizations FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS organizations_isolation ON public.organizations;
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
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'users'
  ) THEN
    -- Enabled, not forced. The login function owner must still be able to
    -- read one user by email. rethink_app is not the owner.
    ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS users_self ON public.users;
    CREATE POLICY users_self ON public.users
      FOR SELECT TO rethink_app
      USING (id = (SELECT app.current_user_id()));
    DROP POLICY IF EXISTS users_update_self ON public.users;
    CREATE POLICY users_update_self ON public.users
      FOR UPDATE TO rethink_app
      USING (id = (SELECT app.current_user_id()))
      WITH CHECK (id = (SELECT app.current_user_id()));
    DROP POLICY IF EXISTS users_register ON public.users;
    CREATE POLICY users_register ON public.users
      FOR INSERT TO rethink_app
      WITH CHECK (
        current_setting('app.auth_bootstrap', true) = 'on'
        AND id = (SELECT app.current_user_id())
      );
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'profiles'
  ) THEN
    ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.profiles FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS profiles_self ON public.profiles;
    CREATE POLICY profiles_self ON public.profiles
      FOR ALL TO rethink_app
      USING (user_id = (SELECT app.current_user_id()))
      WITH CHECK (user_id = (SELECT app.current_user_id()));
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_datasets'
  ) THEN
    ALTER TABLE ref.factor_datasets ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ref.factor_datasets FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS factor_datasets_read ON ref.factor_datasets;
    CREATE POLICY factor_datasets_read ON ref.factor_datasets
      FOR SELECT TO rethink_app
      USING (true);
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_rows'
  ) THEN
    ALTER TABLE ref.factor_rows ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ref.factor_rows FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS factor_rows_read ON ref.factor_rows;
    CREATE POLICY factor_rows_read ON ref.factor_rows
      FOR SELECT TO rethink_app
      USING (true);
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_library_entries'
  ) THEN
    ALTER TABLE ref.factor_library_entries ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ref.factor_library_entries FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS factor_library_read ON ref.factor_library_entries;
    CREATE POLICY factor_library_read ON ref.factor_library_entries
      FOR SELECT TO rethink_app
      USING (
        (organization_id IS NULL AND status = 'approved')
        OR organization_id = (SELECT app.current_organization_id())
      );
    DROP POLICY IF EXISTS factor_library_insert ON ref.factor_library_entries;
    CREATE POLICY factor_library_insert ON ref.factor_library_entries
      FOR INSERT TO rethink_app
      WITH CHECK (organization_id = (SELECT app.current_organization_id()));
    DROP POLICY IF EXISTS factor_library_update ON ref.factor_library_entries;
    CREATE POLICY factor_library_update ON ref.factor_library_entries
      FOR UPDATE TO rethink_app
      USING (organization_id = (SELECT app.current_organization_id()))
      WITH CHECK (organization_id = (SELECT app.current_organization_id()));
    DROP POLICY IF EXISTS factor_library_delete ON ref.factor_library_entries;
    CREATE POLICY factor_library_delete ON ref.factor_library_entries
      FOR DELETE TO rethink_app
      USING (organization_id = (SELECT app.current_organization_id()));
  END IF;
END $$;

GRANT USAGE ON SCHEMA app, public, ref TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO rethink_app;
GRANT SELECT ON ALL TABLES IN SCHEMA ref TO rethink_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app, public, ref TO rethink_app;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_library_entries'
  ) THEN
    GRANT INSERT, UPDATE, DELETE ON ref.factor_library_entries TO rethink_app;
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_rows'
  ) THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ref.factor_rows FROM rethink_app;
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_datasets'
  ) THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ref.factor_datasets FROM rethink_app;
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'emission_activities'
  ) THEN
    REVOKE ALL ON TABLE public.emission_activities FROM rethink_app;
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name = 'emission_assessments'
  ) THEN
    REVOKE ALL ON TABLE public.emission_assessments FROM rethink_app;
  END IF;
END $$;
