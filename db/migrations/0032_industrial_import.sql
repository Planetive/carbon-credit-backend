-- F.2D operational workbook import, provenance, and review.
-- Does not grant modules, write emission activities, or convert units.
-- Apply after 0031_industrial_fuel_electricity.sql.

CREATE TABLE IF NOT EXISTS public.industrial_import_files (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  content_sha256 text NOT NULL,
  original_filename text NOT NULL,
  byte_size integer NOT NULL,
  content bytea NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_import_files_hash_check CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT industrial_import_files_name_check CHECK (char_length(original_filename) BETWEEN 1 AND 140),
  CONSTRAINT industrial_import_files_size_check CHECK (byte_size > 0 AND byte_size <= 1048576),
  CONSTRAINT industrial_import_files_org_hash_key UNIQUE (organization_id, content_sha256)
);

CREATE INDEX IF NOT EXISTS industrial_import_files_org_idx
  ON public.industrial_import_files (organization_id, created_at);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_import_files_id_organization_key
  ON public.industrial_import_files (id, organization_id);

CREATE TABLE IF NOT EXISTS public.industrial_import_mappings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  name text NOT NULL,
  version integer NOT NULL,
  record_type text NOT NULL,
  definition jsonb NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_import_mappings_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
  CONSTRAINT industrial_import_mappings_version_check CHECK (version >= 1),
  CONSTRAINT industrial_import_mappings_type_check CHECK (
    record_type IN (
      'equipment', 'meter', 'production', 'material_movement',
      'fuel', 'electricity', 'meter_reading', 'operating'
    )
  ),
  CONSTRAINT industrial_import_mappings_version_key UNIQUE (organization_id, name, version)
);

CREATE INDEX IF NOT EXISTS industrial_import_mappings_org_idx
  ON public.industrial_import_mappings (organization_id, name, version);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_import_mappings_id_organization_key
  ON public.industrial_import_mappings (id, organization_id);

CREATE TABLE IF NOT EXISTS public.industrial_import_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  file_id uuid NOT NULL,
  mapping_id uuid NOT NULL,
  status text NOT NULL,
  created_count integer NOT NULL,
  skipped_count integer NOT NULL,
  revision_count integer NOT NULL,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_import_batches_status_check CHECK (status IN ('committed')),
  CONSTRAINT industrial_import_batches_counts_check CHECK (
    created_count >= 0 AND skipped_count >= 0 AND revision_count >= 0
  ),
  CONSTRAINT industrial_import_batches_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_import_batches_file_same_org_fkey
    FOREIGN KEY (file_id, organization_id)
    REFERENCES public.industrial_import_files (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_import_batches_mapping_same_org_fkey
    FOREIGN KEY (mapping_id, organization_id)
    REFERENCES public.industrial_import_mappings (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_import_batches_org_idx
  ON public.industrial_import_batches (organization_id, facility_id, created_at);

CREATE TABLE IF NOT EXISTS public.industrial_source_values (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  facility_id uuid NOT NULL,
  mapping_name text NOT NULL,
  mapping_version integer NOT NULL,
  record_type text NOT NULL,
  sheet_name text NOT NULL,
  cell_ref text NOT NULL,
  row_number integer NOT NULL,
  field_key text NOT NULL,
  original_text text,
  formula_text text,
  cached_text text,
  parsed_state text NOT NULL,
  parsed_quantity numeric,
  parsed_unit text,
  file_id uuid NOT NULL,
  record_kind text,
  record_id uuid,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_source_values_identity_key UNIQUE (
    organization_id, facility_id, mapping_name, record_type, sheet_name, cell_ref, field_key
  ),
  CONSTRAINT industrial_source_values_state_check CHECK (
    parsed_state IN (
      'reported', 'explicit_zero', 'missing', 'unknown', 'not_applicable',
      'token_unresolved', 'formula_uncached', 'invalid'
    )
  ),
  CONSTRAINT industrial_source_values_quantity_check CHECK (
    (parsed_state = 'reported' AND (parsed_quantity IS NULL OR parsed_quantity > 0))
    OR (parsed_state = 'explicit_zero' AND parsed_quantity = 0)
    OR (
      parsed_state IN ('missing', 'unknown', 'not_applicable', 'token_unresolved', 'formula_uncached', 'invalid')
      AND parsed_quantity IS NULL
    )
  ),
  CONSTRAINT industrial_source_values_facility_same_org_fkey
    FOREIGN KEY (facility_id, organization_id)
    REFERENCES public.facilities (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_source_values_file_same_org_fkey
    FOREIGN KEY (file_id, organization_id)
    REFERENCES public.industrial_import_files (id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS industrial_source_values_org_idx
  ON public.industrial_source_values (organization_id, facility_id, mapping_name, sheet_name);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_source_values_id_organization_key
  ON public.industrial_source_values (id, organization_id);

CREATE TABLE IF NOT EXISTS public.industrial_import_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE RESTRICT,
  source_value_id uuid NOT NULL,
  file_id uuid NOT NULL,
  previous_text text,
  proposed_text text,
  previous_state text NOT NULL,
  proposed_state text NOT NULL,
  previous_quantity numeric,
  proposed_quantity numeric,
  previous_unit text,
  proposed_unit text,
  status text NOT NULL,
  reason text,
  created_by uuid,
  reviewer_id uuid,
  reviewed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT industrial_import_revisions_status_check CHECK (status IN ('pending', 'accepted', 'rejected')),
  CONSTRAINT industrial_import_revisions_reason_check CHECK (
    status = 'pending' OR (reason IS NOT NULL AND char_length(btrim(reason)) >= 8)
  ),
  CONSTRAINT industrial_import_revisions_source_same_org_fkey
    FOREIGN KEY (source_value_id, organization_id)
    REFERENCES public.industrial_source_values (id, organization_id) ON DELETE RESTRICT,
  CONSTRAINT industrial_import_revisions_file_same_org_fkey
    FOREIGN KEY (file_id, organization_id)
    REFERENCES public.industrial_import_files (id, organization_id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS industrial_import_revisions_pending_key
  ON public.industrial_import_revisions (source_value_id)
  WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS industrial_import_revisions_org_idx
  ON public.industrial_import_revisions (organization_id, status, created_at);

DROP TRIGGER IF EXISTS industrial_import_files_no_delete ON public.industrial_import_files;
CREATE TRIGGER industrial_import_files_no_delete
  BEFORE DELETE ON public.industrial_import_files
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_import_mappings_no_delete ON public.industrial_import_mappings;
CREATE TRIGGER industrial_import_mappings_no_delete
  BEFORE DELETE ON public.industrial_import_mappings
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_import_batches_no_delete ON public.industrial_import_batches;
CREATE TRIGGER industrial_import_batches_no_delete
  BEFORE DELETE ON public.industrial_import_batches
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_source_values_no_delete ON public.industrial_source_values;
CREATE TRIGGER industrial_source_values_no_delete
  BEFORE DELETE ON public.industrial_source_values
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

DROP TRIGGER IF EXISTS industrial_import_revisions_no_delete ON public.industrial_import_revisions;
CREATE TRIGGER industrial_import_revisions_no_delete
  BEFORE DELETE ON public.industrial_import_revisions
  FOR EACH ROW EXECUTE FUNCTION app.reject_industrial_delete();

REVOKE ALL ON TABLE public.industrial_import_files FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_import_mappings FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_import_batches FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_source_values FROM PUBLIC;
REVOKE ALL ON TABLE public.industrial_import_revisions FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_import_files TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_import_mappings TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_import_batches TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_source_values TO rethink_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.industrial_import_revisions TO rethink_app;

ALTER TABLE public.industrial_import_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_files FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_mappings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_mappings FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_batches FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_source_values ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_source_values FORCE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.industrial_import_revisions FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT unnest(ARRAY[
      'industrial_import_files',
      'industrial_import_mappings',
      'industrial_import_batches',
      'industrial_source_values',
      'industrial_import_revisions'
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
