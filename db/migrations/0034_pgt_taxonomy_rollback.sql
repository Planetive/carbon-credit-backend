-- Drops an empty PGT evidence schema. Refuses when any row exists.
-- Does not drop counterparties or financed-emission data.

DO $$
DECLARE
  occupied boolean;
BEGIN
  IF to_regclass('public.pgt_assessment') IS NULL THEN
    RETURN;
  END IF;
  SELECT EXISTS (SELECT 1 FROM public.pgt_assessment)
      OR EXISTS (SELECT 1 FROM public.pgt_assessment_activity)
      OR EXISTS (SELECT 1 FROM public.pgt_activity_objective)
      OR EXISTS (SELECT 1 FROM public.pgt_response)
      OR EXISTS (SELECT 1 FROM public.pgt_mss_file)
      OR EXISTS (SELECT 1 FROM public.pgt_mss_response)
      OR EXISTS (SELECT 1 FROM public.pgt_evidence)
      OR EXISTS (SELECT 1 FROM public.pgt_revision)
      OR EXISTS (SELECT 1 FROM public.pgt_approval)
      OR EXISTS (SELECT 1 FROM public.pgt_audit_event)
    INTO occupied;
  IF occupied THEN
    RAISE EXCEPTION 'pgt taxonomy tables have rows; refusing to drop them';
  END IF;
END $$;

DROP TABLE IF EXISTS public.pgt_evidence;
DROP TABLE IF EXISTS public.pgt_approval;
DROP TABLE IF EXISTS public.pgt_audit_event;
DROP TABLE IF EXISTS public.pgt_mss_response;
DROP TABLE IF EXISTS public.pgt_response;
DROP TABLE IF EXISTS public.pgt_activity_objective;
DROP TABLE IF EXISTS public.pgt_revision;
DROP TABLE IF EXISTS public.pgt_mss_file;
DROP TABLE IF EXISTS public.pgt_assessment_activity;
DROP TABLE IF EXISTS public.pgt_assessment;
DROP FUNCTION IF EXISTS app.pgt_reject_unauthorised_approval();
DROP FUNCTION IF EXISTS app.pgt_reject_allocation_overlap();
DROP FUNCTION IF EXISTS app.pgt_reject_history_change();
DROP FUNCTION IF EXISTS app.membership_can_approve(uuid);
DROP INDEX IF EXISTS public.pgt_counterparties_id_org_key;
