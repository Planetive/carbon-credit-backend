-- Ledger-only rollback marker for 0024b.
-- Does not drop RLS policies installed by 0024/0024b (shared with canonical 0024).
-- To fully undo enterprise RLS, use 0024_enterprise_rls_rollback.sql after review.

DELETE FROM public.schema_migrations
WHERE version = '0024b_enterprise_rls_view_safe_resume';
