-- Roll back PGT.5C local-pilot classification tables only.
-- Does not modify assessments beyond dropping the soft pointer column.
BEGIN;

ALTER TABLE public.pgt_assessment
  DROP CONSTRAINT IF EXISTS pgt_assessment_classification_proposal_fkey;

ALTER TABLE public.pgt_assessment
  DROP COLUMN IF EXISTS classification_current_proposal_id;

DROP TABLE IF EXISTS public.pgt_classification_approval;
DROP TABLE IF EXISTS public.pgt_classification_proposal;

DROP FUNCTION IF EXISTS app.pgt_check_classification_approval_mutation();
DROP FUNCTION IF EXISTS app.pgt_check_classification_proposal_mutation();

COMMIT;
