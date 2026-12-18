-- PGT.2B evidence collection for module pgt_taxonomy.
-- Prepared only. Do not apply to production or the shared development database.
-- Does not classify alignment and does not alter PCAF, GHG, Noventra, or industrial tables
-- beyond one unique index on counterparties (id, organization_id) required for composite foreign keys.
-- Apply after 0033_industrial_import_identity.sql on an isolated database.

CREATE UNIQUE INDEX IF NOT EXISTS pgt_counterparties_id_org_key
  ON public.counterparties (id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_assessment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  counterparty_id uuid NOT NULL,
  financing_instance_id text NOT NULL,
  reporting_year integer NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  methodology_version text NOT NULL,
  currency text NOT NULL,
  amount_basis text NOT NULL,
  status text NOT NULL DEFAULT 'draft',
  lock_version integer NOT NULL DEFAULT 1,
  idempotency_key text,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_assessment_instance_check CHECK (char_length(btrim(financing_instance_id)) BETWEEN 1 AND 128),
  CONSTRAINT pgt_assessment_year_check CHECK (reporting_year BETWEEN 1990 AND 2200),
  CONSTRAINT pgt_assessment_period_check CHECK (period_end >= period_start),
  CONSTRAINT pgt_assessment_version_check CHECK (methodology_version = 'pgt-methodology-2025.2a'),
  CONSTRAINT pgt_assessment_currency_check CHECK (currency ~ '^[A-Z]{3}$'),
  CONSTRAINT pgt_assessment_amount_basis_check CHECK (
    amount_basis IN ('outstanding_financing', 'committed_financing', 'facilitated_amount', 'other')
  ),
  CONSTRAINT pgt_assessment_status_check CHECK (status = 'draft'),
  CONSTRAINT pgt_assessment_lock_check CHECK (lock_version >= 1),
  CONSTRAINT pgt_assessment_counterparty_same_org_fkey
    FOREIGN KEY (counterparty_id, organization_id)
    REFERENCES public.counterparties (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_assessment_id_organization_key
  ON public.pgt_assessment (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_assessment_one_draft
  ON public.pgt_assessment (organization_id, counterparty_id, financing_instance_id, reporting_year, methodology_version)
  WHERE status = 'draft';

CREATE UNIQUE INDEX IF NOT EXISTS pgt_assessment_idempotency_key
  ON public.pgt_assessment (organization_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS pgt_assessment_org_idx
  ON public.pgt_assessment (organization_id);

CREATE INDEX IF NOT EXISTS pgt_assessment_counterparty_idx
  ON public.pgt_assessment (counterparty_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_assessment_activity (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_id uuid NOT NULL,
  activity_code text,
  entry_route text NOT NULL,
  line_role text NOT NULL,
  allocation_share numeric(12, 8),
  allocation_amount numeric(20, 2),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_assessment_activity_route_check CHECK (
    (entry_route = 'listed_card' AND activity_code IS NOT NULL)
    OR entry_route = 'transversal_adaptation'
  ),
  CONSTRAINT pgt_assessment_activity_role_check CHECK (line_role IN ('whole_facility', 'component')),
  CONSTRAINT pgt_assessment_activity_share_check CHECK (
    allocation_share IS NULL OR (allocation_share >= 0 AND allocation_share <= 1)
  ),
  CONSTRAINT pgt_assessment_activity_amount_check CHECK (
    allocation_amount IS NULL OR allocation_amount >= 0
  ),
  CONSTRAINT pgt_assessment_activity_same_org_fkey
    FOREIGN KEY (assessment_id, organization_id)
    REFERENCES public.pgt_assessment (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_assessment_activity_id_organization_key
  ON public.pgt_assessment_activity (id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_assessment_activity_org_idx
  ON public.pgt_assessment_activity (organization_id);

CREATE INDEX IF NOT EXISTS pgt_assessment_activity_assessment_idx
  ON public.pgt_assessment_activity (assessment_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_activity_objective (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_activity_id uuid NOT NULL,
  objective_code text NOT NULL,
  CONSTRAINT pgt_activity_objective_code_check CHECK (
    objective_code IN (
      'climate_change_mitigation',
      'climate_change_adaptation',
      'sustainable_use_and_protection_of_water_resources',
      'protection_of_healthy_ecosystems_and_biodiversity',
      'pollution_prevention_and_control',
      'promotion_of_circular_economy',
      'sustainable_land_management'
    )
  ),
  CONSTRAINT pgt_activity_objective_same_org_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_activity_objective_unique UNIQUE (assessment_activity_id, objective_code)
);

CREATE INDEX IF NOT EXISTS pgt_activity_objective_org_idx
  ON public.pgt_activity_objective (organization_id);

CREATE INDEX IF NOT EXISTS pgt_activity_objective_activity_idx
  ON public.pgt_activity_objective (assessment_activity_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_response (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_activity_id uuid NOT NULL,
  requirement_id text NOT NULL,
  answer_type text NOT NULL,
  state text NOT NULL,
  numeric_value numeric(24, 8),
  unit text,
  boolean_value boolean,
  text_value text,
  selection_value text,
  document_ref text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_response_answer_type_check CHECK (
    answer_type IN ('numeric', 'boolean', 'text', 'selection', 'document')
  ),
  CONSTRAINT pgt_response_state_check CHECK (
    state IN (
      'compliant',
      'non_compliant',
      'not_applicable_with_justification',
      'insufficient_information',
      'pending_evidence',
      'requires_expert_review'
    )
  ),
  CONSTRAINT pgt_response_same_org_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_response_activity_requirement_key UNIQUE (assessment_activity_id, requirement_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_response_id_organization_key
  ON public.pgt_response (id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_response_org_idx
  ON public.pgt_response (organization_id);

CREATE INDEX IF NOT EXISTS pgt_response_activity_idx
  ON public.pgt_response (assessment_activity_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_mss_file (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  counterparty_id uuid NOT NULL,
  methodology_version text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_mss_file_version_check CHECK (methodology_version = 'pgt-methodology-2025.2a'),
  CONSTRAINT pgt_mss_file_counterparty_same_org_fkey
    FOREIGN KEY (counterparty_id, organization_id)
    REFERENCES public.counterparties (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_mss_file_counterparty_version_key UNIQUE (organization_id, counterparty_id, methodology_version)
);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_mss_file_id_organization_key
  ON public.pgt_mss_file (id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_mss_file_org_idx
  ON public.pgt_mss_file (organization_id);

CREATE INDEX IF NOT EXISTS pgt_mss_file_counterparty_idx
  ON public.pgt_mss_file (counterparty_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_mss_response (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  mss_file_id uuid NOT NULL,
  requirement_id text NOT NULL,
  answer_type text NOT NULL,
  state text NOT NULL,
  numeric_value numeric(24, 8),
  unit text,
  boolean_value boolean,
  text_value text,
  selection_value text,
  document_ref text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_mss_response_answer_type_check CHECK (
    answer_type IN ('numeric', 'boolean', 'text', 'selection', 'document')
  ),
  CONSTRAINT pgt_mss_response_state_check CHECK (
    state IN (
      'compliant',
      'non_compliant',
      'not_applicable_with_justification',
      'insufficient_information',
      'pending_evidence',
      'requires_expert_review'
    )
  ),
  CONSTRAINT pgt_mss_response_same_org_fkey
    FOREIGN KEY (mss_file_id, organization_id)
    REFERENCES public.pgt_mss_file (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_mss_response_file_requirement_key UNIQUE (mss_file_id, requirement_id)
);

CREATE INDEX IF NOT EXISTS pgt_mss_response_org_idx
  ON public.pgt_mss_response (organization_id);

CREATE INDEX IF NOT EXISTS pgt_mss_response_file_idx
  ON public.pgt_mss_response (mss_file_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_evidence (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  counterparty_id uuid NOT NULL,
  assessment_activity_id uuid,
  mss_file_id uuid,
  requirement_id text NOT NULL,
  storage_ref text NOT NULL,
  document_state text NOT NULL DEFAULT 'metadata_only',
  valid_from timestamptz NOT NULL,
  valid_until timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_evidence_one_boundary_check CHECK (
    (assessment_activity_id IS NOT NULL AND mss_file_id IS NULL)
    OR (assessment_activity_id IS NULL AND mss_file_id IS NOT NULL)
  ),
  CONSTRAINT pgt_evidence_window_check CHECK (valid_until IS NULL OR valid_until > valid_from),
  -- uploaded_unverified and verified are reserved for a later private store.
  -- This release can record metadata only, so a client cannot claim a document was checked.
  CONSTRAINT pgt_evidence_document_state_check CHECK (document_state = 'metadata_only'),
  CONSTRAINT pgt_evidence_ref_check CHECK (
    position('://' in storage_ref) = 0
    AND position('..' in storage_ref) = 0
    AND position(chr(92) in storage_ref) = 0
    AND storage_ref LIKE 'org/' || organization_id::text || '/pgt/%'
  ),
  CONSTRAINT pgt_evidence_counterparty_same_org_fkey
    FOREIGN KEY (counterparty_id, organization_id)
    REFERENCES public.counterparties (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_evidence_activity_same_org_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_evidence_mss_same_org_fkey
    FOREIGN KEY (mss_file_id, organization_id)
    REFERENCES public.pgt_mss_file (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_evidence_id_organization_key
  ON public.pgt_evidence (id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_evidence_org_idx
  ON public.pgt_evidence (organization_id);

CREATE INDEX IF NOT EXISTS pgt_evidence_counterparty_idx
  ON public.pgt_evidence (counterparty_id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_evidence_activity_idx
  ON public.pgt_evidence (assessment_activity_id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_evidence_mss_idx
  ON public.pgt_evidence (mss_file_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_revision (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_id uuid NOT NULL,
  revision_no integer NOT NULL,
  snapshot jsonb NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_revision_no_check CHECK (revision_no >= 1),
  CONSTRAINT pgt_revision_same_org_fkey
    FOREIGN KEY (assessment_id, organization_id)
    REFERENCES public.pgt_assessment (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_revision_assessment_no_key UNIQUE (assessment_id, revision_no)
);

CREATE UNIQUE INDEX IF NOT EXISTS pgt_revision_id_organization_key
  ON public.pgt_revision (id, organization_id);

CREATE INDEX IF NOT EXISTS pgt_revision_org_idx
  ON public.pgt_revision (organization_id);

CREATE INDEX IF NOT EXISTS pgt_revision_assessment_idx
  ON public.pgt_revision (assessment_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_approval (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  revision_id uuid NOT NULL,
  prepared_by uuid NOT NULL,
  approved_by uuid NOT NULL,
  decision text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_approval_decision_check CHECK (decision IN ('recorded', 'returned')),
  CONSTRAINT pgt_approval_distinct_users_check CHECK (prepared_by <> approved_by),
  CONSTRAINT pgt_approval_same_org_fkey
    FOREIGN KEY (revision_id, organization_id)
    REFERENCES public.pgt_revision (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT pgt_approval_revision_key UNIQUE (revision_id)
);

CREATE INDEX IF NOT EXISTS pgt_approval_org_idx
  ON public.pgt_approval (organization_id);

CREATE INDEX IF NOT EXISTS pgt_approval_revision_idx
  ON public.pgt_approval (revision_id, organization_id);

CREATE TABLE IF NOT EXISTS public.pgt_audit_event (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_id uuid,
  actor_id uuid,
  action text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_audit_event_action_check CHECK (char_length(btrim(action)) BETWEEN 1 AND 80)
);

CREATE INDEX IF NOT EXISTS pgt_audit_event_org_idx
  ON public.pgt_audit_event (organization_id);

CREATE INDEX IF NOT EXISTS pgt_audit_event_assessment_idx
  ON public.pgt_audit_event (assessment_id, organization_id);

CREATE OR REPLACE FUNCTION app.pgt_reject_history_change()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'pgt revision, approval, and audit records cannot be updated or deleted';
END;
$$;

DROP TRIGGER IF EXISTS pgt_revision_reject_change ON public.pgt_revision;
CREATE TRIGGER pgt_revision_reject_change
  BEFORE UPDATE OR DELETE ON public.pgt_revision
  FOR EACH ROW EXECUTE FUNCTION app.pgt_reject_history_change();

DROP TRIGGER IF EXISTS pgt_approval_reject_change ON public.pgt_approval;
CREATE TRIGGER pgt_approval_reject_change
  BEFORE UPDATE OR DELETE ON public.pgt_approval
  FOR EACH ROW EXECUTE FUNCTION app.pgt_reject_history_change();

DROP TRIGGER IF EXISTS pgt_audit_event_reject_change ON public.pgt_audit_event;
CREATE TRIGGER pgt_audit_event_reject_change
  BEFORE UPDATE OR DELETE ON public.pgt_audit_event
  FOR EACH ROW EXECUTE FUNCTION app.pgt_reject_history_change();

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

DROP TRIGGER IF EXISTS pgt_assessment_activity_allocation ON public.pgt_assessment_activity;
CREATE TRIGGER pgt_assessment_activity_allocation
  AFTER INSERT OR UPDATE ON public.pgt_assessment_activity
  FOR EACH ROW EXECUTE FUNCTION app.pgt_reject_allocation_overlap();

CREATE OR REPLACE FUNCTION app.membership_can_approve(p_org uuid)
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
        WHEN uo.permissions ? 'can_approve'
          THEN COALESCE((uo.permissions ->> 'can_approve')::boolean, false)
        ELSE false
      END
  )
$$;

CREATE OR REPLACE FUNCTION app.pgt_reject_unauthorised_approval()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  preparer uuid;
BEGIN
  IF NEW.approved_by IS DISTINCT FROM app.current_user_id() THEN
    RAISE EXCEPTION 'approval must be recorded by the signed-in user';
  END IF;
  IF NOT COALESCE(app.membership_can_approve(NEW.organization_id), false) THEN
    RAISE EXCEPTION 'edit permission cannot approve a PGT record';
  END IF;
  SELECT created_by INTO preparer
  FROM public.pgt_revision
  WHERE id = NEW.revision_id
    AND organization_id = NEW.organization_id;
  IF preparer IS NULL OR preparer IS DISTINCT FROM NEW.prepared_by OR preparer = NEW.approved_by THEN
    RAISE EXCEPTION 'preparer cannot approve the same revision';
  END IF;
  IF NEW.decision NOT IN ('recorded', 'returned') THEN
    RAISE EXCEPTION 'approval decision is not an alignment result';
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS pgt_approval_authorise ON public.pgt_approval;
CREATE TRIGGER pgt_approval_authorise
  BEFORE INSERT ON public.pgt_approval
  FOR EACH ROW EXECUTE FUNCTION app.pgt_reject_unauthorised_approval();

REVOKE ALL ON FUNCTION app.pgt_reject_history_change() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.pgt_reject_allocation_overlap() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.pgt_reject_history_change() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.pgt_reject_allocation_overlap() TO rethink_app;
REVOKE ALL ON FUNCTION app.membership_can_approve(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.pgt_reject_unauthorised_approval() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.membership_can_approve(uuid) TO rethink_app;
GRANT EXECUTE ON FUNCTION app.pgt_reject_unauthorised_approval() TO rethink_app;

REVOKE ALL ON TABLE public.pgt_assessment FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_assessment_activity FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_activity_objective FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_response FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_mss_file FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_mss_response FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_evidence FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_revision FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_approval FROM PUBLIC;
REVOKE ALL ON TABLE public.pgt_audit_event FROM PUBLIC;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_assessment TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_assessment_activity TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_activity_objective TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_response TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_mss_file TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_mss_response TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_evidence TO rethink_app;
GRANT SELECT, INSERT ON TABLE public.pgt_revision TO rethink_app;
GRANT SELECT, INSERT ON TABLE public.pgt_approval TO rethink_app;
GRANT SELECT, INSERT ON TABLE public.pgt_audit_event TO rethink_app;

ALTER TABLE public.pgt_assessment ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_assessment FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_assessment_activity ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_assessment_activity FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_activity_objective ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_activity_objective FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_response ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_response FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_mss_file ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_mss_file FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_mss_response ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_mss_response FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_evidence FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_revision ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_revision FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_approval ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_approval FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_audit_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_audit_event FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'pgt_assessment',
      'pgt_assessment_activity',
      'pgt_activity_objective',
      'pgt_response',
      'pgt_mss_file',
      'pgt_mss_response',
      'pgt_evidence',
      'pgt_revision',
      'pgt_audit_event'
    ]) AS table_name
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS pgt_select ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS pgt_insert ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS pgt_update ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS pgt_delete ON public.%I', rec.table_name);
    EXECUTE format(
      'CREATE POLICY pgt_select ON public.%I FOR SELECT TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.is_active_member((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
    EXECUTE format(
      'CREATE POLICY pgt_insert ON public.%I FOR INSERT TO rethink_app '
      'WITH CHECK ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
  END LOOP;
END $$;

DROP POLICY IF EXISTS pgt_select ON public.pgt_approval;
DROP POLICY IF EXISTS pgt_insert ON public.pgt_approval;
CREATE POLICY pgt_select ON public.pgt_approval FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_insert ON public.pgt_approval FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_approve((SELECT app.current_organization_id())))
  );

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'pgt_assessment',
      'pgt_assessment_activity',
      'pgt_activity_objective',
      'pgt_response',
      'pgt_mss_file',
      'pgt_mss_response',
      'pgt_evidence'
    ]) AS table_name
  LOOP
    EXECUTE format(
      'CREATE POLICY pgt_update ON public.%I FOR UPDATE TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))'
      ') WITH CHECK ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
    EXECUTE format(
      'CREATE POLICY pgt_delete ON public.%I FOR DELETE TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
  END LOOP;
END $$;
