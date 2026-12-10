-- F.2A industrial equipment and meter register.
-- Prepared for disposable local PostgreSQL. Does not grant modules,
-- does not write emission activities, and does not store quantities.
-- Apply after 0028_calculator_preferences.sql.

ALTER TABLE public.user_organizations ADD COLUMN IF NOT EXISTS permissions jsonb;

CREATE OR REPLACE FUNCTION app.membership_can_edit(p_org uuid)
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
        WHEN uo.permissions ? 'can_edit_activities'
          THEN COALESCE((uo.permissions ->> 'can_edit_activities')::boolean, false)
        ELSE lower(uo.role) IN ('editor', 'user')
      END
  )
$$;

REVOKE ALL ON FUNCTION app.membership_can_edit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.membership_can_edit(uuid) TO rethink_app;

CREATE TABLE IF NOT EXISTS public.industrial_equipment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  code text NOT NULL,
  name text NOT NULL,
  category text NOT NULL,
  equipment_type text NOT NULL,
  operating_status text NOT NULL,
  source_reference text,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_equipment_code_check CHECK (char_length(btrim(code)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_equipment_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
  CONSTRAINT industrial_equipment_category_check CHECK (
    category IN ('boiler', 'gas_turbine', 'generator', 'reactor', 'crystallizer', 'other')
  ),
  CONSTRAINT industrial_equipment_type_check CHECK (char_length(btrim(equipment_type)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_equipment_status_check CHECK (
    operating_status IN ('operating', 'standby', 'offline', 'retired', 'unknown')
  ),
  CONSTRAINT industrial_equipment_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_equipment_id_organization_key
  ON public.industrial_equipment (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_equipment_facility_code_key
  ON public.industrial_equipment (organization_id, facility_id, code);

CREATE INDEX IF NOT EXISTS industrial_equipment_facility_idx
  ON public.industrial_equipment (organization_id, facility_id);

CREATE TABLE IF NOT EXISTS public.industrial_equipment_status (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  equipment_id uuid NOT NULL,
  operating_status text NOT NULL,
  effective_on date NOT NULL,
  source_reference text,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_equipment_status_value_check CHECK (
    operating_status IN ('operating', 'standby', 'offline', 'retired', 'unknown')
  ),
  CONSTRAINT industrial_equipment_status_same_org_fkey
    FOREIGN KEY (equipment_id, organization_id)
    REFERENCES public.industrial_equipment (id, organization_id)
    ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_equipment_status_equipment_idx
  ON public.industrial_equipment_status (equipment_id, effective_on, created_at);

CREATE TABLE IF NOT EXISTS public.industrial_meters (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  equipment_id uuid,
  source_key text NOT NULL,
  name text NOT NULL,
  medium text NOT NULL,
  measurement_type text NOT NULL,
  unit text NOT NULL,
  transmitter_state text NOT NULL,
  source_reference text,
  calibration_on date,
  calibration_note text,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_meters_source_key_check CHECK (char_length(btrim(source_key)) BETWEEN 1 AND 120),
  CONSTRAINT industrial_meters_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
  CONSTRAINT industrial_meters_medium_check CHECK (
    medium IN (
      'gas', 'steam', 'electricity', 'liquid', 'concentration',
      'level', 'flow', 'temperature', 'power', 'other'
    )
  ),
  CONSTRAINT industrial_meters_measurement_check CHECK (
    measurement_type IN (
      'interval_quantity', 'cumulative_register', 'concentration',
      'level', 'flow', 'temperature', 'power', 'status', 'other'
    )
  ),
  CONSTRAINT industrial_meters_unit_check CHECK (char_length(btrim(unit)) BETWEEN 1 AND 40),
  CONSTRAINT industrial_meters_transmitter_check CHECK (transmitter_state IN ('installed', 'unknown')),
  CONSTRAINT industrial_meters_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT industrial_meters_equipment_same_org_fkey
    FOREIGN KEY (equipment_id, organization_id)
    REFERENCES public.industrial_equipment (id, organization_id)
    ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_meters_id_organization_key
  ON public.industrial_meters (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_meters_source_key_key
  ON public.industrial_meters (organization_id, source_key);

CREATE INDEX IF NOT EXISTS industrial_meters_facility_idx
  ON public.industrial_meters (organization_id, facility_id);

CREATE INDEX IF NOT EXISTS industrial_meters_equipment_idx
  ON public.industrial_meters (organization_id, equipment_id);

CREATE TABLE IF NOT EXISTS public.industrial_process_streams (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  equipment_id uuid,
  meter_id uuid,
  stream_role text NOT NULL,
  transmitter_state text NOT NULL,
  source_reference text,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_process_streams_role_check CHECK (char_length(btrim(stream_role)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_process_streams_transmitter_check CHECK (
    transmitter_state IN ('installed', 'absent', 'unknown')
  ),
  CONSTRAINT industrial_process_streams_absent_has_no_meter CHECK (
    transmitter_state <> 'absent' OR meter_id IS NULL
  ),
  CONSTRAINT industrial_process_streams_installed_has_meter CHECK (
    transmitter_state <> 'installed' OR meter_id IS NOT NULL
  ),
  CONSTRAINT industrial_process_streams_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT industrial_process_streams_equipment_same_org_fkey
    FOREIGN KEY (equipment_id, organization_id)
    REFERENCES public.industrial_equipment (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT industrial_process_streams_meter_same_org_fkey
    FOREIGN KEY (meter_id, organization_id)
    REFERENCES public.industrial_meters (id, organization_id)
    ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_process_streams_facility_idx
  ON public.industrial_process_streams (organization_id, facility_id);

CREATE OR REPLACE FUNCTION app.reject_industrial_delete()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'industrial register rows are retained';
END;
$$;

DROP TRIGGER IF EXISTS industrial_equipment_no_delete ON public.industrial_equipment;
CREATE TRIGGER industrial_equipment_no_delete
  BEFORE DELETE ON public.industrial_equipment
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_equipment_status_no_delete ON public.industrial_equipment_status;
CREATE TRIGGER industrial_equipment_status_no_delete
  BEFORE DELETE ON public.industrial_equipment_status
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_meters_no_delete ON public.industrial_meters;
CREATE TRIGGER industrial_meters_no_delete
  BEFORE DELETE ON public.industrial_meters
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_process_streams_no_delete ON public.industrial_process_streams;
CREATE TRIGGER industrial_process_streams_no_delete
  BEFORE DELETE ON public.industrial_process_streams
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

REVOKE ALL ON TABLE public.industrial_equipment FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_equipment_status FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_meters FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_process_streams FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_equipment TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_equipment_status TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_meters TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_process_streams TO rethink_app;

ALTER TABLE public.industrial_equipment ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_equipment FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_equipment_status ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_equipment_status FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_meters ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_meters FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_process_streams ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_process_streams FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'industrial_equipment',
      'industrial_equipment_status',
      'industrial_meters',
      'industrial_process_streams'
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
