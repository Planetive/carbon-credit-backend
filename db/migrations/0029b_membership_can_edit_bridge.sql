-- PGT.10B / 0029b: shared membership_can_edit without industrial / Noventra.
--
-- Extracted from 0029_industrial_register.sql (permissions column + function only).
-- Required by 0034 PGT and 0035 Financing Register RLS policies.
-- Does NOT create industrial_* tables and does NOT grant Noventra modules.
--
-- Prerequisites: 0024 (or 0024b) and 0026 so app.current_user_id() and
-- user_organizations exist. Apply before 0034.
-- Idempotent. Prepared only. Do not apply to AWS production until authorized.

ALTER TABLE public.user_organizations ADD COLUMN IF NOT EXISTS permissions jsonb;

CREATE OR REPLACE FUNCTION app.membership_can_edit(p_org uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM public.user_organizations uo
    WHERE uo.organization_id = p_org
      AND uo.user_id = app.current_user_id()
      AND (uo.status IS NULL OR btrim(uo.status) = '' OR lower(uo.status) = 'active')
      AND CASE
        WHEN lower(uo.role) IN ('admin', 'owner') THEN true
        WHEN uo.permissions ? 'can_edit_activities'
          THEN COALESCE((uo.permissions ->> 'can_edit_activities')::boolean, false)
        ELSE lower(uo.role) IN ('editor', 'user')
      END
  )
$$;

REVOKE ALL ON FUNCTION app.membership_can_edit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.membership_can_edit(uuid) TO rethink_app;

CREATE TABLE IF NOT EXISTS public.schema_migrations (
  version text PRIMARY KEY,
  description text,
  applied_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO public.schema_migrations (version, description)
VALUES (
  '0029b_membership_can_edit_bridge',
  'membership_can_edit + user_organizations.permissions without industrial/Noventra'
)
ON CONFLICT (version) DO NOTHING;
