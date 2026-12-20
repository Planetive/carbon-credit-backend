-- Prepared for review. Do not apply to production from this change set.
--
-- 0028 made calculator preferences organization-scoped and added partial unique
-- indexes. Production still has UNIQUE (user_id), named
-- emission_calculator_preferences_user_id_key, because the table primary key is
-- id rather than user_id. The 0028 primary-key drop therefore did not run.
--
-- PUT /api/v1/me/calculator-preferences inserts an organization-scoped row.
-- Existing rows have organization_id NULL, so tenant RLS hides them. The insert
-- then fails with unique_violation 23505 on emission_calculator_preferences_user_id_key.
--
-- This migration drops that leftover unique constraint. It does not assign
-- organization_id, does not change RLS, and does not grant extra privileges.
-- Unassigned rows stay hidden from rethink_app until a reviewed backfill.

BEGIN;

ALTER TABLE public.emission_calculator_preferences
  DROP CONSTRAINT IF EXISTS emission_calculator_preferences_user_id_key;

COMMIT;
