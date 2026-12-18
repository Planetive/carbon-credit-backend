-- Roll back PGT.4A.6 after removing application use of the binding columns.
-- Existing assessment revisions and audit records remain immutable and intact.
BEGIN;

DROP TRIGGER IF EXISTS pgt_assessment_financing_snapshot_binding ON public.pgt_assessment;
DROP FUNCTION IF EXISTS app.pgt_check_financing_snapshot_binding();
DROP INDEX IF EXISTS public.pgt_assessment_financing_snapshot_idx;

-- Restore allocation validation from 0034.
CREATE OR REPLACE FUNCTION app.pgt_reject_allocation_overlap()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  whole_count integer;
  component_count integer;
  share_sum numeric;
BEGIN
  PERFORM 1
  FROM public.pgt_assessment
  WHERE id = NEW.assessment_id
    AND organization_id = NEW.organization_id
  FOR UPDATE;

  SELECT count(*) FILTER (WHERE line_role = 'whole_facility'),
         count(*) FILTER (WHERE line_role = 'component'),
         COALESCE(sum(allocation_share) FILTER (WHERE allocation_share IS NOT NULL), 0)
    INTO whole_count, component_count, share_sum
  FROM public.pgt_assessment_activity
  WHERE assessment_id = NEW.assessment_id
    AND organization_id = NEW.organization_id;
  IF whole_count > 1 THEN
    RAISE EXCEPTION 'only one whole-facility allocation is allowed';
  END IF;
  IF whole_count > 0 AND component_count > 0 THEN
    RAISE EXCEPTION 'whole-facility and component allocations cannot be combined';
  END IF;
  IF share_sum > 1 THEN
    RAISE EXCEPTION 'allocation shares exceed one';
  END IF;
  RETURN NEW;
END;
$$;

ALTER TABLE public.pgt_assessment
  DROP CONSTRAINT IF EXISTS pgt_assessment_financing_snapshot_same_org_fkey,
  DROP CONSTRAINT IF EXISTS pgt_assessment_financing_binding_basis_check,
  DROP CONSTRAINT IF EXISTS pgt_assessment_financing_binding_pair_check,
  DROP COLUMN IF EXISTS financing_facility_id,
  DROP COLUMN IF EXISTS financing_snapshot_id;

COMMIT;
