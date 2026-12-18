-- PGT.5C local-pilot classification proposals and approvals.
-- Local Pilot — Not Reportable. official/reportable CHECKs force false.
-- Apply only to isolated pgt_local (127.0.0.1:55434). Never production.
BEGIN;

-- Soft pointer on assessment to the current open proposal (cleared / superseded in app).
ALTER TABLE public.pgt_assessment
  ADD COLUMN IF NOT EXISTS classification_current_proposal_id uuid;

CREATE TABLE public.pgt_classification_proposal (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_id uuid NOT NULL,
  assessment_activity_id uuid NOT NULL,
  activity_code text NOT NULL,
  revision_id uuid NOT NULL,
  methodology_version text NOT NULL,
  package_version text NOT NULL,
  engine_version text NOT NULL,
  candidate_version text NOT NULL,
  proposed_outcome text NOT NULL,
  status text NOT NULL DEFAULT 'draft_proposal',
  snapshot jsonb NOT NULL,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  prepared_by uuid NOT NULL,
  submitted_by uuid,
  submitted_at timestamptz,
  lock_token text,
  content_hash text,
  created_at timestamptz NOT NULL DEFAULT now(),
  reportable boolean NOT NULL DEFAULT false,
  official boolean NOT NULL DEFAULT false,
  CONSTRAINT pgt_classification_proposal_scope_key UNIQUE (id, organization_id),
  CONSTRAINT pgt_classification_proposal_activity_code_check CHECK (btrim(activity_code) <> ''),
  CONSTRAINT pgt_classification_proposal_versions_check CHECK (
    btrim(methodology_version) <> ''
    AND btrim(package_version) <> ''
    AND btrim(engine_version) <> ''
    AND btrim(candidate_version) <> ''
  ),
  CONSTRAINT pgt_classification_proposal_outcome_check CHECK (btrim(proposed_outcome) <> ''),
  CONSTRAINT pgt_classification_proposal_status_check CHECK (
    status IN (
      'draft_proposal',
      'submitted_for_review',
      'approved_local_pilot',
      'returned_for_revision',
      'superseded_stale'
    )
  ),
  CONSTRAINT pgt_classification_proposal_reportable_check CHECK (reportable = false),
  CONSTRAINT pgt_classification_proposal_official_check CHECK (official = false),
  CONSTRAINT pgt_classification_proposal_submit_check CHECK (
    (submitted_by IS NULL) = (submitted_at IS NULL)
  ),
  CONSTRAINT pgt_classification_proposal_assessment_scope_fkey
    FOREIGN KEY (assessment_id, organization_id)
    REFERENCES public.pgt_assessment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_classification_proposal_activity_scope_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_classification_proposal_revision_scope_fkey
    FOREIGN KEY (revision_id, organization_id)
    REFERENCES public.pgt_revision (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX pgt_classification_proposal_assessment_idx
  ON public.pgt_classification_proposal (assessment_id, organization_id, created_at DESC, id);
CREATE INDEX pgt_classification_proposal_activity_idx
  ON public.pgt_classification_proposal (assessment_activity_id, organization_id, created_at DESC);
CREATE INDEX pgt_classification_proposal_revision_idx
  ON public.pgt_classification_proposal (revision_id, organization_id);
CREATE INDEX pgt_classification_proposal_status_idx
  ON public.pgt_classification_proposal (assessment_id, organization_id, status);

-- Point assessment soft pointer after proposal table exists.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'pgt_assessment_classification_proposal_fkey'
  ) THEN
    ALTER TABLE public.pgt_assessment
      ADD CONSTRAINT pgt_assessment_classification_proposal_fkey
      FOREIGN KEY (classification_current_proposal_id, organization_id)
      REFERENCES public.pgt_classification_proposal (id, organization_id)
      ON DELETE SET NULL;
  END IF;
END $$;

CREATE TABLE public.pgt_classification_approval (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  proposal_id uuid NOT NULL,
  revision_id uuid NOT NULL,
  decision text NOT NULL,
  prepared_by uuid NOT NULL,
  approved_by uuid NOT NULL,
  decision_rationale text NOT NULL,
  evidence_references jsonb NOT NULL,
  methodology_version text NOT NULL,
  engine_version text NOT NULL,
  package_version text NOT NULL,
  snapshot jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  reportable boolean NOT NULL DEFAULT false,
  official boolean NOT NULL DEFAULT false,
  CONSTRAINT pgt_classification_approval_scope_key UNIQUE (id, organization_id),
  CONSTRAINT pgt_classification_approval_proposal_key UNIQUE (proposal_id),
  CONSTRAINT pgt_classification_approval_decision_check CHECK (
    decision IN ('approved_local_pilot', 'returned_for_revision')
  ),
  CONSTRAINT pgt_classification_approval_self_check CHECK (prepared_by <> approved_by),
  CONSTRAINT pgt_classification_approval_rationale_check CHECK (btrim(decision_rationale) <> ''),
  CONSTRAINT pgt_classification_approval_reportable_check CHECK (reportable = false),
  CONSTRAINT pgt_classification_approval_official_check CHECK (official = false),
  CONSTRAINT pgt_classification_approval_versions_check CHECK (
    btrim(methodology_version) <> ''
    AND btrim(engine_version) <> ''
    AND btrim(package_version) <> ''
  ),
  CONSTRAINT pgt_classification_approval_proposal_scope_fkey
    FOREIGN KEY (proposal_id, organization_id)
    REFERENCES public.pgt_classification_proposal (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_classification_approval_revision_scope_fkey
    FOREIGN KEY (revision_id, organization_id)
    REFERENCES public.pgt_revision (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX pgt_classification_approval_org_idx
  ON public.pgt_classification_approval (organization_id, created_at DESC);
CREATE INDEX pgt_classification_approval_proposal_idx
  ON public.pgt_classification_approval (proposal_id, organization_id);

-- Proposals: insert-only for snapshot body; status/workflow fields may update via allowed transitions.
CREATE FUNCTION app.pgt_check_classification_proposal_mutation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
  actor uuid := app.current_user_id();
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'PGT classification proposals cannot be deleted'
      USING ERRCODE = 'check_violation';
  END IF;

  IF TG_OP = 'INSERT' THEN
    IF NEW.reportable IS DISTINCT FROM false OR NEW.official IS DISTINCT FROM false THEN
      RAISE EXCEPTION 'PGT classification proposals are never reportable or official'
        USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status IS DISTINCT FROM 'draft_proposal' THEN
      RAISE EXCEPTION 'new PGT classification proposals must start as draft_proposal'
        USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.prepared_by IS DISTINCT FROM actor
       OR NOT COALESCE(app.membership_can_edit(NEW.organization_id), false) THEN
      RAISE EXCEPTION 'PGT classification proposal requires the signed-in editor'
        USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.submitted_by IS NOT NULL OR NEW.submitted_at IS NOT NULL THEN
      RAISE EXCEPTION 'new PGT classification proposals cannot already be submitted'
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  -- Immutable snapshot identity and evaluation payload.
  IF ROW(
       NEW.id, NEW.organization_id, NEW.assessment_id, NEW.assessment_activity_id,
       NEW.activity_code, NEW.revision_id, NEW.methodology_version, NEW.package_version,
       NEW.engine_version, NEW.candidate_version, NEW.proposed_outcome, NEW.snapshot,
       NEW.evidence_refs, NEW.prepared_by, NEW.created_at, NEW.reportable, NEW.official,
       NEW.lock_token, NEW.content_hash
     ) IS DISTINCT FROM ROW(
       OLD.id, OLD.organization_id, OLD.assessment_id, OLD.assessment_activity_id,
       OLD.activity_code, OLD.revision_id, OLD.methodology_version, OLD.package_version,
       OLD.engine_version, OLD.candidate_version, OLD.proposed_outcome, OLD.snapshot,
       OLD.evidence_refs, OLD.prepared_by, OLD.created_at, OLD.reportable, OLD.official,
       OLD.lock_token, OLD.content_hash
     ) THEN
    RAISE EXCEPTION 'PGT classification proposal snapshot and identity are immutable'
      USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.status IS NOT DISTINCT FROM OLD.status
     AND NEW.submitted_by IS NOT DISTINCT FROM OLD.submitted_by
     AND NEW.submitted_at IS NOT DISTINCT FROM OLD.submitted_at THEN
    RETURN NEW;
  END IF;

  -- Allowed workflow transitions only.
  IF OLD.status = 'draft_proposal' AND NEW.status = 'submitted_for_review' THEN
    IF NEW.submitted_by IS DISTINCT FROM actor
       OR NOT COALESCE(app.membership_can_edit(OLD.organization_id), false) THEN
      RAISE EXCEPTION 'PGT classification submit requires the signed-in editor'
        USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.submitted_at IS NULL THEN
      RAISE EXCEPTION 'submitted_at is required when submitting a classification proposal'
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF OLD.status = 'submitted_for_review'
     AND NEW.status IN ('approved_local_pilot', 'returned_for_revision') THEN
    IF NOT COALESCE(app.membership_can_approve(OLD.organization_id), false) THEN
      RAISE EXCEPTION 'PGT classification decision requires a signed-in approver'
        USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
       OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
      RAISE EXCEPTION 'submission provenance is immutable after submit'
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF NEW.status = 'superseded_stale'
     AND OLD.status IN (
       'draft_proposal', 'submitted_for_review', 'approved_local_pilot', 'returned_for_revision'
     ) THEN
    -- Stale-marking is allowed for editors (revision advance) without changing other workflow fields.
    IF NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
       OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
      RAISE EXCEPTION 'submission provenance is immutable when marking proposal stale'
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  RAISE EXCEPTION 'PGT classification proposal status transition is not allowed (% -> %)',
    OLD.status, NEW.status
    USING ERRCODE = 'check_violation';
END;
$$;

CREATE FUNCTION app.pgt_check_classification_approval_mutation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
  actor uuid := app.current_user_id();
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'UPDATE' THEN
    RAISE EXCEPTION 'PGT classification approvals cannot be updated or deleted'
      USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.reportable IS DISTINCT FROM false OR NEW.official IS DISTINCT FROM false THEN
    RAISE EXCEPTION 'PGT classification approvals are never reportable or official'
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.prepared_by = NEW.approved_by THEN
    RAISE EXCEPTION 'PGT classification self-approval is forbidden'
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.approved_by IS DISTINCT FROM actor
     OR NOT COALESCE(app.membership_can_approve(NEW.organization_id), false) THEN
    RAISE EXCEPTION 'PGT classification approval requires the signed-in approver'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER pgt_classification_proposal_guard
  BEFORE INSERT OR UPDATE OR DELETE ON public.pgt_classification_proposal
  FOR EACH ROW EXECUTE FUNCTION app.pgt_check_classification_proposal_mutation();

CREATE TRIGGER pgt_classification_approval_guard
  BEFORE INSERT OR UPDATE OR DELETE ON public.pgt_classification_approval
  FOR EACH ROW EXECUTE FUNCTION app.pgt_check_classification_approval_mutation();

REVOKE ALL ON FUNCTION app.pgt_check_classification_proposal_mutation() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.pgt_check_classification_approval_mutation() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.pgt_check_classification_proposal_mutation() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.pgt_check_classification_approval_mutation() TO rethink_app;

REVOKE ALL ON TABLE public.pgt_classification_proposal, public.pgt_classification_approval
  FROM PUBLIC, rethink_app;
GRANT SELECT, INSERT ON TABLE public.pgt_classification_proposal TO rethink_app;
GRANT UPDATE (status, submitted_by, submitted_at) ON TABLE public.pgt_classification_proposal TO rethink_app;
GRANT SELECT, INSERT ON TABLE public.pgt_classification_approval TO rethink_app;
-- Soft pointer updates on assessment.
GRANT UPDATE (classification_current_proposal_id) ON TABLE public.pgt_assessment TO rethink_app;

ALTER TABLE public.pgt_classification_proposal ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_classification_proposal FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_classification_approval ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_classification_approval FORCE ROW LEVEL SECURITY;

CREATE POLICY pgt_classification_proposal_select ON public.pgt_classification_proposal
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_classification_proposal_insert ON public.pgt_classification_proposal
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_classification_proposal_update ON public.pgt_classification_proposal
  FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
      OR (SELECT app.membership_can_approve((SELECT app.current_organization_id())))
    )
  )
  WITH CHECK (organization_id = (SELECT app.current_organization_id()));

CREATE POLICY pgt_classification_approval_select ON public.pgt_classification_approval
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_classification_approval_insert ON public.pgt_classification_approval
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_approve((SELECT app.current_organization_id())))
  );

COMMIT;
