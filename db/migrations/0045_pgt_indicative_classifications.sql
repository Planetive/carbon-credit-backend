-- Indicative questionnaire evaluations are isolated from formal proposals and approvals.
-- Review the additive table impact before applying outside local/test environments.
BEGIN;

CREATE TABLE public.pgt_classification_indicative (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  assessment_id uuid NOT NULL,
  assessment_activity_id uuid NOT NULL,
  revision_id uuid NOT NULL,
  activity_code text NOT NULL,
  proposed_outcome text NOT NULL,
  snapshot jsonb NOT NULL,
  prepared_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  reportable boolean NOT NULL DEFAULT false CHECK (reportable = false),
  official boolean NOT NULL DEFAULT false CHECK (official = false),
  CONSTRAINT pgt_classification_indicative_scope_key UNIQUE (id, organization_id),
  CONSTRAINT pgt_classification_indicative_assessment_scope_fkey
    FOREIGN KEY (assessment_id, organization_id)
    REFERENCES public.pgt_assessment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_classification_indicative_activity_scope_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_classification_indicative_revision_scope_fkey
    FOREIGN KEY (revision_id, organization_id)
    REFERENCES public.pgt_revision (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_classification_indicative_outcome_check CHECK (
    proposed_outcome IN (
      'green_aligned', 'amber_aligned', 'not_aligned', 'not_eligible',
      'undetermined', 'methodology_blocked', 'unsupported_activity'
    )
  )
);

CREATE INDEX pgt_classification_indicative_activity_idx
  ON public.pgt_classification_indicative
  (organization_id, assessment_id, assessment_activity_id, created_at DESC, id);
CREATE INDEX pgt_classification_indicative_revision_idx
  ON public.pgt_classification_indicative (organization_id, revision_id);

GRANT SELECT, INSERT ON TABLE public.pgt_classification_indicative TO rethink_app;
ALTER TABLE public.pgt_classification_indicative ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_classification_indicative FORCE ROW LEVEL SECURITY;

CREATE POLICY pgt_classification_indicative_select ON public.pgt_classification_indicative
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );
CREATE POLICY pgt_classification_indicative_insert ON public.pgt_classification_indicative
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

COMMIT;
