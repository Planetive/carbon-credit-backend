-- Phase B.1 industry catalog. Prepared only. Do not apply to production
-- from this change set. Apply after 0021_organization_platform.sql.
--
-- Adds industries by inserting a catalog row. No industry CHECK list to edit.
-- Does not grant modules and does not change access_mode.

CREATE TABLE IF NOT EXISTS public.industry_catalog (
  code text PRIMARY KEY,
  label text NOT NULL,
  parent_code text,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now()
);

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'industry_catalog_parent_fkey'
  ) THEN
    ALTER TABLE public.industry_catalog
      ADD CONSTRAINT industry_catalog_parent_fkey
      FOREIGN KEY (parent_code) REFERENCES public.industry_catalog (code);
  END IF;
END $$;

INSERT INTO public.industry_catalog (code, label, parent_code, active) VALUES
  ('financial_services', 'Financial services', NULL, true),
  ('oil_and_gas', 'Oil and gas', NULL, true),
  ('chemical_manufacturing', 'Chemical manufacturing', NULL, true),
  ('agriculture', 'Agriculture', NULL, true),
  ('technology', 'Technology', NULL, true),
  ('electronics', 'Electronics', NULL, true),
  ('other', 'Other', NULL, true)
ON CONFLICT (code) DO NOTHING;

ALTER TABLE public.organization_industries
  DROP CONSTRAINT IF EXISTS organization_industries_code_check;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'organization_industries_code_fkey'
  ) THEN
    ALTER TABLE public.organization_industries
      ADD CONSTRAINT organization_industries_code_fkey
      FOREIGN KEY (industry_code) REFERENCES public.industry_catalog (code);
  END IF;
END $$;
