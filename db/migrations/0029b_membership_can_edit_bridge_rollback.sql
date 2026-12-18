-- Rollback 0029b only. Refuses if industrial tables exist (use 0029 rollback path instead).
-- Does not drop user_organizations.permissions (may be used by other modules).

DO $$
BEGIN
  IF to_regclass('public.industrial_equipment') IS NOT NULL THEN
    RAISE EXCEPTION 'industrial_equipment exists — do not use 0029b rollback; use industrial stack rollback';
  END IF;
END $$;

DROP FUNCTION IF EXISTS app.membership_can_edit(uuid);

DELETE FROM public.schema_migrations
WHERE version = '0029b_membership_can_edit_bridge';
