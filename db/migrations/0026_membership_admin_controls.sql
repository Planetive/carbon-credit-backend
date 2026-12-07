-- Phase C.1 membership and platform-administrator controls. Prepared only.
-- Do not apply to production from this change set.
--
-- Does not grant modules. Does not change access_mode on existing
-- organizations. Does not insert platform administrators or the admin secret.
-- Apply after 0024. 0025 may be applied before or after this file.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_rls_definer') THEN
    CREATE ROLE rethink_rls_definer NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
  ELSE
    ALTER ROLE rethink_rls_definer NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS app.platform_administrators (
  user_id uuid PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.platform_admin_secrets (
  name text PRIMARY KEY,
  secret text NOT NULL,
  CONSTRAINT platform_admin_secrets_len CHECK (char_length(secret) >= 16)
);

REVOKE ALL ON TABLE app.platform_administrators FROM PUBLIC;
REVOKE ALL ON TABLE app.platform_admin_secrets FROM PUBLIC;
GRANT USAGE ON SCHEMA public, app, ref TO rethink_rls_definer;
GRANT SELECT ON ALL TABLES IN SCHEMA public, app, ref TO rethink_rls_definer;
GRANT SELECT ON TABLE app.platform_administrators, app.platform_admin_secrets TO rethink_rls_definer;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_app') THEN
    REVOKE ALL ON TABLE app.platform_administrators FROM rethink_app;
    REVOKE ALL ON TABLE app.platform_admin_secrets FROM rethink_app;
  END IF;
END $$;

ALTER TABLE public.user_organizations ADD COLUMN IF NOT EXISTS invited_by uuid;
ALTER TABLE public.user_organizations ADD COLUMN IF NOT EXISTS invited_at timestamptz;
ALTER TABLE public.user_organizations ADD COLUMN IF NOT EXISTS joined_at timestamptz;

CREATE TABLE IF NOT EXISTS public.organization_invitations (
  id uuid PRIMARY KEY,
  email text NOT NULL,
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  role text NOT NULL,
  permissions jsonb,
  token text NOT NULL,
  invited_by uuid,
  expires_at timestamptz,
  status text NOT NULL DEFAULT 'pending',
  created_at timestamptz NOT NULL DEFAULT now(),
  accepted_at timestamptz,
  accepted_by uuid
);

ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS permissions jsonb;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS token text;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS invited_by uuid;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS expires_at timestamptz;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS status text;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS created_at timestamptz;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS accepted_at timestamptz;
ALTER TABLE public.organization_invitations ADD COLUMN IF NOT EXISTS accepted_by uuid;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE indexname = 'user_organizations_user_org_uidx'
  ) AND NOT EXISTS (
    SELECT 1
    FROM public.user_organizations
    GROUP BY user_id, organization_id
    HAVING count(*) > 1
  ) THEN
    CREATE UNIQUE INDEX user_organizations_user_org_uidx
      ON public.user_organizations (user_id, organization_id);
  END IF;
END $$;

CREATE OR REPLACE FUNCTION app.active_membership_role(p_org uuid)
RETURNS text
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT uo.role
  FROM public.user_organizations uo
  WHERE uo.organization_id = p_org
    AND uo.user_id = app.current_user_id()
    AND (uo.status IS NULL OR btrim(uo.status) = '' OR lower(uo.status) = 'active')
  LIMIT 1
$$;

CREATE OR REPLACE FUNCTION app.is_active_member(p_org uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT app.active_membership_role(p_org) IS NOT NULL
$$;

CREATE OR REPLACE FUNCTION app.is_org_admin(p_org uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT app.active_membership_role(p_org) IN ('admin', 'owner')
$$;

CREATE OR REPLACE FUNCTION app.user_organization_ids()
RETURNS SETOF uuid
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT uo.organization_id
  FROM public.user_organizations uo
  WHERE uo.user_id = app.current_user_id()
$$;

CREATE OR REPLACE FUNCTION app.organization_has_any_membership(p_org uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.user_organizations uo
    WHERE uo.organization_id = p_org
  )
$$;

CREATE OR REPLACE FUNCTION app.platform_admin_session()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, app
AS $$
  SELECT
    app.current_user_id() IS NOT NULL
    AND EXISTS (
      SELECT 1 FROM app.platform_administrators a
      WHERE a.user_id = app.current_user_id()
    )
    AND COALESCE(current_setting('app.admin_proof', true), '') <> ''
    AND EXISTS (
      SELECT 1 FROM app.platform_admin_secrets s
      WHERE s.name = 'admin_api_key'
        AND s.secret = current_setting('app.admin_proof', true)
    )
$$;

CREATE OR REPLACE FUNCTION app.current_user_is_platform_admin()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, app
AS $$
  SELECT EXISTS (
    SELECT 1 FROM app.platform_administrators a
    WHERE a.user_id = app.current_user_id()
  )
$$;

CREATE OR REPLACE FUNCTION app.pending_invitation(p_org uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM public.organization_invitations i
    JOIN public.users u ON lower(u.email::text) = lower(i.email)
    WHERE i.organization_id = p_org
      AND u.id = app.current_user_id()
      AND i.status = 'pending'
      AND (i.expires_at IS NULL OR i.expires_at > now())
  )
$$;

CREATE OR REPLACE FUNCTION app.invitation_grants_role(p_org uuid, p_role text)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM public.organization_invitations i
    JOIN public.users u ON lower(u.email::text) = lower(i.email)
    WHERE i.organization_id = p_org
      AND u.id = app.current_user_id()
      AND i.status = 'pending'
      AND i.role = p_role
      AND (i.expires_at IS NULL OR i.expires_at > now())
  )
$$;

CREATE OR REPLACE FUNCTION app.invitation_by_token(p_token text)
RETURNS TABLE (
  id uuid,
  email text,
  organization_id uuid,
  organization_name text,
  role text,
  permissions jsonb,
  token text,
  invited_by uuid,
  expires_at timestamptz,
  status text,
  created_at timestamptz,
  inviter_name text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT
    i.id,
    i.email,
    i.organization_id,
    o.name,
    i.role,
    i.permissions,
    i.token,
    i.invited_by,
    i.expires_at,
    i.status,
    i.created_at,
    p.display_name
  FROM public.organization_invitations i
  LEFT JOIN public.organizations o ON o.id = i.organization_id
  LEFT JOIN public.profiles p ON p.user_id = i.invited_by
  WHERE i.token = p_token
  LIMIT 1
$$;

DO $$
DECLARE
  fn regprocedure;
BEGIN
  FOREACH fn IN ARRAY ARRAY[
    'app.active_membership_role(uuid)'::regprocedure,
    'app.is_active_member(uuid)'::regprocedure,
    'app.is_org_admin(uuid)'::regprocedure,
    'app.user_organization_ids()'::regprocedure,
    'app.organization_has_any_membership(uuid)'::regprocedure,
    'app.platform_admin_session()'::regprocedure,
    'app.current_user_is_platform_admin()'::regprocedure,
    'app.pending_invitation(uuid)'::regprocedure,
    'app.invitation_grants_role(uuid, text)'::regprocedure,
    'app.invitation_by_token(text)'::regprocedure
  ]
  LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO rethink_rls_definer', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO rethink_app', fn);
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION app.membership_identity_guard()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.organization_id IS DISTINCT FROM OLD.organization_id THEN
    RAISE EXCEPTION 'membership identity is immutable';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS user_organizations_identity_guard ON public.user_organizations;
CREATE TRIGGER user_organizations_identity_guard
  BEFORE UPDATE ON public.user_organizations
  FOR EACH ROW
  EXECUTE FUNCTION app.membership_identity_guard();

CREATE OR REPLACE FUNCTION app.protect_organization_access_mode()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.access_mode IS DISTINCT FROM 'enforced' AND NOT app.platform_admin_session() THEN
      RAISE EXCEPTION 'new organization access starts enforced';
    END IF;
  ELSIF NEW.access_mode IS DISTINCT FROM OLD.access_mode AND NOT app.platform_admin_session() THEN
    RAISE EXCEPTION 'access mode changes require a platform administrator';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS organization_profiles_protect_access_mode ON public.organization_profiles;
CREATE TRIGGER organization_profiles_protect_access_mode
  BEFORE INSERT OR UPDATE ON public.organization_profiles
  FOR EACH ROW
  EXECUTE FUNCTION app.protect_organization_access_mode();

CREATE OR REPLACE FUNCTION app.invitation_field_guard()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NOT app.is_org_admin(OLD.organization_id) THEN
    IF NEW.role IS DISTINCT FROM OLD.role
       OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
       OR NEW.email IS DISTINCT FROM OLD.email
       OR NEW.permissions IS DISTINCT FROM OLD.permissions
       OR NEW.token IS DISTINCT FROM OLD.token
       OR NEW.invited_by IS DISTINCT FROM OLD.invited_by THEN
      RAISE EXCEPTION 'invitation fields are immutable for the invitee';
    END IF;
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS organization_invitations_field_guard ON public.organization_invitations;
CREATE TRIGGER organization_invitations_field_guard
  BEFORE UPDATE ON public.organization_invitations
  FOR EACH ROW
  EXECUTE FUNCTION app.invitation_field_guard();

ALTER TABLE public.platform_admin_events
  ALTER COLUMN id SET DEFAULT gen_random_uuid();

-- The new-organization trigger inserts the enforced profile in the same
-- statement that creates the organization. A stable policy function would
-- still see the previous organization setting, so the trigger runs as the
-- definer and does not depend on that setting.
ALTER FUNCTION app.protect_new_organization() SECURITY DEFINER;
ALTER FUNCTION app.protect_new_organization() SET search_path = pg_catalog, public;
ALTER FUNCTION app.protect_new_organization() OWNER TO rethink_rls_definer;
GRANT INSERT, SELECT ON public.organization_profiles TO rethink_rls_definer;

-- Tables created above are included. The definer role cannot log in and is
-- not granted to rethink_app.
GRANT USAGE ON SCHEMA public, app, ref TO rethink_rls_definer;
GRANT SELECT ON ALL TABLES IN SCHEMA public, app, ref TO rethink_rls_definer;

-- Tenant rows require an active membership. Forging the organization setting
-- is not enough.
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
      AND NOT (
        n.nspname = 'public' AND c.relname IN (
          'organization_profiles',
          'organization_modules',
          'platform_admin_events',
          'organization_invitations'
        )
      )
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I.%I', rec.schema_name, rec.table_name);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I.%I FOR ALL TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.is_active_member((SELECT app.current_organization_id())))'
      ') WITH CHECK ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.is_active_member((SELECT app.current_organization_id())))'
      ')',
      rec.schema_name, rec.table_name
    );
  END LOOP;
END $$;

DROP POLICY IF EXISTS tenant_isolation ON public.organization_profiles;
DROP POLICY IF EXISTS organization_profiles_select ON public.organization_profiles;
DROP POLICY IF EXISTS organization_profiles_insert ON public.organization_profiles;
DROP POLICY IF EXISTS organization_profiles_update ON public.organization_profiles;
CREATE POLICY organization_profiles_select ON public.organization_profiles
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.is_active_member(organization_id))
      OR (SELECT app.platform_admin_session())
    )
  );
CREATE POLICY organization_profiles_insert ON public.organization_profiles
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.platform_admin_session())
      OR (
        access_mode = 'enforced'
        AND EXISTS (
          SELECT 1 FROM public.organizations o
          WHERE o.id = organization_id
            AND o.created_by = (SELECT app.current_user_id())
        )
      )
    )
  );
CREATE POLICY organization_profiles_update ON public.organization_profiles
  FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.is_active_member(organization_id))
      OR (SELECT app.platform_admin_session())
    )
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.is_active_member(organization_id))
      OR (SELECT app.platform_admin_session())
    )
  );

DROP POLICY IF EXISTS tenant_isolation ON public.organization_modules;
DROP POLICY IF EXISTS organization_modules_select ON public.organization_modules;
DROP POLICY IF EXISTS organization_modules_write ON public.organization_modules;
CREATE POLICY organization_modules_select ON public.organization_modules
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.is_active_member(organization_id))
      OR (SELECT app.platform_admin_session())
    )
  );
CREATE POLICY organization_modules_write ON public.organization_modules
  FOR ALL TO rethink_app
  USING ((SELECT app.platform_admin_session()) AND organization_id = (SELECT app.current_organization_id()))
  WITH CHECK ((SELECT app.platform_admin_session()) AND organization_id = (SELECT app.current_organization_id()));

DROP POLICY IF EXISTS tenant_isolation ON public.platform_admin_events;
DROP POLICY IF EXISTS platform_admin_events_select ON public.platform_admin_events;
DROP POLICY IF EXISTS platform_admin_events_insert ON public.platform_admin_events;
CREATE POLICY platform_admin_events_select ON public.platform_admin_events
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.is_active_member(organization_id))
      OR (SELECT app.platform_admin_session())
    )
  );
CREATE POLICY platform_admin_events_insert ON public.platform_admin_events
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.platform_admin_session())
    AND actor = (SELECT app.current_user_id())::text
  );

DROP POLICY IF EXISTS membership_isolation ON public.user_organizations;
DROP POLICY IF EXISTS membership_select ON public.user_organizations;
DROP POLICY IF EXISTS membership_insert ON public.user_organizations;
DROP POLICY IF EXISTS membership_update ON public.user_organizations;
DROP POLICY IF EXISTS membership_delete ON public.user_organizations;
CREATE POLICY membership_select ON public.user_organizations
  FOR SELECT TO rethink_app
  USING (
    user_id = (SELECT app.current_user_id())
    OR (
      organization_id = (SELECT app.current_organization_id())
      AND (SELECT app.is_active_member(organization_id))
    )
  );
CREATE POLICY membership_insert ON public.user_organizations
  FOR INSERT TO rethink_app
  WITH CHECK (
    (
      user_id = (SELECT app.current_user_id())
      AND role IN ('admin', 'owner')
      AND EXISTS (
        SELECT 1 FROM public.organizations o
        WHERE o.id = organization_id
          AND o.created_by = (SELECT app.current_user_id())
      )
      AND NOT (SELECT app.organization_has_any_membership(organization_id))
    )
    OR (
      user_id IS DISTINCT FROM (SELECT app.current_user_id())
      AND (SELECT app.is_org_admin(organization_id))
      AND role IN ('admin', 'owner', 'user', 'editor', 'viewer')
    )
    OR (
      user_id = (SELECT app.current_user_id())
      AND (SELECT app.invitation_grants_role(organization_id, role))
    )
  );
CREATE POLICY membership_update ON public.user_organizations
  FOR UPDATE TO rethink_app
  USING (
    (
      (SELECT app.is_org_admin(organization_id))
      AND user_id IS DISTINCT FROM (SELECT app.current_user_id())
    )
    OR (
      user_id = (SELECT app.current_user_id())
      AND (SELECT app.pending_invitation(organization_id))
    )
  )
  WITH CHECK (
    (
      (SELECT app.is_org_admin(organization_id))
      AND user_id IS DISTINCT FROM (SELECT app.current_user_id())
      AND role IN ('admin', 'owner', 'user', 'editor', 'viewer')
    )
    OR (
      user_id = (SELECT app.current_user_id())
      AND (SELECT app.invitation_grants_role(organization_id, role))
    )
  );
CREATE POLICY membership_delete ON public.user_organizations
  FOR DELETE TO rethink_app
  USING (
    (SELECT app.is_org_admin(organization_id))
    AND user_id IS DISTINCT FROM (SELECT app.current_user_id())
  );

DROP POLICY IF EXISTS organizations_isolation ON public.organizations;
DROP POLICY IF EXISTS organizations_select ON public.organizations;
DROP POLICY IF EXISTS organizations_insert ON public.organizations;
DROP POLICY IF EXISTS organizations_update ON public.organizations;
DROP POLICY IF EXISTS organizations_delete ON public.organizations;
CREATE POLICY organizations_select ON public.organizations
  FOR SELECT TO rethink_app
  USING (
    created_by = (SELECT app.current_user_id())
    OR id IN (SELECT app.user_organization_ids())
  );
CREATE POLICY organizations_insert ON public.organizations
  FOR INSERT TO rethink_app
  WITH CHECK (created_by = (SELECT app.current_user_id()));
CREATE POLICY organizations_update ON public.organizations
  FOR UPDATE TO rethink_app
  USING ((SELECT app.is_org_admin(id)))
  WITH CHECK ((SELECT app.is_org_admin(id)));
CREATE POLICY organizations_delete ON public.organizations
  FOR DELETE TO rethink_app
  USING ((SELECT app.is_org_admin(id)));

DROP POLICY IF EXISTS tenant_isolation ON public.organization_invitations;
DROP POLICY IF EXISTS invitations_select ON public.organization_invitations;
DROP POLICY IF EXISTS invitations_insert ON public.organization_invitations;
DROP POLICY IF EXISTS invitations_update ON public.organization_invitations;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.organization_invitations TO rethink_app;
ALTER TABLE public.organization_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.organization_invitations FORCE ROW LEVEL SECURITY;
CREATE POLICY invitations_select ON public.organization_invitations
  FOR SELECT TO rethink_app
  USING (
    (SELECT app.is_org_admin(organization_id))
    OR lower(email) = (
      SELECT lower(u.email::text)
      FROM public.users u
      WHERE u.id = (SELECT app.current_user_id())
    )
  );
CREATE POLICY invitations_insert ON public.organization_invitations
  FOR INSERT TO rethink_app
  WITH CHECK (
    (SELECT app.is_org_admin(organization_id))
    AND status = 'pending'
  );
CREATE POLICY invitations_update ON public.organization_invitations
  FOR UPDATE TO rethink_app
  USING (
    (SELECT app.is_org_admin(organization_id))
    OR lower(email) = (
      SELECT lower(u.email::text)
      FROM public.users u
      WHERE u.id = (SELECT app.current_user_id())
    )
  )
  WITH CHECK (
    (SELECT app.is_org_admin(organization_id))
    OR (
      lower(email) = (
        SELECT lower(u.email::text)
        FROM public.users u
        WHERE u.id = (SELECT app.current_user_id())
      )
      AND status = 'accepted'
    )
  );

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ref' AND table_name = 'factor_library_audit'
  ) THEN
    ALTER TABLE ref.factor_library_audit ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ref.factor_library_audit FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS factor_library_audit_tenant ON ref.factor_library_audit;
    CREATE POLICY factor_library_audit_tenant ON ref.factor_library_audit
      FOR ALL TO rethink_app
      USING (
        organization_id = (SELECT app.current_organization_id())
        AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
      )
      WITH CHECK (
        organization_id = (SELECT app.current_organization_id())
        AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
      );
  END IF;
END $$;
