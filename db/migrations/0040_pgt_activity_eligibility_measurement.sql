-- PGT.5C.1 activity eligibility + measurement context (isolated local pilot only).
-- Apply only to 127.0.0.1:55434/pgt_local. Do not apply to shared/production databases.
BEGIN;

CREATE TABLE public.pgt_activity_eligibility (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  assessment_id uuid NOT NULL,
  assessment_activity_id uuid NOT NULL,
  activity_description text NOT NULL DEFAULT '',
  technology_project_type text NOT NULL DEFAULT '',
  financed_purpose text NOT NULL DEFAULT '',
  applicable_scope text NOT NULL DEFAULT '',
  activity_description_confirmed boolean NOT NULL DEFAULT false,
  technology_matches_card boolean NOT NULL DEFAULT false,
  financed_purpose_in_scope boolean NOT NULL DEFAULT false,
  applicable_scope_confirmed boolean NOT NULL DEFAULT false,
  evidence_document_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  reviewer_confirmed boolean NOT NULL DEFAULT false,
  reviewer_note text,
  updated_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_activity_eligibility_scope_key UNIQUE (assessment_activity_id, organization_id),
  CONSTRAINT pgt_activity_eligibility_assessment_scope_fkey
    FOREIGN KEY (assessment_id, organization_id)
    REFERENCES public.pgt_assessment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_activity_eligibility_activity_scope_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_activity_eligibility_evidence_check CHECK (jsonb_typeof(evidence_document_ids) = 'array')
);

CREATE INDEX pgt_activity_eligibility_assessment_idx
  ON public.pgt_activity_eligibility (assessment_id, organization_id);

CREATE TABLE public.pgt_activity_measurement (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  assessment_id uuid NOT NULL,
  assessment_activity_id uuid NOT NULL,
  requirement_id text NOT NULL,
  measured_value numeric(24, 8),
  unit text,
  metric text,
  measurement_boundary text,
  reporting_period_start date,
  reporting_period_end date,
  reporting_period_matched boolean NOT NULL DEFAULT false,
  context_confirmed boolean NOT NULL DEFAULT false,
  uses_pcaf_attributed_emissions boolean NOT NULL DEFAULT false,
  evidence_document_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  reviewer_confirmed boolean NOT NULL DEFAULT false,
  reviewer_note text,
  updated_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pgt_activity_measurement_scope_key UNIQUE (assessment_activity_id, requirement_id, organization_id),
  CONSTRAINT pgt_activity_measurement_assessment_scope_fkey
    FOREIGN KEY (assessment_id, organization_id)
    REFERENCES public.pgt_assessment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_activity_measurement_activity_scope_fkey
    FOREIGN KEY (assessment_activity_id, organization_id)
    REFERENCES public.pgt_assessment_activity (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT pgt_activity_measurement_requirement_check CHECK (btrim(requirement_id) <> ''),
  CONSTRAINT pgt_activity_measurement_period_check CHECK (
    (reporting_period_start IS NULL) = (reporting_period_end IS NULL)
    AND reporting_period_end >= reporting_period_start
  ),
  CONSTRAINT pgt_activity_measurement_evidence_check CHECK (jsonb_typeof(evidence_document_ids) = 'array'),
  CONSTRAINT pgt_activity_measurement_pcaf_check CHECK (uses_pcaf_attributed_emissions = false)
);

CREATE INDEX pgt_activity_measurement_assessment_idx
  ON public.pgt_activity_measurement (assessment_id, organization_id);

ALTER TABLE public.pgt_activity_eligibility ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_activity_eligibility FORCE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_activity_measurement ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pgt_activity_measurement FORCE ROW LEVEL SECURITY;

CREATE POLICY pgt_activity_eligibility_tenant ON public.pgt_activity_eligibility
  FOR ALL TO rethink_app
  USING (organization_id = (SELECT app.current_organization_id()))
  WITH CHECK (organization_id = (SELECT app.current_organization_id()));

CREATE POLICY pgt_activity_measurement_tenant ON public.pgt_activity_measurement
  FOR ALL TO rethink_app
  USING (organization_id = (SELECT app.current_organization_id()))
  WITH CHECK (organization_id = (SELECT app.current_organization_id()));

GRANT SELECT, INSERT, UPDATE, DELETE ON public.pgt_activity_eligibility TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.pgt_activity_measurement TO rethink_app;

COMMIT;
