-- FI.1 PCAF binding to an existing financing facility and position snapshot.
-- Prepared for local/disposable databases only. Do not apply to production
-- from this change set. Do not backfill historical app.financed_emissions rows.
--
-- Apply after 0035 (financing register) and preferably 0017 (reporting year).
-- Existing PCAF calculations remain unbound. Snapshot corrections do not
-- rewrite saved calculation inputs or financed-emissions results.
-- PGT assessment binding from 0037 is unchanged.

BEGIN;

ALTER TABLE app.financed_emissions
  ADD COLUMN IF NOT EXISTS financing_facility_id uuid,
  ADD COLUMN IF NOT EXISTS financing_snapshot_id uuid,
  ADD COLUMN IF NOT EXISTS financing_amount_basis text,
  ADD COLUMN IF NOT EXISTS financing_currency text,
  ADD COLUMN IF NOT EXISTS financing_period_start date,
  ADD COLUMN IF NOT EXISTS financing_period_end date,
  ADD COLUMN IF NOT EXISTS financing_outstanding_amount numeric(20, 2);

ALTER TABLE app.financed_emissions
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_binding_pair_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_binding_basis_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_currency_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_period_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_snapshot_same_org_fkey,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_facility_same_org_fkey;

ALTER TABLE app.financed_emissions
  ADD CONSTRAINT financed_emissions_financing_binding_pair_check
    CHECK (
      (financing_snapshot_id IS NULL) = (financing_facility_id IS NULL)
      AND (financing_snapshot_id IS NULL) = (financing_amount_basis IS NULL)
      AND (financing_snapshot_id IS NULL) = (financing_currency IS NULL)
      AND (financing_snapshot_id IS NULL) = (financing_period_start IS NULL)
      AND (financing_snapshot_id IS NULL) = (financing_period_end IS NULL)
      AND (financing_snapshot_id IS NULL) = (financing_outstanding_amount IS NULL)
    ),
  ADD CONSTRAINT financed_emissions_financing_binding_basis_check
    CHECK (
      financing_snapshot_id IS NULL
      OR financing_amount_basis = 'outstanding_financing'
    ),
  ADD CONSTRAINT financed_emissions_financing_currency_check
    CHECK (
      financing_currency IS NULL
      OR financing_currency ~ '^[A-Z]{3}$'
    ),
  ADD CONSTRAINT financed_emissions_financing_period_check
    CHECK (
      financing_period_start IS NULL
      OR financing_period_end IS NULL
      OR financing_period_end >= financing_period_start
    ),
  ADD CONSTRAINT financed_emissions_financing_facility_same_org_fkey
    FOREIGN KEY (financing_facility_id, organization_id)
    REFERENCES public.financing_facility (id, organization_id)
    ON DELETE RESTRICT,
  ADD CONSTRAINT financed_emissions_financing_snapshot_same_org_fkey
    FOREIGN KEY (financing_snapshot_id, organization_id)
    REFERENCES public.financing_position_snapshot (id, organization_id)
    ON DELETE RESTRICT;

CREATE INDEX IF NOT EXISTS financed_emissions_financing_snapshot_idx
  ON app.financed_emissions (financing_snapshot_id, organization_id)
  WHERE financing_snapshot_id IS NOT NULL;

COMMENT ON COLUMN app.financed_emissions.financing_snapshot_id IS
  'Optional FI.1 binding to an immutable financing position. Saved inputs keep the outstanding amount used by the calculation; later snapshot corrections do not rewrite this row.';
COMMENT ON COLUMN app.financed_emissions.financing_outstanding_amount IS
  'Outstanding amount frozen from the bound snapshot at save time. Historical unbound rows stay NULL.';

CREATE OR REPLACE FUNCTION app.pcaf_formula_supports_financing_binding(p_formula_id text, p_calc_kind text)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
AS $$
  SELECT
    lower(coalesce(p_calc_kind, '')) = 'finance'
    AND lower(coalesce(p_formula_id, '')) <> 'aggregate'
    AND lower(coalesce(p_formula_id, '')) NOT LIKE '%facilitated%'
    AND lower(coalesce(p_formula_id, '')) NOT LIKE 'uop%'
    AND position('use-of-proceeds' IN lower(coalesce(p_formula_id, ''))) = 0
    AND lower(coalesce(p_formula_id, '')) NOT LIKE 'ssp%'
    AND position('securit' IN lower(coalesce(p_formula_id, ''))) = 0
    AND position('structured-product' IN lower(coalesce(p_formula_id, ''))) = 0
    AND (
      lower(coalesce(p_formula_id, '')) IN (
        'corporate-bond',
        'business-loan',
        'project-finance',
        'mortgage',
        'sovereign-debt',
        'motor-vehicle-loan',
        'commercial-real-estate'
      )
      OR lower(coalesce(p_formula_id, '')) LIKE '%corporate-bond%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%business-loan%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%listed-equity%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%unlisted-equity%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%project-finance%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%mortgage%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%sovereign-debt%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%motor-vehicle%'
      OR lower(coalesce(p_formula_id, '')) LIKE '%commercial-real-estate%'
    );
$$;

CREATE OR REPLACE FUNCTION app.pcaf_check_financing_snapshot_binding()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, app
AS $$
DECLARE
  snap public.financing_position_snapshot%ROWTYPE;
  selecting_snapshot boolean := true;
  instance_id text;
  year_text text;
  frozen numeric;
BEGIN
  IF NEW.financing_snapshot_id IS NULL AND NEW.financing_facility_id IS NULL THEN
    RETURN NEW;
  END IF;

  IF NEW.financing_snapshot_id IS NULL OR NEW.financing_facility_id IS NULL THEN
    RAISE EXCEPTION 'PCAF financing binding requires both facility and snapshot'
      USING ERRCODE = 'check_violation';
  END IF;

  IF NOT app.pcaf_formula_supports_financing_binding(NEW.formula_id, NEW.calc_kind) THEN
    RAISE EXCEPTION 'this PCAF calculation cannot bind a financing facility'
      USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.counterparty_id IS NULL THEN
    RAISE EXCEPTION 'PCAF financing binding requires a counterparty'
      USING ERRCODE = 'check_violation';
  END IF;

  instance_id := NULLIF(btrim(COALESCE(NEW.inputs->>'financing_instance_id', '')), '');
  IF instance_id IS NULL THEN
    RAISE EXCEPTION 'PCAF financing binding requires financing_instance_id'
      USING ERRCODE = 'check_violation';
  END IF;

  year_text := NULLIF(btrim(COALESCE(NEW.inputs->>'reporting_year', '')), '');
  IF year_text IS NULL OR year_text !~ '^[0-9]{4}$' THEN
    RAISE EXCEPTION 'PCAF financing binding requires a four-digit reporting year'
      USING ERRCODE = 'check_violation';
  END IF;

  IF TG_OP = 'UPDATE' THEN
    IF ROW(
         NEW.financing_snapshot_id, NEW.financing_facility_id, NEW.organization_id,
         NEW.counterparty_id, NEW.formula_id, NEW.calc_kind,
         NEW.financing_amount_basis, NEW.financing_currency,
         NEW.financing_period_start, NEW.financing_period_end,
         NEW.financing_outstanding_amount, NEW.inputs
       ) IS NOT DISTINCT FROM
       ROW(
         OLD.financing_snapshot_id, OLD.financing_facility_id, OLD.organization_id,
         OLD.counterparty_id, OLD.formula_id, OLD.calc_kind,
         OLD.financing_amount_basis, OLD.financing_currency,
         OLD.financing_period_start, OLD.financing_period_end,
         OLD.financing_outstanding_amount, OLD.inputs
       ) THEN
      RETURN NEW;
    END IF;
    selecting_snapshot := NEW.financing_snapshot_id IS DISTINCT FROM OLD.financing_snapshot_id;
  END IF;

  SELECT s.* INTO snap
  FROM public.financing_position_snapshot s
  JOIN public.financing_facility f
    ON f.id = s.facility_id AND f.organization_id = s.organization_id
  WHERE s.id = NEW.financing_snapshot_id
    AND s.organization_id = NEW.organization_id
    AND s.facility_id = NEW.financing_facility_id
    AND f.counterparty_id = NEW.counterparty_id
    AND f.instance_key = instance_id
    AND s.reporting_year = year_text::integer
    AND s.period_start = NEW.financing_period_start
    AND s.period_end = NEW.financing_period_end
    AND s.currency = NEW.financing_currency
    AND f.currency = NEW.financing_currency;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'financing snapshot must match the PCAF organization, facility, counterparty, instance, year, period and currency'
      USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.financing_amount_basis IS DISTINCT FROM 'outstanding_financing' THEN
    RAISE EXCEPTION 'PCAF financing binding uses outstanding financing only'
      USING ERRCODE = 'check_violation';
  END IF;

  BEGIN
    frozen := NULLIF(btrim(COALESCE(NEW.inputs->>'outstanding_amount', '')), '')::numeric;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'PCAF outstanding amount must match the bound financing snapshot'
      USING ERRCODE = 'check_violation';
  END;

  IF snap.outstanding_amount IS NULL
     OR frozen IS NULL
     OR NEW.financing_outstanding_amount IS NULL
     OR frozen <> snap.outstanding_amount
     OR NEW.financing_outstanding_amount <> snap.outstanding_amount THEN
    RAISE EXCEPTION 'PCAF outstanding amount must match the bound financing snapshot'
      USING ERRCODE = 'check_violation';
  END IF;

  IF selecting_snapshot THEN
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

  RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION app.pcaf_formula_supports_financing_binding(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.pcaf_check_financing_snapshot_binding() FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_app') THEN
    GRANT EXECUTE ON FUNCTION app.pcaf_formula_supports_financing_binding(text, text) TO rethink_app;
    GRANT EXECUTE ON FUNCTION app.pcaf_check_financing_snapshot_binding() TO rethink_app;
  END IF;
END $$;

DROP TRIGGER IF EXISTS financed_emissions_financing_snapshot_binding ON app.financed_emissions;
CREATE TRIGGER financed_emissions_financing_snapshot_binding
  BEFORE INSERT OR UPDATE OF
    financing_snapshot_id, financing_facility_id, financing_amount_basis,
    financing_currency, financing_period_start, financing_period_end,
    financing_outstanding_amount, organization_id, counterparty_id,
    formula_id, calc_kind, inputs
  ON app.financed_emissions
  FOR EACH ROW EXECUTE FUNCTION app.pcaf_check_financing_snapshot_binding();

-- public.financed_emissions is SELECT * expanded at CREATE time.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.views
    WHERE table_schema = 'public' AND table_name = 'financed_emissions'
  ) THEN
    EXECUTE 'CREATE OR REPLACE VIEW public.financed_emissions AS SELECT * FROM app.financed_emissions';
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
      GRANT SELECT ON public.financed_emissions TO app_user;
    END IF;
  END IF;
END $$;

COMMIT;
