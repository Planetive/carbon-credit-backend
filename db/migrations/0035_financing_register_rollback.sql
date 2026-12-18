-- Drops an empty financing register schema. Refuses when any row exists.
-- Does not drop counterparties, financed emissions, exposures, or PGT tables.
-- Does not drop pgt_counterparties_id_org_key (owned by 0034 / shared composite key).

DO $$
DECLARE
  occupied boolean;
BEGIN
  IF to_regclass('public.financing_facility') IS NULL THEN
    RETURN;
  END IF;
  SELECT EXISTS (SELECT 1 FROM public.financing_facility)
      OR EXISTS (SELECT 1 FROM public.financing_position_snapshot)
      OR EXISTS (SELECT 1 FROM public.financing_activity_allocation)
      OR EXISTS (SELECT 1 FROM public.financing_audit_event)
    INTO occupied;
  IF occupied THEN
    RAISE EXCEPTION 'financing register tables have rows; refusing to drop them';
  END IF;
END $$;

DROP TABLE IF EXISTS public.financing_activity_allocation;
DROP TABLE IF EXISTS public.financing_position_snapshot;
DROP TABLE IF EXISTS public.financing_audit_event;
DROP TABLE IF EXISTS public.financing_facility;

DROP FUNCTION IF EXISTS app.financing_reject_allocation_limits();
DROP FUNCTION IF EXISTS app.financing_snapshot_after_insert();
DROP FUNCTION IF EXISTS app.financing_snapshot_before_insert();
DROP FUNCTION IF EXISTS app.financing_reject_identity_reassignment();
DROP FUNCTION IF EXISTS app.financing_reject_snapshot_mutation();
DROP FUNCTION IF EXISTS app.financing_reject_history_change();
