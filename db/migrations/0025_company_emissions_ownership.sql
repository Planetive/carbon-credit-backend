-- Deterministic ownership for company_emissions. Prepared only.
-- Does not assign an ambiguous row.
--
-- A counterparty row takes that counterparty's organization.
-- A bank row with no counterparty is assigned only when the user has exactly
-- one active membership. Every remaining null organization_id stays review.

UPDATE public.company_emissions AS emission
SET organization_id = counterparty.organization_id,
    ownership_status = 'assigned'
FROM public.counterparties AS counterparty
WHERE emission.organization_id IS NULL
  AND emission.counterparty_id = counterparty.id
  AND counterparty.organization_id IS NOT NULL;

UPDATE public.company_emissions AS emission
SET organization_id = membership.organization_id,
    ownership_status = 'assigned'
FROM (
  SELECT user_id, min(organization_id::text)::uuid AS organization_id
  FROM public.user_organizations
  WHERE status IS NULL OR btrim(status) = '' OR lower(status) = 'active'
  GROUP BY user_id
  HAVING count(DISTINCT organization_id) = 1
) AS membership
WHERE emission.organization_id IS NULL
  AND emission.counterparty_id IS NULL
  AND emission.is_bank_emissions IS TRUE
  AND emission.user_id = membership.user_id;

UPDATE public.company_emissions
SET ownership_status = 'review'
WHERE organization_id IS NULL
  AND (ownership_status IS DISTINCT FROM 'review');
