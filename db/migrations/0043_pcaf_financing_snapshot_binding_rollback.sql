-- Roll back FI.1 PCAF financing binding columns.
-- Saved calculation inputs, results and financed-emissions totals are preserved.
-- Binding references are removed; they are not reconstructed from JSON.
-- Historical unbound rows are unchanged. PGT 0037 binding is not modified.

BEGIN;

DROP TRIGGER IF EXISTS financed_emissions_financing_snapshot_binding ON app.financed_emissions;
DROP FUNCTION IF EXISTS app.pcaf_check_financing_snapshot_binding();
DROP FUNCTION IF EXISTS app.pcaf_formula_supports_financing_binding(text, text);
DROP INDEX IF EXISTS app.financed_emissions_financing_snapshot_idx;

ALTER TABLE app.financed_emissions
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_snapshot_same_org_fkey,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_facility_same_org_fkey,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_period_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_currency_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_binding_basis_check,
  DROP CONSTRAINT IF EXISTS financed_emissions_financing_binding_pair_check,
  DROP COLUMN IF EXISTS financing_outstanding_amount,
  DROP COLUMN IF EXISTS financing_period_end,
  DROP COLUMN IF EXISTS financing_period_start,
  DROP COLUMN IF EXISTS financing_currency,
  DROP COLUMN IF EXISTS financing_amount_basis,
  DROP COLUMN IF EXISTS financing_snapshot_id,
  DROP COLUMN IF EXISTS financing_facility_id;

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
