-- PGT.4A.2 independent financing register.
-- Prepared only. Do not apply to production or the shared development database.
-- Does not alter PCAF calculations, UoP, SSP, PGT methodology tables, GHG, or Noventra.
-- Apply after 0034_pgt_taxonomy.sql on an isolated database.
-- Depends on public.organizations, public.counterparties, app.current_organization_id(),
-- app.current_user_id(), app.is_active_member(), and app.membership_can_edit().
-- Migration 0017 (year-aware financed_emissions) is not required for these tables.
-- Migration 0034 is preferred for the counterparties (id, organization_id) unique index;
-- this file creates that index if it is still missing.

-- Shared composite key for tenant foreign keys (safe if 0034 already created it).
CREATE UNIQUE INDEX IF NOT EXISTS pgt_counterparties_id_org_key
  ON public.counterparties (id, organization_id);

CREATE TABLE IF NOT EXISTS public.financing_facility (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  counterparty_id uuid NOT NULL,
  instance_key text NOT NULL,
  facility_reference text NOT NULL,
  instrument_type text NOT NULL,
  instrument_other_description text,
  purpose text,
  currency text NOT NULL,
  origination_date date,
  maturity_date date,
  status text NOT NULL DEFAULT 'active',
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT financing_facility_instance_key_check CHECK (
    char_length(btrim(instance_key)) BETWEEN 1 AND 128
    AND instance_key = btrim(instance_key)
  ),
  CONSTRAINT financing_facility_reference_check CHECK (
    char_length(btrim(facility_reference)) BETWEEN 1 AND 128
    AND facility_reference = btrim(facility_reference)
  ),
  CONSTRAINT financing_facility_instrument_check CHECK (
    instrument_type IN (
      'term_loan',
      'revolving_credit',
      'working_capital',
      'project_finance',
      'mortgage',
      'vehicle_finance',
      'bond',
      'equity_investment',
      'other_debt',
      'other'
    )
  ),
  CONSTRAINT financing_facility_other_description_check CHECK (
    (instrument_type = 'other' AND char_length(btrim(coalesce(instrument_other_description, ''))) BETWEEN 1 AND 500)
    OR (instrument_type <> 'other' AND instrument_other_description IS NULL)
  ),
  CONSTRAINT financing_facility_currency_check CHECK (currency ~ '^[A-Z]{3}$'),
  CONSTRAINT financing_facility_dates_check CHECK (
    maturity_date IS NULL
    OR origination_date IS NULL
    OR maturity_date >= origination_date
  ),
  CONSTRAINT financing_facility_status_check CHECK (
    status IN ('pipeline', 'committed', 'active', 'closed', 'cancelled')
  ),
  CONSTRAINT financing_facility_counterparty_same_org_fkey
    FOREIGN KEY (counterparty_id, organization_id)
    REFERENCES public.counterparties (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS financing_facility_id_organization_key
  ON public.financing_facility (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS financing_facility_org_instance_key
  ON public.financing_facility (organization_id, instance_key);

CREATE UNIQUE INDEX IF NOT EXISTS financing_facility_org_reference_key
  ON public.financing_facility (organization_id, facility_reference);

CREATE INDEX IF NOT EXISTS financing_facility_counterparty_idx
  ON public.financing_facility (counterparty_id, organization_id);

CREATE INDEX IF NOT EXISTS financing_facility_org_idx
  ON public.financing_facility (organization_id);

CREATE TABLE IF NOT EXISTS public.financing_position_snapshot (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  reporting_year integer NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  as_of_date date NOT NULL,
  committed_amount numeric(20, 2),
  disbursed_amount numeric(20, 2),
  outstanding_amount numeric(20, 2),
  taxonomy_assessment_amount numeric(20, 2),
  currency text NOT NULL,
  source text NOT NULL DEFAULT 'register_entry',
  supersedes_snapshot_id uuid,
  correction_reason text,
  corrected_by uuid,
  superseded_by_id uuid,
  is_effective boolean NOT NULL DEFAULT true,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT financing_snapshot_year_check CHECK (reporting_year BETWEEN 1990 AND 2200),
  CONSTRAINT financing_snapshot_period_check CHECK (period_end >= period_start),
  CONSTRAINT financing_snapshot_currency_check CHECK (currency ~ '^[A-Z]{3}$'),
  CONSTRAINT financing_snapshot_source_check CHECK (source = 'register_entry'),
  CONSTRAINT financing_snapshot_committed_check CHECK (
    committed_amount IS NULL OR committed_amount >= 0
  ),
  CONSTRAINT financing_snapshot_disbursed_check CHECK (
    disbursed_amount IS NULL OR disbursed_amount >= 0
  ),
  CONSTRAINT financing_snapshot_outstanding_check CHECK (
    outstanding_amount IS NULL OR outstanding_amount >= 0
  ),
  CONSTRAINT financing_snapshot_taxonomy_check CHECK (
    taxonomy_assessment_amount IS NULL OR taxonomy_assessment_amount >= 0
  ),
  CONSTRAINT financing_snapshot_correction_check CHECK (
    (
      supersedes_snapshot_id IS NULL
      AND correction_reason IS NULL
      AND corrected_by IS NULL
    )
    OR (
      supersedes_snapshot_id IS NOT NULL
      AND char_length(btrim(correction_reason)) BETWEEN 1 AND 1000
      AND corrected_by IS NOT NULL
    )
  ),
  CONSTRAINT financing_snapshot_effective_state_check CHECK (
    (is_effective = true AND superseded_by_id IS NULL)
    OR (is_effective = false)
  ),
  CONSTRAINT financing_snapshot_not_self_supersede CHECK (
    supersedes_snapshot_id IS NULL OR supersedes_snapshot_id <> id
  ),
  CONSTRAINT financing_snapshot_not_self_superseded CHECK (
    superseded_by_id IS NULL OR superseded_by_id <> id
  ),
  CONSTRAINT financing_snapshot_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.financing_facility (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS financing_snapshot_id_organization_key
  ON public.financing_position_snapshot (id, organization_id);

-- One effective position per facility, reporting year, and as-of date.
CREATE UNIQUE INDEX IF NOT EXISTS financing_snapshot_effective_position_key
  ON public.financing_position_snapshot (facility_id, reporting_year, as_of_date)
  WHERE is_effective;

CREATE INDEX IF NOT EXISTS financing_snapshot_facility_idx
  ON public.financing_position_snapshot (facility_id, organization_id);

CREATE INDEX IF NOT EXISTS financing_snapshot_org_idx
  ON public.financing_position_snapshot (organization_id);

CREATE INDEX IF NOT EXISTS financing_snapshot_supersedes_idx
  ON public.financing_position_snapshot (supersedes_snapshot_id)
  WHERE supersedes_snapshot_id IS NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'financing_snapshot_supersedes_same_org_fkey'
  ) THEN
    ALTER TABLE public.financing_position_snapshot
      ADD CONSTRAINT financing_snapshot_supersedes_same_org_fkey
      FOREIGN KEY (supersedes_snapshot_id, organization_id)
      REFERENCES public.financing_position_snapshot (id, organization_id)
      ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'financing_snapshot_superseded_by_same_org_fkey'
  ) THEN
    ALTER TABLE public.financing_position_snapshot
      ADD CONSTRAINT financing_snapshot_superseded_by_same_org_fkey
      FOREIGN KEY (superseded_by_id, organization_id)
      REFERENCES public.financing_position_snapshot (id, organization_id)
      ON DELETE RESTRICT;
  END IF;
END $$;

-- superseded_by_id is filled in AFTER INSERT once the correcting row exists.

CREATE TABLE IF NOT EXISTS public.financing_activity_allocation (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  snapshot_id uuid NOT NULL,
  label text NOT NULL,
  share numeric(12, 8),
  amount numeric(20, 2),
  amount_kind text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT financing_allocation_label_check CHECK (char_length(btrim(label)) BETWEEN 1 AND 500),
  CONSTRAINT financing_allocation_share_check CHECK (
    share IS NULL OR (share >= 0 AND share <= 1)
  ),
  CONSTRAINT financing_allocation_amount_check CHECK (
    amount IS NULL OR amount >= 0
  ),
  CONSTRAINT financing_allocation_kind_check CHECK (
    amount_kind IN ('committed', 'disbursed', 'outstanding', 'taxonomy_assessment')
  ),
  CONSTRAINT financing_allocation_has_value_check CHECK (
    share IS NOT NULL OR amount IS NOT NULL
  ),
  CONSTRAINT financing_allocation_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.financing_facility (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT financing_allocation_snapshot_same_org_fkey
    FOREIGN KEY (snapshot_id, organization_id)
    REFERENCES public.financing_position_snapshot (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS financing_allocation_id_organization_key
  ON public.financing_activity_allocation (id, organization_id);

CREATE INDEX IF NOT EXISTS financing_allocation_snapshot_idx
  ON public.financing_activity_allocation (snapshot_id, amount_kind, organization_id);

CREATE INDEX IF NOT EXISTS financing_allocation_facility_idx
  ON public.financing_activity_allocation (facility_id, organization_id);

CREATE INDEX IF NOT EXISTS financing_allocation_org_idx
  ON public.financing_activity_allocation (organization_id);

CREATE TABLE IF NOT EXISTS public.financing_audit_event (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid,
  snapshot_id uuid,
  allocation_id uuid,
  actor_id uuid,
  action text NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT financing_audit_action_check CHECK (char_length(btrim(action)) BETWEEN 1 AND 80)
);

CREATE INDEX IF NOT EXISTS financing_audit_org_idx
  ON public.financing_audit_event (organization_id);

CREATE INDEX IF NOT EXISTS financing_audit_facility_idx
  ON public.financing_audit_event (facility_id, organization_id)
  WHERE facility_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS financing_audit_created_idx
  ON public.financing_audit_event (organization_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- Triggers
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION app.financing_reject_history_change()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'financing audit records cannot be updated or deleted';
END;
$$;

CREATE OR REPLACE FUNCTION app.financing_reject_snapshot_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'financing position snapshots cannot be deleted; insert a correction instead';
  END IF;
  IF TG_OP = 'UPDATE' THEN
    -- Allowed only for the correction path: clear effectiveness, then attach superseded_by_id.
    IF NEW.organization_id IS NOT DISTINCT FROM OLD.organization_id
       AND NEW.facility_id IS NOT DISTINCT FROM OLD.facility_id
       AND NEW.reporting_year IS NOT DISTINCT FROM OLD.reporting_year
       AND NEW.period_start IS NOT DISTINCT FROM OLD.period_start
       AND NEW.period_end IS NOT DISTINCT FROM OLD.period_end
       AND NEW.as_of_date IS NOT DISTINCT FROM OLD.as_of_date
       AND NEW.committed_amount IS NOT DISTINCT FROM OLD.committed_amount
       AND NEW.disbursed_amount IS NOT DISTINCT FROM OLD.disbursed_amount
       AND NEW.outstanding_amount IS NOT DISTINCT FROM OLD.outstanding_amount
       AND NEW.taxonomy_assessment_amount IS NOT DISTINCT FROM OLD.taxonomy_assessment_amount
       AND NEW.currency IS NOT DISTINCT FROM OLD.currency
       AND NEW.source IS NOT DISTINCT FROM OLD.source
       AND NEW.supersedes_snapshot_id IS NOT DISTINCT FROM OLD.supersedes_snapshot_id
       AND NEW.correction_reason IS NOT DISTINCT FROM OLD.correction_reason
       AND NEW.corrected_by IS NOT DISTINCT FROM OLD.corrected_by
       AND NEW.recorded_at IS NOT DISTINCT FROM OLD.recorded_at
       AND (
         (OLD.is_effective = true AND NEW.is_effective = false AND NEW.superseded_by_id IS NULL AND OLD.superseded_by_id IS NULL)
         OR (
           OLD.is_effective = false
           AND NEW.is_effective = false
           AND OLD.superseded_by_id IS NULL
           AND NEW.superseded_by_id IS NOT NULL
         )
       )
    THEN
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'financing position snapshots are append-only; insert a correction instead';
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION app.financing_reject_identity_reassignment()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
     OR NEW.counterparty_id IS DISTINCT FROM OLD.counterparty_id
     OR NEW.instance_key IS DISTINCT FROM OLD.instance_key
  THEN
    RAISE EXCEPTION 'facility identity and counterparty ownership cannot be reassigned';
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION app.financing_snapshot_before_insert()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  facility_currency text;
  prior public.financing_position_snapshot%ROWTYPE;
BEGIN
  IF NEW.id IS NULL THEN
    NEW.id := gen_random_uuid();
  END IF;
  NEW.is_effective := true;
  NEW.superseded_by_id := NULL;

  SELECT currency INTO facility_currency
  FROM public.financing_facility
  WHERE id = NEW.facility_id
    AND organization_id = NEW.organization_id
  FOR UPDATE;
  IF facility_currency IS NULL THEN
    RAISE EXCEPTION 'facility was not found for this organization';
  END IF;
  IF NEW.currency IS DISTINCT FROM facility_currency THEN
    RAISE EXCEPTION 'snapshot currency must match the facility currency';
  END IF;

  -- numeric accepts NaN but not IEEE infinities; reject NaN explicitly.
  IF NEW.committed_amount IS NOT NULL AND NEW.committed_amount = 'NaN'::numeric THEN
    RAISE EXCEPTION 'committed_amount is not finite';
  END IF;
  IF NEW.disbursed_amount IS NOT NULL AND NEW.disbursed_amount = 'NaN'::numeric THEN
    RAISE EXCEPTION 'disbursed_amount is not finite';
  END IF;
  IF NEW.outstanding_amount IS NOT NULL AND NEW.outstanding_amount = 'NaN'::numeric THEN
    RAISE EXCEPTION 'outstanding_amount is not finite';
  END IF;
  IF NEW.taxonomy_assessment_amount IS NOT NULL AND NEW.taxonomy_assessment_amount = 'NaN'::numeric THEN
    RAISE EXCEPTION 'taxonomy_assessment_amount is not finite';
  END IF;

  IF NEW.supersedes_snapshot_id IS NOT NULL THEN
    SELECT * INTO prior
    FROM public.financing_position_snapshot
    WHERE id = NEW.supersedes_snapshot_id
      AND organization_id = NEW.organization_id
    FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'superseded snapshot was not found for this organization';
    END IF;
    IF prior.facility_id IS DISTINCT FROM NEW.facility_id THEN
      RAISE EXCEPTION 'correction must belong to the same facility';
    END IF;
    IF prior.is_effective IS NOT TRUE OR prior.superseded_by_id IS NOT NULL THEN
      RAISE EXCEPTION 'snapshot already has an effective correction';
    END IF;
    IF NEW.corrected_by IS DISTINCT FROM app.current_user_id() THEN
      RAISE EXCEPTION 'correction must be recorded by the signed-in user';
    END IF;
    -- Clear the effective unique slot before the correcting row inserts.
    UPDATE public.financing_position_snapshot
    SET is_effective = false
    WHERE id = prior.id
      AND organization_id = NEW.organization_id
      AND is_effective = true
      AND superseded_by_id IS NULL;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'snapshot already has an effective correction';
    END IF;
  END IF;

  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION app.financing_snapshot_after_insert()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.supersedes_snapshot_id IS NOT NULL THEN
    UPDATE public.financing_position_snapshot
    SET superseded_by_id = NEW.id
    WHERE id = NEW.supersedes_snapshot_id
      AND organization_id = NEW.organization_id
      AND is_effective = false
      AND superseded_by_id IS NULL;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'corrected snapshot could not be linked to the new effective row';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION app.financing_reject_allocation_limits()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  snap public.financing_position_snapshot%ROWTYPE;
  share_sum numeric;
  amount_sum numeric;
  known_amount numeric;
BEGIN
  SELECT * INTO snap
  FROM public.financing_position_snapshot
  WHERE id = NEW.snapshot_id
    AND organization_id = NEW.organization_id
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'allocation snapshot was not found for this organization';
  END IF;
  IF snap.facility_id IS DISTINCT FROM NEW.facility_id THEN
    RAISE EXCEPTION 'allocation facility must match the snapshot facility';
  END IF;
  IF snap.is_effective IS NOT TRUE OR snap.superseded_by_id IS NOT NULL THEN
    RAISE EXCEPTION 'allocations cannot be written against a superseded snapshot';
  END IF;

  IF NEW.share IS NOT NULL AND NEW.share = 'NaN'::numeric THEN
    RAISE EXCEPTION 'allocation share is not finite';
  END IF;
  IF NEW.amount IS NOT NULL AND NEW.amount = 'NaN'::numeric THEN
    RAISE EXCEPTION 'allocation amount is not finite';
  END IF;

  SELECT COALESCE(sum(share) FILTER (WHERE share IS NOT NULL), 0),
         COALESCE(sum(amount) FILTER (WHERE amount IS NOT NULL), 0)
    INTO share_sum, amount_sum
  FROM public.financing_activity_allocation
  WHERE snapshot_id = NEW.snapshot_id
    AND organization_id = NEW.organization_id
    AND amount_kind = NEW.amount_kind
    AND (TG_OP = 'INSERT' OR id IS DISTINCT FROM NEW.id);

  share_sum := share_sum + COALESCE(NEW.share, 0);
  amount_sum := amount_sum + COALESCE(NEW.amount, 0);

  IF share_sum > 1 THEN
    RAISE EXCEPTION 'allocation shares exceed one for this snapshot and amount basis';
  END IF;

  known_amount := CASE NEW.amount_kind
    WHEN 'committed' THEN snap.committed_amount
    WHEN 'disbursed' THEN snap.disbursed_amount
    WHEN 'outstanding' THEN snap.outstanding_amount
    WHEN 'taxonomy_assessment' THEN snap.taxonomy_assessment_amount
  END;

  IF known_amount IS NOT NULL AND amount_sum > known_amount THEN
    RAISE EXCEPTION 'allocated amounts exceed the known snapshot amount for this basis';
  END IF;

  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS financing_facility_identity_guard ON public.financing_facility;
CREATE TRIGGER financing_facility_identity_guard
  BEFORE UPDATE ON public.financing_facility
  FOR EACH ROW EXECUTE FUNCTION app.financing_reject_identity_reassignment();

DROP TRIGGER IF EXISTS financing_snapshot_before_insert ON public.financing_position_snapshot;
CREATE TRIGGER financing_snapshot_before_insert
  BEFORE INSERT ON public.financing_position_snapshot
  FOR EACH ROW EXECUTE FUNCTION app.financing_snapshot_before_insert();

DROP TRIGGER IF EXISTS financing_snapshot_after_insert ON public.financing_position_snapshot;
CREATE TRIGGER financing_snapshot_after_insert
  AFTER INSERT ON public.financing_position_snapshot
  FOR EACH ROW EXECUTE FUNCTION app.financing_snapshot_after_insert();

DROP TRIGGER IF EXISTS financing_snapshot_reject_mutation ON public.financing_position_snapshot;
CREATE TRIGGER financing_snapshot_reject_mutation
  BEFORE UPDATE OR DELETE ON public.financing_position_snapshot
  FOR EACH ROW EXECUTE FUNCTION app.financing_reject_snapshot_mutation();

DROP TRIGGER IF EXISTS financing_allocation_limits ON public.financing_activity_allocation;
CREATE TRIGGER financing_allocation_limits
  BEFORE INSERT OR UPDATE ON public.financing_activity_allocation
  FOR EACH ROW EXECUTE FUNCTION app.financing_reject_allocation_limits();

DROP TRIGGER IF EXISTS financing_audit_reject_change ON public.financing_audit_event;
CREATE TRIGGER financing_audit_reject_change
  BEFORE UPDATE OR DELETE ON public.financing_audit_event
  FOR EACH ROW EXECUTE FUNCTION app.financing_reject_history_change();

REVOKE ALL ON FUNCTION app.financing_reject_history_change() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.financing_reject_snapshot_mutation() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.financing_reject_identity_reassignment() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.financing_snapshot_before_insert() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.financing_snapshot_after_insert() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.financing_reject_allocation_limits() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.financing_reject_history_change() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.financing_reject_snapshot_mutation() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.financing_reject_identity_reassignment() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.financing_snapshot_before_insert() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.financing_snapshot_after_insert() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.financing_reject_allocation_limits() TO rethink_app;

-- ---------------------------------------------------------------------------
-- Grants and RLS
-- ---------------------------------------------------------------------------

REVOKE ALL ON TABLE public.financing_facility FROM PUBLIC;
REVOKE ALL ON TABLE public.financing_position_snapshot FROM PUBLIC;
REVOKE ALL ON TABLE public.financing_activity_allocation FROM PUBLIC;
REVOKE ALL ON TABLE public.financing_audit_event FROM PUBLIC;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.financing_facility TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.financing_position_snapshot TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.financing_activity_allocation TO rethink_app;
GRANT SELECT, INSERT ON TABLE public.financing_audit_event TO rethink_app;

ALTER TABLE public.financing_facility ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.financing_facility FORCE ROW LEVEL SECURITY;
ALTER TABLE public.financing_position_snapshot ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.financing_position_snapshot FORCE ROW LEVEL SECURITY;
ALTER TABLE public.financing_activity_allocation ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.financing_activity_allocation FORCE ROW LEVEL SECURITY;
ALTER TABLE public.financing_audit_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.financing_audit_event FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'financing_facility',
      'financing_position_snapshot',
      'financing_activity_allocation',
      'financing_audit_event'
    ]) AS table_name
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS financing_select ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS financing_insert ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS financing_update ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS financing_delete ON public.%I', rec.table_name);
    EXECUTE format(
      'CREATE POLICY financing_select ON public.%I FOR SELECT TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.is_active_member((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
    EXECUTE format(
      'CREATE POLICY financing_insert ON public.%I FOR INSERT TO rethink_app '
      'WITH CHECK ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
  END LOOP;
END $$;

CREATE POLICY financing_update ON public.financing_facility FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

CREATE POLICY financing_delete ON public.financing_facility FOR DELETE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

-- Snapshot UPDATE is only for the supersession pointer set by the insert trigger.
-- DELETE is granted so the trigger can reject it with a clear message.
CREATE POLICY financing_update ON public.financing_position_snapshot FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );
CREATE POLICY financing_delete ON public.financing_position_snapshot FOR DELETE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

CREATE POLICY financing_update ON public.financing_activity_allocation FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

CREATE POLICY financing_delete ON public.financing_activity_allocation FOR DELETE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

COMMENT ON TABLE public.financing_facility IS
  'Organisation-owned financing facility. instance_key is the shared financing_instance_id used by PCAF and PGT. Not exposures.id and not formula_id.';
COMMENT ON COLUMN public.financing_facility.instance_key IS
  'Shared external financing_instance_id. Server-generated for new facilities. Existing trusted PCAF keys may be reused without rewriting financed_emissions.';
COMMENT ON COLUMN public.financing_facility.instrument_type IS
  'Financing instrument category. Not a PCAF asset class and not a taxonomy classification.';
COMMENT ON TABLE public.financing_position_snapshot IS
  'Append-only position history. Corrections insert a new row that supersedes an effective snapshot. Amounts are never derived from exposures.amount_pkr.';
COMMENT ON COLUMN public.financing_position_snapshot.committed_amount IS
  'Nullable. Null is unknown. Explicit zero is recorded as zero.';
COMMENT ON COLUMN public.financing_position_snapshot.disbursed_amount IS
  'Nullable. Separate from committed, outstanding, and taxonomy assessment amounts.';
COMMENT ON COLUMN public.financing_position_snapshot.outstanding_amount IS
  'Nullable. Not interchangeable with committed or disbursed amounts.';
COMMENT ON COLUMN public.financing_position_snapshot.taxonomy_assessment_amount IS
  'Nullable amount that a taxonomy file will assess. Not derived from the other three amount columns.';
COMMENT ON TABLE public.financing_activity_allocation IS
  'Economic split of a facility snapshot amount basis. Separate from pgt_assessment_activity allocations and PCAF results.';
COMMENT ON TABLE public.financing_audit_event IS
  'Append-only audit foundation. The next API phase must set actor_id from the authenticated session user before insert.';
