-- FI.3 explicit legacy exposure to financing facility confirmation.
-- Prepared for local/disposable databases only. Do not apply to production
-- from this change set. Does not create facilities, rewrite exposures,
-- or migrate historical PCAF calculations.
--
-- A relationship is stored only after a user confirms it. Matching by
-- counterparty name or financing amount is not performed.

BEGIN;

CREATE TABLE IF NOT EXISTS public.exposure_facility_reconciliation (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  exposure_id uuid NOT NULL REFERENCES public.exposures (id) ON DELETE RESTRICT,
  financing_facility_id uuid NOT NULL,
  counterparty_id uuid NOT NULL,
  confirmed_by uuid NOT NULL,
  confirmed_at timestamptz NOT NULL DEFAULT now(),
  note text,
  CONSTRAINT exposure_facility_reconciliation_exposure_org_uidx UNIQUE (organization_id, exposure_id),
  CONSTRAINT exposure_facility_reconciliation_facility_fk
    FOREIGN KEY (financing_facility_id, organization_id)
    REFERENCES public.financing_facility (id, organization_id)
    ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS exposure_facility_reconciliation_facility_idx
  ON public.exposure_facility_reconciliation (organization_id, financing_facility_id);

REVOKE ALL ON TABLE public.exposure_facility_reconciliation FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.exposure_facility_reconciliation TO rethink_app;

ALTER TABLE public.exposure_facility_reconciliation ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.exposure_facility_reconciliation FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS exposure_reconciliation_select ON public.exposure_facility_reconciliation;
DROP POLICY IF EXISTS exposure_reconciliation_insert ON public.exposure_facility_reconciliation;
DROP POLICY IF EXISTS exposure_reconciliation_update ON public.exposure_facility_reconciliation;
DROP POLICY IF EXISTS exposure_reconciliation_delete ON public.exposure_facility_reconciliation;

CREATE POLICY exposure_reconciliation_select ON public.exposure_facility_reconciliation
  FOR SELECT TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.is_active_member((SELECT app.current_organization_id())))
  );

CREATE POLICY exposure_reconciliation_insert ON public.exposure_facility_reconciliation
  FOR INSERT TO rethink_app
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

CREATE POLICY exposure_reconciliation_update ON public.exposure_facility_reconciliation
  FOR UPDATE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  )
  WITH CHECK (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

CREATE POLICY exposure_reconciliation_delete ON public.exposure_facility_reconciliation
  FOR DELETE TO rethink_app
  USING (
    organization_id = (SELECT app.current_organization_id())
    AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))
  );

COMMIT;
