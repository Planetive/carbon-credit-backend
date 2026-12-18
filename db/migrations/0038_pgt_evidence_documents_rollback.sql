-- Remove only the 0038 document/link metadata. Does not remove private file
-- bytes or modify the pre-existing evidence, response or revision records.
BEGIN;

DROP TABLE IF EXISTS public.pgt_document_link;
DROP TABLE IF EXISTS public.pgt_document;
DROP FUNCTION IF EXISTS app.pgt_check_document_link_mutation();
DROP FUNCTION IF EXISTS app.pgt_supersede_document_after_insert();
DROP FUNCTION IF EXISTS app.pgt_check_document_mutation();
DROP INDEX IF EXISTS public.pgt_mss_file_document_scope_key;
DROP INDEX IF EXISTS public.pgt_assessment_activity_document_scope_key;
DROP INDEX IF EXISTS public.pgt_assessment_document_scope_key;

COMMIT;
