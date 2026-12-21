-- Rollback permanently deletes indicative classification snapshots and history.
BEGIN;
DROP TABLE IF EXISTS public.pgt_classification_indicative;
COMMIT;
