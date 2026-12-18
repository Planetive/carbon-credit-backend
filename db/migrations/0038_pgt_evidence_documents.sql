-- PGT.4B private evidence document metadata and assessment-scoped links.
-- Apply after 0037. File bytes live outside PostgreSQL; existing evidence
-- references, responses and revision snapshots are not modified.
BEGIN;

ALTER TABLE public.pgt_audit_event
  ADD COLUMN detail jsonb NOT NULL DEFAULT '{}'::jsonb;
CREATE INDEX pgt_audit_document_idx
  ON public.pgt_audit_event (organization_id, (detail ->> 'document_id'))
  WHERE detail ? 'document_id';

CREATE UNIQUE INDEX pgt_assessment_document_scope_key
  ON public.pgt_assessment (id, organization_id, counterparty_id, methodology_version);
CREATE UNIQUE INDEX pgt_assessment_activity_document_scope_key
  ON public.pgt_assessment_activity (id, organization_id, assessment_id);
CREATE UNIQUE INDEX pgt_mss_file_document_scope_key
  ON public.pgt_mss_file (id, organization_id, counterparty_id, methodology_version);

CREATE TABLE public.pgt_document (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  counterparty_id uuid NOT NULL,
  original_filename text NOT NULL,
  media_type text NOT NULL,
  size_bytes bigint NOT NULL,
  sha256 text NOT NULL,
  storage_key uuid NOT NULL UNIQUE,
  category text NOT NULL,
  issue_date date,
  expiry_date date,
  period_start date,
  period_end date,
  uploaded_by uuid NOT NULL,
  uploaded_at timestamptz NOT NULL DEFAULT now(),
  scan_status text NOT NULL DEFAULT 'unscanned',
  review_status text NOT NULL DEFAULT 'pending',
  reviewed_by uuid,
  reviewed_at timestamptz,
  review_note text,
  version integer NOT NULL DEFAULT 1,
  supersedes_id uuid UNIQUE,
  CONSTRAINT pgt_document_scope_key UNIQUE (id, organization_id, counterparty_id),
  CONSTRAINT pgt_document_counterparty_scope_fkey
    FOREIGN KEY (counterparty_id, organization_id)
    REFERENCES public.counterparties (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_document_supersedes_scope_fkey
    FOREIGN KEY (supersedes_id, organization_id, counterparty_id)
    REFERENCES public.pgt_document (id, organization_id, counterparty_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_document_metadata_check CHECK (
    btrim(original_filename) <> '' AND btrim(media_type) <> '' AND btrim(category) <> ''
    AND size_bytes > 0 AND sha256 COLLATE "C" ~ '^[0-9a-f]{64}$'
  ),
  CONSTRAINT pgt_document_dates_check CHECK (
    (period_start IS NULL) = (period_end IS NULL)
    AND period_end >= period_start
    AND expiry_date >= issue_date
  ),
  CONSTRAINT pgt_document_version_check CHECK (
    (version = 1 AND supersedes_id IS NULL)
    OR (version > 1 AND supersedes_id IS NOT NULL AND supersedes_id <> id)
  ),
  CONSTRAINT pgt_document_scan_status_check CHECK (scan_status IN ('unscanned', 'clean', 'rejected')),
  CONSTRAINT pgt_document_review_status_check CHECK (
    review_status IN ('pending', 'reviewed', 'rejected', 'superseded')
  ),
  CONSTRAINT pgt_document_review_provenance_check CHECK (
    (reviewed_by IS NULL) = (reviewed_at IS NULL)
    AND (reviewed_by IS NOT NULL OR review_note IS NULL)
    AND (review_status <> 'pending' OR reviewed_by IS NULL)
    AND (review_status NOT IN ('reviewed', 'rejected') OR reviewed_by IS NOT NULL)
    AND (reviewed_by IS NULL OR (
      scan_status = 'clean' AND reviewed_by <> uploaded_by AND reviewed_at >= uploaded_at
    ))
  )
);

CREATE INDEX pgt_document_counterparty_idx
  ON public.pgt_document (organization_id, counterparty_id, uploaded_at DESC, id);

CREATE TABLE public.pgt_document_link (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  counterparty_id uuid NOT NULL,
  assessment_id uuid NOT NULL,
  assessment_activity_id uuid,
  mss_file_id uuid,
  -- Derived on INSERT from the assessment, for durable MSS methodology
  -- equality even if the existing workflow supports other versions later.
  methodology_version text NOT NULL,
  requirement_id text NOT NULL,
  document_id uuid NOT NULL,
  linked_by uuid NOT NULL,
  linked_at timestamptz NOT NULL DEFAULT now(),
  unlinked_by uuid,
  unlinked_at timestamptz,
  CONSTRAINT pgt_document_link_target_check CHECK (num_nonnulls(assessment_activity_id, mss_file_id) = 1),
  CONSTRAINT pgt_document_link_requirement_check CHECK (btrim(requirement_id) <> ''),
  CONSTRAINT pgt_document_link_unlink_check CHECK (
    (unlinked_by IS NULL) = (unlinked_at IS NULL) AND unlinked_at >= linked_at
  ),
  CONSTRAINT pgt_document_link_document_scope_fkey
    FOREIGN KEY (document_id, organization_id, counterparty_id)
    REFERENCES public.pgt_document (id, organization_id, counterparty_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_document_link_assessment_scope_fkey
    FOREIGN KEY (assessment_id, organization_id, counterparty_id, methodology_version)
    REFERENCES public.pgt_assessment (id, organization_id, counterparty_id, methodology_version) ON DELETE RESTRICT,
  CONSTRAINT pgt_document_link_activity_scope_fkey
    FOREIGN KEY (assessment_activity_id, organization_id, assessment_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id, assessment_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_document_link_mss_scope_fkey
    FOREIGN KEY (mss_file_id, organization_id, counterparty_id, methodology_version)
    REFERENCES public.pgt_mss_file (id, organization_id, counterparty_id, methodology_version) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX pgt_document_link_active_activity_key
  ON public.pgt_document_link (assessment_id, assessment_activity_id, requirement_id, document_id)
  WHERE unlinked_at IS NULL AND assessment_activity_id IS NOT NULL;
CREATE UNIQUE INDEX pgt_document_link_active_mss_key
  ON public.pgt_document_link (assessment_id, mss_file_id, requirement_id, document_id)
  WHERE unlinked_at IS NULL AND mss_file_id IS NOT NULL;
CREATE INDEX pgt_document_link_assessment_idx
  ON public.pgt_document_link (assessment_id, organization_id);
CREATE INDEX pgt_document_link_document_idx
  ON public.pgt_document_link (document_id, organization_id);
CREATE INDEX pgt_document_link_activity_idx
  ON public.pgt_document_link (assessment_activity_id, organization_id)
  WHERE assessment_activity_id IS NOT NULL;
CREATE INDEX pgt_document_link_mss_idx
  ON public.pgt_document_link (mss_file_id, organization_id)
  WHERE mss_file_id IS NOT NULL;

CREATE FUNCTION app.pgt_check_document_mutation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
  actor uuid := app.current_user_id();
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'PGT documents cannot be deleted' USING ERRCODE = 'check_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.uploaded_by IS DISTINCT FROM actor
       OR NOT COALESCE(app.membership_can_edit(NEW.organization_id), false) THEN
      RAISE EXCEPTION 'PGT upload requires the signed-in editor' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.scan_status IS DISTINCT FROM 'unscanned' OR NEW.review_status IS DISTINCT FROM 'pending' THEN
      RAISE EXCEPTION 'new PGT documents must be unscanned and pending' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF ROW(NEW.id, NEW.organization_id, NEW.counterparty_id, NEW.original_filename,
         NEW.media_type, NEW.size_bytes, NEW.sha256, NEW.storage_key, NEW.category,
         NEW.issue_date, NEW.expiry_date, NEW.period_start, NEW.period_end,
         NEW.uploaded_by, NEW.uploaded_at, NEW.version, NEW.supersedes_id)
     IS DISTINCT FROM
     ROW(OLD.id, OLD.organization_id, OLD.counterparty_id, OLD.original_filename,
         OLD.media_type, OLD.size_bytes, OLD.sha256, OLD.storage_key, OLD.category,
         OLD.issue_date, OLD.expiry_date, OLD.period_start, OLD.period_end,
         OLD.uploaded_by, OLD.uploaded_at, OLD.version, OLD.supersedes_id) THEN
    RAISE EXCEPTION 'PGT document identity, metadata and upload provenance are immutable'
      USING ERRCODE = 'check_violation';
  END IF;

  IF ROW(NEW.review_status, NEW.reviewed_by, NEW.reviewed_at, NEW.review_note)
     IS NOT DISTINCT FROM ROW(OLD.review_status, OLD.reviewed_by, OLD.reviewed_at, OLD.review_note) THEN
    IF NEW.scan_status IS DISTINCT FROM OLD.scan_status THEN
      IF OLD.scan_status <> 'unscanned' OR NEW.scan_status NOT IN ('clean', 'rejected')
         OR OLD.review_status = 'superseded' THEN
        RAISE EXCEPTION 'PGT document scan may only move from unscanned to clean or rejected'
          USING ERRCODE = 'check_violation';
      END IF;
      IF actor IS DISTINCT FROM OLD.uploaded_by
         OR NOT COALESCE(app.membership_can_edit(OLD.organization_id), false) THEN
        RAISE EXCEPTION 'PGT document scan must be recorded by the signed-in uploader'
          USING ERRCODE = 'insufficient_privilege';
      END IF;
    END IF;
    RETURN NEW;
  END IF;

  IF NEW.scan_status IS DISTINCT FROM OLD.scan_status OR OLD.review_status = 'superseded' THEN
    RAISE EXCEPTION 'cannot change scan state and review together or modify a superseded PGT review'
      USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.review_status = 'superseded' THEN
    -- Only a real successor may cause this transition. Its AFTER INSERT
    -- trigger updates the previous row atomically with the replacement.
    IF ROW(NEW.reviewed_by, NEW.reviewed_at, NEW.review_note)
       IS DISTINCT FROM ROW(OLD.reviewed_by, OLD.reviewed_at, OLD.review_note)
       OR NOT EXISTS (
         SELECT 1 FROM public.pgt_document AS successor
         WHERE successor.supersedes_id = OLD.id
           AND successor.organization_id = OLD.organization_id
           AND successor.counterparty_id = OLD.counterparty_id
           AND successor.uploaded_by = actor
           AND successor.version - 1 = OLD.version
       )
       OR NOT COALESCE(app.membership_can_edit(OLD.organization_id), false) THEN
      RAISE EXCEPTION 'PGT document supersession requires an actual replacement and preserves prior review'
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF OLD.review_status <> 'pending' OR NEW.review_status NOT IN ('reviewed', 'rejected')
     OR OLD.scan_status <> 'clean' THEN
    RAISE EXCEPTION 'PGT review requires a clean document with pending review' USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.reviewed_by IS DISTINCT FROM actor OR actor IS NOT DISTINCT FROM OLD.uploaded_by
     OR NOT COALESCE(app.membership_can_approve(OLD.organization_id), false) THEN
    RAISE EXCEPTION 'PGT review requires a separate signed-in approver' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION app.pgt_supersede_document_after_insert()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
  -- The unique supersedes_id disallows branches; this scoped update acquires
  -- the prior row lock and serializes replacement with scan and review.
  UPDATE public.pgt_document SET review_status = 'superseded'
  WHERE id = NEW.supersedes_id AND organization_id = NEW.organization_id
    AND counterparty_id = NEW.counterparty_id AND version = NEW.version - 1
    AND review_status <> 'superseded';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'PGT replacement must increment the current document version by one'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END;
$$;

CREATE FUNCTION app.pgt_check_document_link_mutation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
  actor uuid := app.current_user_id();
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'PGT document links cannot be deleted; unlink instead' USING ERRCODE = 'check_violation';
  END IF;
  IF NOT COALESCE(app.membership_can_edit(NEW.organization_id), false) THEN
    RAISE EXCEPTION 'PGT document links require a signed-in editor' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.linked_by IS DISTINCT FROM actor THEN
      RAISE EXCEPTION 'PGT documents must be linked by the signed-in editor' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.unlinked_by IS NOT NULL OR NEW.unlinked_at IS NOT NULL THEN
      RAISE EXCEPTION 'new PGT document links cannot already be unlinked' USING ERRCODE = 'check_violation';
    END IF;
    SELECT a.methodology_version INTO NEW.methodology_version
    FROM public.pgt_assessment AS a
    WHERE a.id = NEW.assessment_id AND a.organization_id = NEW.organization_id
      AND a.counterparty_id = NEW.counterparty_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'PGT link must target an assessment for the same organization and counterparty'
        USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF ROW(NEW.id, NEW.organization_id, NEW.counterparty_id, NEW.assessment_id, NEW.assessment_activity_id,
         NEW.mss_file_id, NEW.methodology_version, NEW.requirement_id, NEW.document_id, NEW.linked_by, NEW.linked_at)
     IS DISTINCT FROM
     ROW(OLD.id, OLD.organization_id, OLD.counterparty_id, OLD.assessment_id, OLD.assessment_activity_id,
         OLD.mss_file_id, OLD.methodology_version, OLD.requirement_id, OLD.document_id, OLD.linked_by, OLD.linked_at) THEN
    RAISE EXCEPTION 'PGT document link target and provenance are immutable' USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.unlinked_at IS NOT NULL OR NEW.unlinked_at IS NULL THEN
    RAISE EXCEPTION 'PGT document links may only be soft-unlinked once' USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.unlinked_by IS DISTINCT FROM actor THEN
    RAISE EXCEPTION 'PGT documents must be unlinked by the signed-in editor' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER pgt_document_guard
  BEFORE INSERT OR UPDATE OR DELETE ON public.pgt_document
  FOR EACH ROW EXECUTE FUNCTION app.pgt_check_document_mutation();
CREATE TRIGGER pgt_document_supersede_prior
  AFTER INSERT ON public.pgt_document
  FOR EACH ROW WHEN (NEW.supersedes_id IS NOT NULL)
  EXECUTE FUNCTION app.pgt_supersede_document_after_insert();
CREATE TRIGGER pgt_document_link_guard
  BEFORE INSERT OR UPDATE OR DELETE ON public.pgt_document_link
  FOR EACH ROW EXECUTE FUNCTION app.pgt_check_document_link_mutation();

REVOKE ALL ON FUNCTION app.pgt_check_document_mutation() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.pgt_supersede_document_after_insert() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.pgt_check_document_link_mutation() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.pgt_check_document_mutation() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.pgt_supersede_document_after_insert() TO rethink_app;
GRANT EXECUTE ON FUNCTION app.pgt_check_document_link_mutation() TO rethink_app;

REVOKE ALL ON TABLE public.pgt_document, public.pgt_document_link FROM PUBLIC, rethink_app;
GRANT SELECT, INSERT ON TABLE public.pgt_document, public.pgt_document_link TO rethink_app;
GRANT UPDATE (scan_status, review_status, reviewed_by, reviewed_at, review_note)
  ON TABLE public.pgt_document TO rethink_app;
GRANT UPDATE (unlinked_by, unlinked_at) ON TABLE public.pgt_document_link TO rethink_app;

ALTER TABLE public.pgt_document ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_document FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_document_link ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_document_link FORCE ROW LEVEL SECURITY;

CREATE POLICY pgt_document_select ON public.pgt_document FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_document_insert ON public.pgt_document FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_document_update ON public.pgt_document FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (
      (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
      OR (SELECT app.membership_can_approve((SELECT app.current_organization_id())))
    )
  )
  WITH CHECK (organization_id = (SELECT app.current_organization_id()));

CREATE POLICY pgt_document_link_select ON public.pgt_document_link FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_document_link_insert ON public.pgt_document_link FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_document_link_update ON public.pgt_document_link FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  )
  WITH CHECK (organization_id = (SELECT app.current_organization_id()));

COMMIT;
