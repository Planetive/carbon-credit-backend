-- F.2C fuel and electricity operational records.
-- Prepared for disposable local PostgreSQL. Does not grant modules,
-- does not write emission activities, and does not convert units.
-- Apply after 0030_industrial_production_materials.sql.

ALTER TABLE public.industrial_operational_notes
  DROP CONSTRAINT IF EXISTS industrial_operational_notes_kind_check;

ALTER TABLE public.industrial_operational_notes
  ADD CONSTRAINT industrial_operational_notes_kind_check CHECK (
    subject_kind IN (
      'production', 'material_movement',
      'fuel', 'electricity', 'meter_reading', 'operating'
    )
  );

CREATE TABLE IF NOT EXISTS public.industrial_fuel_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  equipment_id uuid,
  meter_id uuid,
  period_start date NOT NULL,
  period_end date NOT NULL,
  source_series text NOT NULL,
  fuel_code text NOT NULL,
  fuel_name text NOT NULL,
  fuel_family text NOT NULL,
  record_class text NOT NULL,
  volume_state text NOT NULL,
  volume_quantity numeric,
  volume_unit text,
  mass_state text NOT NULL,
  mass_quantity numeric,
  mass_unit text,
  calorific_state text NOT NULL,
  calorific_quantity numeric,
  calorific_unit text,
  energy_basis text NOT NULL,
  energy_state text NOT NULL,
  energy_quantity numeric,
  energy_unit text,
  source_reference text,
  remark text,
  quality_status text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_fuel_records_period_check CHECK (period_end >= period_start),
  CONSTRAINT industrial_fuel_records_series_check CHECK (char_length(btrim(source_series)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_fuel_records_code_check CHECK (char_length(btrim(fuel_code)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_fuel_records_name_check CHECK (char_length(btrim(fuel_name)) BETWEEN 1 AND 200),
  CONSTRAINT industrial_fuel_records_family_check CHECK (fuel_family IN ('natural_gas', 'diesel', 'other')),
  CONSTRAINT industrial_fuel_records_class_check CHECK (record_class IN ('consumption', 'purchase', 'stock_issued')),
  CONSTRAINT industrial_fuel_records_basis_check CHECK (energy_basis IN ('hhv_gcv', 'ncv', 'unknown')),
  CONSTRAINT industrial_fuel_records_quality_check CHECK (
    quality_status IN ('as_reported', 'suspected_duplicate', 'pending_review', 'accepted')
  ),
  CONSTRAINT industrial_fuel_records_volume_check CHECK (
    (
      volume_state = 'reported' AND volume_quantity IS NOT NULL AND volume_quantity >= 0
      AND volume_unit IS NOT NULL AND char_length(btrim(volume_unit)) BETWEEN 1 AND 40
    ) OR (
      volume_state = 'explicit_zero' AND volume_quantity = 0
      AND volume_unit IS NOT NULL AND char_length(btrim(volume_unit)) BETWEEN 1 AND 40
    ) OR (
      volume_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND volume_quantity IS NULL
    )
  ),
  CONSTRAINT industrial_fuel_records_mass_check CHECK (
    (
      mass_state = 'reported' AND mass_quantity IS NOT NULL AND mass_quantity >= 0
      AND mass_unit IS NOT NULL AND char_length(btrim(mass_unit)) BETWEEN 1 AND 40
    ) OR (
      mass_state = 'explicit_zero' AND mass_quantity = 0
      AND mass_unit IS NOT NULL AND char_length(btrim(mass_unit)) BETWEEN 1 AND 40
    ) OR (
      mass_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND mass_quantity IS NULL
    )
  ),
  CONSTRAINT industrial_fuel_records_calorific_check CHECK (
    (
      calorific_state = 'reported' AND calorific_quantity IS NOT NULL AND calorific_quantity >= 0
      AND calorific_unit IS NOT NULL AND char_length(btrim(calorific_unit)) BETWEEN 1 AND 40
    ) OR (
      calorific_state = 'explicit_zero' AND calorific_quantity = 0
      AND calorific_unit IS NOT NULL AND char_length(btrim(calorific_unit)) BETWEEN 1 AND 40
    ) OR (
      calorific_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND calorific_quantity IS NULL
    )
  ),
  CONSTRAINT industrial_fuel_records_energy_check CHECK (
    (
      energy_state = 'reported' AND energy_quantity IS NOT NULL AND energy_quantity >= 0
      AND energy_unit IS NOT NULL AND char_length(btrim(energy_unit)) BETWEEN 1 AND 40
    ) OR (
      energy_state = 'explicit_zero' AND energy_quantity = 0
      AND energy_unit IS NOT NULL AND char_length(btrim(energy_unit)) BETWEEN 1 AND 40
    ) OR (
      energy_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND energy_quantity IS NULL
    )
  ),
  CONSTRAINT industrial_fuel_records_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_fuel_records_equipment_same_org_fkey
    FOREIGN KEY (equipment_id, organization_id)
    REFERENCES public.industrial_equipment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_fuel_records_meter_same_org_fkey
    FOREIGN KEY (meter_id, organization_id)
    REFERENCES public.industrial_meters (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_fuel_records_org_idx
  ON public.industrial_fuel_records (organization_id, facility_id, period_start, period_end);

CREATE INDEX IF NOT EXISTS industrial_fuel_records_series_idx
  ON public.industrial_fuel_records (organization_id, facility_id, source_series);

CREATE TABLE IF NOT EXISTS public.industrial_electricity_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  equipment_id uuid,
  meter_id uuid,
  period_start date NOT NULL,
  period_end date NOT NULL,
  source_series text NOT NULL,
  electricity_role text NOT NULL,
  reading_band text NOT NULL,
  supplier text,
  generation_source text,
  quantity_state text NOT NULL,
  quantity numeric,
  unit text,
  source_reference text,
  remark text,
  quality_status text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_electricity_records_period_check CHECK (period_end >= period_start),
  CONSTRAINT industrial_electricity_records_series_check CHECK (char_length(btrim(source_series)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_electricity_records_role_check CHECK (
    electricity_role IN ('purchased', 'onsite_generated', 'export')
  ),
  CONSTRAINT industrial_electricity_records_band_check CHECK (
    reading_band IN ('total', 'on_peak', 'off_peak')
  ),
  CONSTRAINT industrial_electricity_records_quality_check CHECK (
    quality_status IN ('as_reported', 'suspected_duplicate', 'pending_review', 'accepted')
  ),
  CONSTRAINT industrial_electricity_records_quantity_check CHECK (
    (
      quantity_state = 'reported' AND quantity IS NOT NULL AND quantity >= 0
      AND unit IS NOT NULL AND char_length(btrim(unit)) BETWEEN 1 AND 40
    ) OR (
      quantity_state = 'explicit_zero' AND quantity = 0
      AND unit IS NOT NULL AND char_length(btrim(unit)) BETWEEN 1 AND 40
    ) OR (
      quantity_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND quantity IS NULL
    )
  ),
  CONSTRAINT industrial_electricity_records_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_electricity_records_equipment_same_org_fkey
    FOREIGN KEY (equipment_id, organization_id)
    REFERENCES public.industrial_equipment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_electricity_records_meter_same_org_fkey
    FOREIGN KEY (meter_id, organization_id)
    REFERENCES public.industrial_meters (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_electricity_records_org_idx
  ON public.industrial_electricity_records (organization_id, facility_id, period_start, period_end);

CREATE TABLE IF NOT EXISTS public.industrial_meter_readings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  meter_id uuid NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  read_on date NOT NULL,
  source_series text NOT NULL,
  reading_band text NOT NULL,
  quantity_state text NOT NULL,
  quantity numeric,
  unit text,
  source_reference text,
  remark text,
  quality_status text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_meter_readings_period_check CHECK (period_end >= period_start),
  CONSTRAINT industrial_meter_readings_series_check CHECK (char_length(btrim(source_series)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_meter_readings_band_check CHECK (reading_band IN ('total', 'on_peak', 'off_peak')),
  CONSTRAINT industrial_meter_readings_quality_check CHECK (
    quality_status IN ('as_reported', 'suspected_duplicate', 'pending_review', 'accepted')
  ),
  CONSTRAINT industrial_meter_readings_quantity_check CHECK (
    (
      quantity_state = 'reported' AND quantity IS NOT NULL AND quantity >= 0
      AND unit IS NOT NULL AND char_length(btrim(unit)) BETWEEN 1 AND 40
    ) OR (
      quantity_state = 'explicit_zero' AND quantity = 0
      AND unit IS NOT NULL AND char_length(btrim(unit)) BETWEEN 1 AND 40
    ) OR (
      quantity_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND quantity IS NULL
    )
  ),
  CONSTRAINT industrial_meter_readings_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_meter_readings_meter_same_org_fkey
    FOREIGN KEY (meter_id, organization_id)
    REFERENCES public.industrial_meters (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_meter_readings_org_idx
  ON public.industrial_meter_readings (organization_id, meter_id, source_series, reading_band, read_on);

CREATE TABLE IF NOT EXISTS public.industrial_operating_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  equipment_id uuid,
  meter_id uuid,
  period_start date NOT NULL,
  period_end date NOT NULL,
  source_series text NOT NULL,
  record_kind text NOT NULL,
  quantity_state text NOT NULL,
  quantity numeric,
  unit text,
  source_reference text,
  remark text,
  quality_status text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_operating_records_period_check CHECK (period_end >= period_start),
  CONSTRAINT industrial_operating_records_series_check CHECK (char_length(btrim(source_series)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_operating_records_kind_check CHECK (record_kind IN ('steam_generation', 'operating_hours')),
  CONSTRAINT industrial_operating_records_quality_check CHECK (
    quality_status IN ('as_reported', 'suspected_duplicate', 'pending_review', 'accepted')
  ),
  CONSTRAINT industrial_operating_records_quantity_check CHECK (
    (
      quantity_state = 'reported' AND quantity IS NOT NULL AND quantity >= 0
      AND unit IS NOT NULL AND char_length(btrim(unit)) BETWEEN 1 AND 40
    ) OR (
      quantity_state = 'explicit_zero' AND quantity = 0
      AND unit IS NOT NULL AND char_length(btrim(unit)) BETWEEN 1 AND 40
    ) OR (
      quantity_state IN ('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')
      AND quantity IS NULL
    )
  ),
  CONSTRAINT industrial_operating_records_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_operating_records_equipment_same_org_fkey
    FOREIGN KEY (equipment_id, organization_id)
    REFERENCES public.industrial_equipment (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_operating_records_meter_same_org_fkey
    FOREIGN KEY (meter_id, organization_id)
    REFERENCES public.industrial_meters (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_operating_records_org_idx
  ON public.industrial_operating_records (organization_id, facility_id, period_start, period_end);

DROP TRIGGER IF EXISTS industrial_fuel_records_no_delete ON public.industrial_fuel_records;
CREATE TRIGGER industrial_fuel_records_no_delete
  BEFORE DELETE ON public.industrial_fuel_records
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_electricity_records_no_delete ON public.industrial_electricity_records;
CREATE TRIGGER industrial_electricity_records_no_delete
  BEFORE DELETE ON public.industrial_electricity_records
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_meter_readings_no_delete ON public.industrial_meter_readings;
CREATE TRIGGER industrial_meter_readings_no_delete
  BEFORE DELETE ON public.industrial_meter_readings
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_operating_records_no_delete ON public.industrial_operating_records;
CREATE TRIGGER industrial_operating_records_no_delete
  BEFORE DELETE ON public.industrial_operating_records
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

REVOKE ALL ON TABLE public.industrial_fuel_records FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_electricity_records FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_meter_readings FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_operating_records FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_fuel_records TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_electricity_records TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_meter_readings TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_operating_records TO rethink_app;

ALTER TABLE public.industrial_fuel_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_fuel_records FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_electricity_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_electricity_records FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_meter_readings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_meter_readings FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_operating_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_operating_records FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'industrial_fuel_records',
      'industrial_electricity_records',
      'industrial_meter_readings',
      'industrial_operating_records'
    ]) AS table_name
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS industrial_select ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS industrial_insert ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS industrial_update ON public.%I', rec.table_name);
    EXECUTE format('DROP POLICY IF EXISTS industrial_delete ON public.%I', rec.table_name);
    EXECUTE format(
      'CREATE POLICY industrial_select ON public.%I FOR SELECT TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.is_active_member((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
    EXECUTE format(
      'CREATE POLICY industrial_insert ON public.%I FOR INSERT TO rethink_app '
      'WITH CHECK ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.membership_can_edit((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
    EXECUTE format(
      'CREATE POLICY industrial_update ON public.%I FOR UPDATE TO rethink_app '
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
      'CREATE POLICY industrial_delete ON public.%I FOR DELETE TO rethink_app '
      'USING ('
      'organization_id = (SELECT app.current_organization_id()) '
      'AND (SELECT app.is_active_member((SELECT app.current_organization_id())))'
      ')',
      rec.table_name
    );
  END LOOP;
END $$;
