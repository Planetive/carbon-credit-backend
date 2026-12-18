-- PGT.4A.6 explicit binding to an immutable financing register position.
-- Apply after 0036 on an isolated database. Existing assessments remain unbound.
-- This does not change the PGT workflow, classification, or economic allocations.

BEGIN;

ALTER TABLE public.pgt_assessment
  ADD COLUMN financing_snapshot_id uuid,
  ADD COLUMN financing_facility_id uuid,
  ADD CONSTRAINT pgt_assessment_financing_binding_pair_check
    CHECK ((financing_snapshot_id IS NULL) = (financing_facility_id IS NULL)),
  ADD CONSTRAINT pgt_assessment_financing_binding_basis_check
    CHECK (
      financing_snapshot_id IS NULL
      OR amount_basis IN ('outstanding_financing', 'committed_financing')
    ),
  ADD CONSTRAINT pgt_assessment_financing_snapshot_same_org_fkey
    FOREIGN KEY (financing_snapshot_id, organization_id)
    REFERENCES public.financing_position_snapshot (id, organization_id)
    ON DELETE RESTRICT;

CREATE INDEX pgt_assessment_financing_snapshot_idx
  ON public.pgt_assessment (financing_snapshot_id, organization_id)
  WHERE financing_snapshot_id IS NOT NULL;

COMMENT ON COLUMN public.pgt_assessment.financing_snapshot_id IS
  'Explicit position binding. Read the amount from this immutable row using amount_basis; supersession does not change the binding.';
COMMENT ON COLUMN public.pgt_assessment.financing_facility_id IS
  'The bound snapshot facility in the same organization, for this counterparty and financing instance.';

CREATE FUNCTION app.pgt_check_financing_snapshot_binding()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
  snap public.financing_position_snapshot%ROWTYPE;
  selecting_snapshot boolean := true;
  known_amount numeric;
  amount_sum numeric;
BEGIN
  IF NEW.financing_snapshot_id IS NULL OR NEW.financing_facility_id IS NULL THEN
    -- The pair constraint rejects a partial binding.
    RETURN NEW;
  END IF;

  IF TG_OP = 'UPDATE' THEN
    IF ROW(NEW.financing_snapshot_id, NEW.financing_facility_id, NEW.organization_id,
           NEW.counterparty_id, NEW.financing_instance_id, NEW.reporting_year,
           NEW.period_start, NEW.period_end, NEW.currency, NEW.amount_basis)
       IS NOT DISTINCT FROM
       ROW(OLD.financing_snapshot_id, OLD.financing_facility_id, OLD.organization_id,
           OLD.counterparty_id, OLD.financing_instance_id, OLD.reporting_year,
           OLD.period_start, OLD.period_end, OLD.currency, OLD.amount_basis) THEN
      RETURN NEW;
    END IF;
    selecting_snapshot := NEW.financing_snapshot_id IS DISTINCT FROM OLD.financing_snapshot_id;
  END IF;

  -- The snapshot already has a tenant-scoped FK to the facility. The immutable
  -- facility identity and snapshot terms make these equality checks durable.
  SELECT s.* INTO snap
  FROM public.financing_position_snapshot s
  JOIN public.financing_facility f
    ON f.id = s.facility_id AND f.organization_id = s.organization_id
  WHERE s.id = NEW.financing_snapshot_id
    AND s.organization_id = NEW.organization_id
    AND s.facility_id = NEW.financing_facility_id
    AND f.counterparty_id = NEW.counterparty_id
    AND f.instance_key = NEW.financing_instance_id
    AND s.reporting_year = NEW.reporting_year
    AND s.period_start = NEW.period_start
    AND s.period_end = NEW.period_end
    AND s.currency = NEW.currency;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'financing snapshot must match the assessment organization, facility, counterparty, instance, year, period and currency'
      USING ERRCODE = 'check_violation';
  END IF;

  IF selecting_snapshot THEN
    -- Serialize a new selection against correction. Lock only the snapshot:
    -- the register takes facility -> snapshot, so no inverse facility lock is
    -- taken here (or via a redundant FK). Retained bindings need no state lock.
    PERFORM 1
    FROM public.financing_position_snapshot
    WHERE id = snap.id
      AND organization_id = snap.organization_id
      AND is_effective
      AND superseded_by_id IS NULL
    FOR SHARE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'financing snapshot was superseded; choose an effective snapshot'
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;

  known_amount := CASE NEW.amount_basis
    WHEN 'outstanding_financing' THEN snap.outstanding_amount
    WHEN 'committed_financing' THEN snap.committed_amount
  END;

  -- Updates already hold the assessment row. The activity trigger writes that
  -- same row, so this sum cannot miss a concurrent committed allocation.
  IF known_amount IS NOT NULL THEN
    SELECT COALESCE(sum(GREATEST(allocation_amount, allocation_share * known_amount)), 0) INTO amount_sum
    FROM public.pgt_assessment_activity
    WHERE assessment_id = NEW.id AND organization_id = NEW.organization_id;
    IF amount_sum > known_amount THEN
      RAISE EXCEPTION 'PGT allocated amounts exceed the bound financing snapshot amount'
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;

  RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION app.pgt_check_financing_snapshot_binding() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.pgt_check_financing_snapshot_binding() TO rethink_app;

CREATE TRIGGER pgt_assessment_financing_snapshot_binding
  BEFORE INSERT OR UPDATE OF financing_snapshot_id, financing_facility_id,
    organization_id, counterparty_id, financing_instance_id, reporting_year,
    period_start, period_end, currency, amount_basis ON public.pgt_assessment
  FOR EACH ROW EXECUTE FUNCTION app.pgt_check_financing_snapshot_binding();

CREATE OR REPLACE FUNCTION app.pgt_reject_allocation_overlap()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
  snapshot_id uuid;
  basis text;
  whole_count integer;
  component_count integer;
  share_sum numeric;
  amount_sum numeric;
  known_amount numeric;
BEGIN
  -- Serialize with other activities and binding changes using a non-key
  -- write, compatible with child FK key-share locks. The new row version
  -- forces stale repeatable-read writers to retry. Do this for unbound
  -- parents too, to protect a concurrent first binding; no values change.
  UPDATE public.pgt_assessment
  SET lock_version = lock_version
  WHERE id = NEW.assessment_id
    AND organization_id = NEW.organization_id
  RETURNING financing_snapshot_id, amount_basis INTO snapshot_id, basis;

  IF snapshot_id IS NOT NULL THEN
    -- Amounts are immutable, so the read does not need to lock against a
    -- correction. Retained superseded bindings still use their original cap.
    SELECT CASE basis
      WHEN 'outstanding_financing' THEN outstanding_amount
      WHEN 'committed_financing' THEN committed_amount
    END INTO known_amount
    FROM public.financing_position_snapshot
    WHERE id = snapshot_id AND organization_id = NEW.organization_id;
  END IF;

  SELECT count(*) FILTER (WHERE line_role = 'whole_facility'),
         count(*) FILTER (WHERE line_role = 'component'),
         COALESCE(sum(allocation_share), 0),
         -- A declared share consumes that portion of a known balance, but
         -- do not double-count a line that also states an explicit amount.
         COALESCE(sum(GREATEST(allocation_amount, allocation_share * known_amount)), 0)
    INTO whole_count, component_count, share_sum, amount_sum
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

  IF known_amount IS NOT NULL AND amount_sum > known_amount THEN
    RAISE EXCEPTION 'PGT allocated amounts exceed the bound financing snapshot amount'
      USING ERRCODE = 'check_violation';
  END IF;

  RETURN NEW;
END;
$$;

COMMIT;
