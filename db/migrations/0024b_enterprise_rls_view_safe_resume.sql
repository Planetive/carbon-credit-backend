-- PGT.10B / 0024b: resume enterprise RLS when canonical 0024 failed on a VIEW.
--
-- Required when public.financed_emissions (or any organization_id relation) is a
-- VIEW. Completes the tenant FORCE RLS loop for base tables only (relkind = 'r'),
-- then finishes the remainder of 0024 (membership/org/users/profiles/ref grants).
--
-- Prerequisites: 0024 must have created rethink_app and app.current_organization_id()
-- (partial apply is OK). Apply after 0021 + 0023; before 0025.
-- Does not alter GHG/PCAF row data. Does not create industrial/Noventra objects.
-- Idempotent: DROP POLICY IF EXISTS / CREATE POLICY; safe to re-run on pgt_local.
--
-- Prepared only. Do not apply to AWS production until authorized.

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

CREATE TABLE IF NOT EXISTS public.schema_migrations (
  version text PRIMARY KEY,
  description text,
  applied_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO public.schema_migrations (version, description)
VALUES (
  '0024b_enterprise_rls_view_safe_resume',
  'Resume 0024 RLS for base tables only; skip views such as public.financed_emissions'
)
ON CONFLICT (version) DO NOTHING;
