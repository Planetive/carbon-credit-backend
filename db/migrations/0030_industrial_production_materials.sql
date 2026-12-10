-- F.2B industrial production and material register.
-- Prepared for disposable local PostgreSQL. Does not grant modules,
-- does not write emission activities, and does not calculate emissions.
-- Apply after 0029_industrial_register.sql. Reuses app.membership_can_edit
-- and app.reject_industrial_delete from that migration.

CREATE TABLE IF NOT EXISTS public.industrial_products (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  code text NOT NULL,
  name text NOT NULL,
  production_unit text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_products_code_check CHECK (char_length(btrim(code)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_products_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
  CONSTRAINT industrial_products_unit_check CHECK (char_length(btrim(production_unit)) BETWEEN 1 AND 40)
);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_products_id_organization_key
  ON public.industrial_products (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_products_code_key
  ON public.industrial_products (organization_id, code);

CREATE TABLE IF NOT EXISTS public.industrial_materials (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  code text NOT NULL,
  name text NOT NULL,
  category text NOT NULL,
  measurement_unit text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_materials_code_check CHECK (char_length(btrim(code)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_materials_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
  CONSTRAINT industrial_materials_category_check CHECK (
    category IN ('feedstock', 'chemical', 'catalyst', 'packaging', 'other')
  ),
  CONSTRAINT industrial_materials_unit_check CHECK (char_length(btrim(measurement_unit)) BETWEEN 1 AND 40)
);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_materials_id_organization_key
  ON public.industrial_materials (id, organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_materials_code_key
  ON public.industrial_materials (organization_id, code);

CREATE TABLE IF NOT EXISTS public.industrial_production_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  product_id uuid NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  quantity_state text NOT NULL,
  quantity numeric,
  unit text,
  basis text,
  source_reference text,
  remark text,
  quality_status text NOT NULL,
  selected boolean NOT NULL DEFAULT false,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_production_records_period_check CHECK (period_end >= period_start),
  CONSTRAINT industrial_production_records_state_check CHECK (
    quantity_state IN ('reported', 'explicit_zero', 'missing', 'unknown', 'not_applicable')
  ),
  CONSTRAINT industrial_production_records_quantity_check CHECK (
    (
      quantity_state = 'reported'
      AND quantity IS NOT NULL
      AND quantity >= 0
      AND unit IS NOT NULL
      AND char_length(btrim(unit)) BETWEEN 1 AND 40
    )
    OR (
      quantity_state = 'explicit_zero'
      AND quantity = 0
      AND unit IS NOT NULL
      AND char_length(btrim(unit)) BETWEEN 1 AND 40
    )
    OR (
      quantity_state IN ('missing', 'unknown', 'not_applicable')
      AND quantity IS NULL
    )
  ),
  CONSTRAINT industrial_production_records_basis_check CHECK (
    basis IS NULL OR basis IN ('actual', 'estimated', 'unknown')
  ),
  CONSTRAINT industrial_production_records_quality_check CHECK (
    quality_status IN (
      'as_reported', 'missing', 'explicit_zero', 'unknown',
      'no_operation_confirmed', 'token_unresolved'
    )
  ),
  CONSTRAINT industrial_production_records_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT industrial_production_records_product_same_org_fkey
    FOREIGN KEY (product_id, organization_id)
    REFERENCES public.industrial_products (id, organization_id)
    ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_production_records_period_idx
  ON public.industrial_production_records (organization_id, facility_id, period_start, period_end);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_production_selected_key
  ON public.industrial_production_records (organization_id, facility_id, product_id, period_start, period_end)
  WHERE selected;

CREATE TABLE IF NOT EXISTS public.industrial_material_movements (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  material_id uuid NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  movement_type text NOT NULL,
  feed_class text NOT NULL,
  quantity_state text NOT NULL,
  quantity numeric,
  unit text,
  quantity_origin text NOT NULL,
  inventory_boundary text NOT NULL,
  source_reference text,
  remark text,
  quality_status text NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_material_movements_period_check CHECK (period_end >= period_start),
  CONSTRAINT industrial_material_movements_type_check CHECK (
    movement_type IN (
      'receipt', 'consumption', 'opening_stock', 'closing_stock',
      'transfer_in', 'transfer_out', 'adjustment_increase', 'adjustment_decrease'
    )
  ),
  CONSTRAINT industrial_material_movements_feed_check CHECK (
    feed_class IN ('fresh', 'recycled', 'unknown', 'not_applicable')
  ),
  CONSTRAINT industrial_material_movements_state_check CHECK (
    quantity_state IN ('reported', 'explicit_zero', 'missing', 'unknown', 'not_applicable')
  ),
  CONSTRAINT industrial_material_movements_quantity_check CHECK (
    (
      quantity_state = 'reported'
      AND quantity IS NOT NULL
      AND quantity >= 0
      AND unit IS NOT NULL
      AND char_length(btrim(unit)) BETWEEN 1 AND 40
    )
    OR (
      quantity_state = 'explicit_zero'
      AND quantity = 0
      AND unit IS NOT NULL
      AND char_length(btrim(unit)) BETWEEN 1 AND 40
    )
    OR (
      quantity_state IN ('missing', 'unknown', 'not_applicable')
      AND quantity IS NULL
    )
  ),
  CONSTRAINT industrial_material_movements_origin_check CHECK (
    quantity_origin IN ('reported', 'inferred')
  ),
  CONSTRAINT industrial_material_movements_inferred_check CHECK (
    quantity_origin <> 'inferred' OR movement_type = 'consumption'
  ),
  CONSTRAINT industrial_material_movements_boundary_check CHECK (
    char_length(btrim(inventory_boundary)) BETWEEN 1 AND 80
  ),
  CONSTRAINT industrial_material_movements_quality_check CHECK (
    quality_status IN (
      'as_reported', 'missing', 'explicit_zero', 'unknown',
      'no_operation_confirmed', 'token_unresolved'
    )
  ),
  CONSTRAINT industrial_material_movements_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id)
    ON DELETE RESTRICT,
  CONSTRAINT industrial_material_movements_material_same_org_fkey
    FOREIGN KEY (material_id, organization_id)
    REFERENCES public.industrial_materials (id, organization_id)
    ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_material_movements_period_idx
  ON public.industrial_material_movements (organization_id, facility_id, material_id, period_start, period_end);

CREATE TABLE IF NOT EXISTS public.industrial_operational_notes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  subject_kind text NOT NULL,
  subject_id uuid NOT NULL,
  previous_quality_status text,
  quality_status text,
  previous_remark text,
  remark text,
  previous_selected boolean,
  selected boolean,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_operational_notes_kind_check CHECK (
    subject_kind IN ('production', 'material_movement')
  )
);

CREATE INDEX IF NOT EXISTS industrial_operational_notes_subject_idx
  ON public.industrial_operational_notes (organization_id, subject_kind, subject_id, created_at);

DROP TRIGGER IF EXISTS industrial_products_no_delete ON public.industrial_products;
CREATE TRIGGER industrial_products_no_delete
  BEFORE DELETE ON public.industrial_products
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_materials_no_delete ON public.industrial_materials;
CREATE TRIGGER industrial_materials_no_delete
  BEFORE DELETE ON public.industrial_materials
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_production_records_no_delete ON public.industrial_production_records;
CREATE TRIGGER industrial_production_records_no_delete
  BEFORE DELETE ON public.industrial_production_records
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_material_movements_no_delete ON public.industrial_material_movements;
CREATE TRIGGER industrial_material_movements_no_delete
  BEFORE DELETE ON public.industrial_material_movements
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_operational_notes_no_delete ON public.industrial_operational_notes;
CREATE TRIGGER industrial_operational_notes_no_delete
  BEFORE DELETE ON public.industrial_operational_notes
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

REVOKE ALL ON TABLE public.industrial_products FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_materials FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_production_records FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_material_movements FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_operational_notes FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_products TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_materials TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_production_records TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_material_movements TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_operational_notes TO rethink_app;

ALTER TABLE public.industrial_products ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_products FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_materials ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_materials FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_production_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_production_records FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_material_movements ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_material_movements FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_operational_notes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_operational_notes FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'industrial_products',
      'industrial_materials',
      'industrial_production_records',
      'industrial_material_movements',
      'industrial_operational_notes'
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
