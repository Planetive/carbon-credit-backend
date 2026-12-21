"""PGT.6 / 6.1 portfolio aggregation — local-pilot analytics only; never reportable/official.

Aggregation is backend-authoritative. Outstanding financing is never replaced by
PCAF, risk exposure, or committed financing. Currencies are never mixed.
Overlapping allocations are surfaced as conflicts — never silently capped.
"""

from __future__ import annotations

import os
import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..financing_register.models import FinancingFacility, FinancingPositionSnapshot
from ..financing_register.service import _register_table_exists
from . import financing
from .catalogue import activity_by_code
from .classification_models import PgtActivityEligibility, PgtActivityMeasurement, PgtClassificationProposal, PgtIndicativeClassification
from .classification_service import classification_enabled
from .document_models import PgtDocument
from .documents import validity as document_validity
from .documents import _today as document_validity_today
from .models import PgtAssessment, PgtAssessmentActivity, PgtActivityObjective, PgtRevision
from .evaluation.packages import PACKAGE_VERSION, SUPPORTED_ACTIVITY_CODES

ZERO = Decimal("0")
PRIORITY = frozenset(
    {
        "E1",
        "E2",
        "E4",
        "E10",
        "E11",
        "E12",
        "T2",
        "T8",
        "M7",
        "W2",
        "B2",
        "B3",
        "E8",
        "W3",
        "W4",
        "B1",
        "E5",
        "T1",
        "M6",
        "M8",
    }
)
SYNTHETIC_WALKTHROUGH_PREFIX = "pgt-5c1-"
DEMO_PILOT_PREFIX = "pgt-61-demo-"

# Explicit synthetic/test provenance (never amount magnitude).
# A legitimate outstanding above PKR 1 trillion is not excluded by size alone.
try:
    from ..financing_register.historical_linking import is_synthetic_test_facility as _is_synthetic_test_facility
except Exception:  # noqa: BLE001
    def _is_synthetic_test_facility(facility) -> bool:  # type: ignore[misc]
        purpose = str(getattr(facility, "purpose", "") or "")
        reference = str(getattr(facility, "facility_reference", "") or "")
        if "[synthetic-test-fixture]" in purpose:
            return True
        return reference.startswith(("SYNTHETIC-TEST-", "TEST-EXTREME-", "SMOKE-PRECISION-", "RC-DEMO-20261220-"))

# Mutually exclusive facility financing roles after filters.
EXCLUSIVE_FACILITY_ROLES = (
    "unassessed",
    "assessed_unbound",
    "assessed_bound_conflicted",
    "assessed_bound_unallocated",
    "assessed_bound_classified",
    "assessed_bound_pending",
    "assessed_bound_unclassified",
)


def _d(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return amount


def _money(value: Optional[Decimal]) -> Optional[str]:
    if value is None:
        return None
    return format(value.quantize(Decimal("0.01")), "f")


def _amount_field(basis: str) -> str:
    field = financing.AMOUNT_FIELDS.get(basis)
    if not field:
        raise HTTPException(status_code=422, detail="Unsupported amount basis for portfolio analytics")
    return field


def _is_walkthrough(assessment: PgtAssessment) -> bool:
    key = str(assessment.idempotency_key or "")
    return key.startswith(SYNTHETIC_WALKTHROUGH_PREFIX)


def _is_demo_pilot(assessment: PgtAssessment) -> bool:
    key = str(assessment.idempotency_key or "")
    return key.startswith(DEMO_PILOT_PREFIX)


def _effective_snapshots(
    db: Session,
    organization_id: uuid.UUID,
    *,
    reporting_year: int,
    currency: str,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
) -> List[Tuple[FinancingFacility, FinancingPositionSnapshot]]:
    """Load facilities + effective snapshots in two queries (no per-facility N+1).

    Uses separate queries so UopMemorySession test doubles remain compatible.
    """
    if not _register_table_exists(db):
        return []
    facilities = (
        db.query(FinancingFacility)
        .filter(FinancingFacility.organization_id == organization_id)
        .all()
    )
    if not facilities:
        return []
    facility_ids = [row.id for row in facilities]
    snap_query = (
        db.query(FinancingPositionSnapshot)
        .filter(
            FinancingPositionSnapshot.organization_id == organization_id,
            FinancingPositionSnapshot.facility_id.in_(facility_ids),
            FinancingPositionSnapshot.reporting_year == reporting_year,
            FinancingPositionSnapshot.currency == currency,
        )
        .filter_by(is_effective=True, superseded_by_id=None)
    )
    if period_start is not None:
        snap_query = snap_query.filter(FinancingPositionSnapshot.period_start == period_start)
    if period_end is not None:
        snap_query = snap_query.filter(FinancingPositionSnapshot.period_end == period_end)
    best_snap: Dict[uuid.UUID, FinancingPositionSnapshot] = {}
    for snap in snap_query.all():
        prior = best_snap.get(snap.facility_id)
        if prior is None or (snap.as_of_date, str(snap.id)) > (prior.as_of_date, str(prior.id)):
            best_snap[snap.facility_id] = snap
    rows: List[Tuple[FinancingFacility, FinancingPositionSnapshot]] = []
    for facility in facilities:
        snap = best_snap.get(facility.id)
        if snap is not None:
            rows.append((facility, snap))
    return rows


def _activity_contribution(
    facility_amount: Optional[Decimal],
    activity: PgtAssessmentActivity,
) -> Tuple[Optional[Decimal], str]:
    if facility_amount is None:
        return None, "missing_facility"
    if facility_amount == ZERO:
        return ZERO, "zero"
    amount = _d(activity.allocation_amount)
    share = _d(activity.allocation_share)
    if amount is not None:
        return amount, "attributed"
    if share is not None:
        return (facility_amount * share).quantize(Decimal("0.01")), "attributed"
    if activity.line_role == "whole_facility":
        return facility_amount, "attributed"
    return None, "unallocated_line"


def _current_proposals_by_activity(
    db: Session,
    organization_id: uuid.UUID,
    assessment_ids: List[uuid.UUID],
) -> Dict[Tuple[uuid.UUID, uuid.UUID], PgtClassificationProposal]:
    """Latest proposal per activity by created_at — including stale.

    If the chronologically latest proposal is superseded_stale, there is no
    current positive classification. Older non-stale proposals are never
    resurrected.
    """
    if not assessment_ids or not classification_enabled():
        return {}
    rows = (
        db.query(PgtClassificationProposal)
        .filter(
            PgtClassificationProposal.organization_id == organization_id,
            PgtClassificationProposal.assessment_id.in_(assessment_ids),
        )
        .filter_by(reportable=False, official=False)
        .all()
    )
    current: Dict[Tuple[uuid.UUID, uuid.UUID], PgtClassificationProposal] = {}
    for row in rows:
        key = (row.assessment_id, row.assessment_activity_id)
        prior = current.get(key)
        if prior is None or (row.created_at, str(row.id)) > (prior.created_at, str(prior.id)):
            current[key] = row
    return current


def _current_indicative_by_activity(
    db: Session, organization_id: uuid.UUID, assessments: List[PgtAssessment]
) -> Dict[Tuple[uuid.UUID, uuid.UUID], PgtIndicativeClassification]:
    """One indicative result per activity on the assessment's latest saved revision."""
    if not assessments:
        return {}
    ids = [row.id for row in assessments]
    assessment_id_set = set(ids)
    revisions = [
        row for row in db.query(PgtRevision).filter_by(organization_id=organization_id).all()
        if row.assessment_id in assessment_id_set
    ]
    latest = {}
    for revision in revisions:
        prior = latest.get(revision.assessment_id)
        if prior is None or revision.revision_no > prior.revision_no:
            latest[revision.assessment_id] = revision
    rows = [
        row for row in db.query(PgtIndicativeClassification).filter_by(
            organization_id=organization_id, reportable=False, official=False
        ).all()
        if row.assessment_id in assessment_id_set
    ]
    current = {}
    for row in rows:
        if latest.get(row.assessment_id) is None or latest[row.assessment_id].id != row.revision_id:
            continue
        key = (row.assessment_id, row.assessment_activity_id)
        prior = current.get(key)
        if prior is None or (row.created_at, str(row.id)) > (prior.created_at, str(prior.id)):
            current[key] = row
    return current


def _bucket_for_proposal(proposal: Optional[PgtClassificationProposal]) -> str:
    if proposal is None:
        return "unclassified"
    if proposal.status == "evidence_verification_pending":
        return {
            "green_aligned": "indicative_green",
            "amber_aligned": "indicative_amber",
            "not_aligned": "indicative_not_aligned",
            "not_eligible": "indicative_not_eligible",
            "unsupported_activity": "indicative_unsupported",
            "methodology_blocked": "indicative_methodology_blocked",
        }.get(proposal.proposed_outcome, "indicative_undetermined")
    if proposal.status == "superseded_stale":
        return "stale_current"
    if proposal.status != "approved_local_pilot":
        return (
            "pending_review"
            if proposal.status in {"draft_proposal", "submitted_for_review", "returned_for_revision"}
            else "unclassified"
        )
    # Approvals under a prior evaluation package must be reassessed — never treated as
    # current under the active runtime package (PGT.10A release freeze).
    if (proposal.package_version or "") != PACKAGE_VERSION:
        return "package_reassessment_required"
    outcome = proposal.proposed_outcome
    if outcome == "green_aligned":
        return "approved_green"
    if outcome == "amber_aligned":
        return "approved_amber"
    if outcome in {"not_aligned", "not_eligible"}:
        return "not_aligned"
    if outcome == "unsupported_activity":
        return "unsupported"
    if outcome == "methodology_blocked":
        return "methodology_blocked"
    return "undetermined"


def _eligibility_met(proposal: Optional[PgtClassificationProposal]) -> bool:
    if proposal is None or not isinstance(proposal.snapshot, dict):
        return False
    dims = proposal.snapshot.get("dimensions") or {}
    return dims.get("activity_eligibility") == "eligibility_met"


def _collect_proposal_doc_ids(
    proposal: PgtClassificationProposal,
    *,
    elig_by_activity: Dict[uuid.UUID, PgtActivityEligibility],
    meas_by_activity: Dict[uuid.UUID, List[PgtActivityMeasurement]],
) -> List[uuid.UUID]:
    doc_ids: List[uuid.UUID] = []
    refs = proposal.evidence_refs if isinstance(proposal.evidence_refs, list) else []
    for item in refs:
        if isinstance(item, dict) and item.get("document_id"):
            try:
                doc_ids.append(uuid.UUID(str(item["document_id"])))
            except Exception:  # noqa: BLE001
                continue
        elif isinstance(item, str):
            try:
                doc_ids.append(uuid.UUID(item))
            except Exception:  # noqa: BLE001
                continue
    elig = elig_by_activity.get(proposal.assessment_activity_id)
    meas_rows = meas_by_activity.get(proposal.assessment_activity_id) or []
    for raw in list(elig.evidence_document_ids if elig else []) + [
        item for row in meas_rows for item in (row.evidence_document_ids or [])
    ]:
        try:
            doc_ids.append(uuid.UUID(str(raw)))
        except Exception:  # noqa: BLE001
            continue
    return doc_ids


def _preload_evidence_support(
    db: Session,
    organization_id: uuid.UUID,
    proposals: Dict[Tuple[uuid.UUID, uuid.UUID], PgtClassificationProposal],
) -> Dict[str, Any]:
    """Batch-load eligibility, measurements and documents for evidence checks."""
    candidates = [
        row
        for row in proposals.values()
        if row.status == "approved_local_pilot"
        and row.proposed_outcome in {"green_aligned", "amber_aligned"}
    ]
    activity_ids = [row.assessment_activity_id for row in candidates]
    elig_by_activity: Dict[uuid.UUID, PgtActivityEligibility] = {}
    meas_by_activity: Dict[uuid.UUID, List[PgtActivityMeasurement]] = defaultdict(list)
    if activity_ids:
        for row in (
            db.query(PgtActivityEligibility)
            .filter(
                PgtActivityEligibility.organization_id == organization_id,
                PgtActivityEligibility.assessment_activity_id.in_(activity_ids),
            )
            .all()
        ):
            elig_by_activity[row.assessment_activity_id] = row
        for row in (
            db.query(PgtActivityMeasurement)
            .filter(
                PgtActivityMeasurement.organization_id == organization_id,
                PgtActivityMeasurement.assessment_activity_id.in_(activity_ids),
            )
            .all()
        ):
            meas_by_activity[row.assessment_activity_id].append(row)
    doc_ids: List[uuid.UUID] = []
    for proposal in candidates:
        doc_ids.extend(
            _collect_proposal_doc_ids(
                proposal, elig_by_activity=elig_by_activity, meas_by_activity=meas_by_activity
            )
        )
    docs_by_id: Dict[uuid.UUID, PgtDocument] = {}
    if doc_ids:
        unique_ids = list({doc_id for doc_id in doc_ids})
        for row in (
            db.query(PgtDocument)
            .filter(PgtDocument.organization_id == organization_id, PgtDocument.id.in_(unique_ids))
            .all()
        ):
            docs_by_id[row.id] = row
    return {
        "elig_by_activity": elig_by_activity,
        "meas_by_activity": meas_by_activity,
        "docs_by_id": docs_by_id,
        "today": document_validity_today(),
    }


def _evidence_blocks_positive(
    db: Session,
    organization_id: uuid.UUID,
    proposal: Optional[PgtClassificationProposal],
    *,
    cache: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str]]:
    """Return (blocked, reasons) when evidence cannot support a current positive result."""
    if proposal is None or proposal.status != "approved_local_pilot":
        return False, []
    if proposal.proposed_outcome not in {"green_aligned", "amber_aligned"}:
        return False, []
    if cache is None:
        cache = _preload_evidence_support(
            db, organization_id, {(proposal.assessment_id, proposal.assessment_activity_id): proposal}
        )
    doc_ids = _collect_proposal_doc_ids(
        proposal,
        elig_by_activity=cache["elig_by_activity"],
        meas_by_activity=cache["meas_by_activity"],
    )
    if not doc_ids:
        # Synthetic walkthrough refs may be non-document UUIDs; do not auto-block.
        return False, []
    reasons: List[str] = []
    by_id: Dict[uuid.UUID, PgtDocument] = cache["docs_by_id"]
    today = cache["today"]
    for doc_id in doc_ids:
        doc = by_id.get(doc_id)
        if doc is None:
            # A referenced document that cannot be loaded cannot support a current positive result.
            reasons.append(f"evidence_missing:{doc_id}")
            continue
        if doc.review_status in {"rejected", "superseded"}:
            reasons.append(f"evidence_{doc.review_status}:{doc_id}")
        elif document_validity(doc, today) == "expired":
            reasons.append(f"evidence_expired:{doc_id}")
        elif doc.scan_status == "unscanned":
            # Internal pilot may use unscanned evidence without treating it as clean.
            from .document_access import internal_unscanned_use_allowed

            if not internal_unscanned_use_allowed():
                reasons.append(f"evidence_scan_unscanned:{doc_id}")
        elif doc.scan_status not in {"clean", "skipped_unavailable"}:
            reasons.append(f"evidence_scan_{doc.scan_status}:{doc_id}")
    return (len(reasons) > 0), reasons


def portfolio_overview(
    db: Session,
    organization_id: uuid.UUID,
    *,
    reporting_year: int,
    currency: str,
    amount_basis: str,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    exclude_synthetic_walkthrough: bool = True,
    exclude_extreme_amounts: bool = True,
    exclude_synthetic_test_fixtures: Optional[bool] = None,
    classification_view: str = "verified",
) -> Dict[str, Any]:
    """Aggregate portfolio financing with explicit reconciliation (PGT.6.1)."""
    currency = (currency or "").strip().upper()
    if len(currency) != 3:
        raise HTTPException(status_code=422, detail="Currency must be a three-letter code")
    amount_field = _amount_field(amount_basis)
    if classification_view not in {"verified", "indicative"}:
        raise HTTPException(status_code=422, detail="classification_view must be verified or indicative")
    classification_on_outstanding = amount_basis == "outstanding_financing"
    # PGT.4A.5: amount-based exclusion replaced by explicit synthetic/test provenance.
    # exclude_extreme_amounts remains as a deprecated alias for the provenance filter.
    exclude_test_fixtures = (
        exclude_synthetic_test_fixtures
        if exclude_synthetic_test_fixtures is not None
        else exclude_extreme_amounts
    )

    pairs = _effective_snapshots(
        db,
        organization_id,
        reporting_year=reporting_year,
        currency=currency,
        period_start=period_start,
        period_end=period_end,
    )

    facility_amounts: Dict[uuid.UUID, Optional[Decimal]] = {}
    facility_meta: Dict[uuid.UUID, Dict[str, Any]] = {}
    excluded_synthetic_test: List[str] = []
    total = ZERO
    known_count = 0
    zero_count = 0
    missing_count = 0

    for facility, snap in pairs:
        raw = getattr(snap, amount_field, None)
        amount = _d(raw)
        synthetic_test = _is_synthetic_test_facility(facility)
        if exclude_test_fixtures and synthetic_test:
            excluded_synthetic_test.append(str(facility.id))
            continue
        facility_amounts[facility.id] = amount
        facility_meta[facility.id] = {
            "facility_id": str(facility.id),
            "facility_reference": facility.facility_reference,
            "financing_instance_id": facility.instance_key,
            "counterparty_id": str(facility.counterparty_id),
            "instrument_type": facility.instrument_type,
            "snapshot_id": str(snap.id),
            "as_of_date": snap.as_of_date.isoformat(),
            "period_start": snap.period_start.isoformat(),
            "period_end": snap.period_end.isoformat(),
            "amount": _money(amount),
            "amount_status": "missing" if amount is None else ("zero" if amount == ZERO else "known"),
            "synthetic_test_fixture": synthetic_test,
        }
        if amount is None:
            missing_count += 1
        elif amount == ZERO:
            zero_count += 1
            known_count += 1
        else:
            known_count += 1
            total += amount

    assessments = (
        db.query(PgtAssessment)
        .filter(
            PgtAssessment.organization_id == organization_id,
            PgtAssessment.reporting_year == reporting_year,
            PgtAssessment.currency == currency,
            PgtAssessment.amount_basis == amount_basis,
        )
        .all()
    )
    if period_start is not None:
        assessments = [a for a in assessments if a.period_start == period_start]
    if period_end is not None:
        assessments = [a for a in assessments if a.period_end == period_end]
    if exclude_synthetic_walkthrough:
        assessments = [a for a in assessments if not _is_walkthrough(a)]

    if exclude_test_fixtures:
        synthetic_facilities = [
            facility for facility in db.query(FinancingFacility).filter(
                FinancingFacility.organization_id == organization_id
            ).all() if _is_synthetic_test_facility(facility)
        ] if _register_table_exists(db) else []
        excluded_ids = {facility.id for facility in synthetic_facilities}
        excluded_instances = {facility.instance_key for facility in synthetic_facilities if facility.instance_key}
        assessments = [
            assessment for assessment in assessments
            if assessment.financing_facility_id not in excluded_ids
            and assessment.financing_instance_id not in excluded_instances
        ]

    assessment_ids = [a.id for a in assessments]
    activities = (
        db.query(PgtAssessmentActivity)
        .filter(
            PgtAssessmentActivity.organization_id == organization_id,
            PgtAssessmentActivity.assessment_id.in_(assessment_ids),
        )
        .all()
        if assessment_ids
        else []
    )
    activities_by_assessment: Dict[uuid.UUID, List[PgtAssessmentActivity]] = defaultdict(list)
    for activity in activities:
        activities_by_assessment[activity.assessment_id].append(activity)

    objectives = (
        db.query(PgtActivityObjective)
        .filter(
            PgtActivityObjective.organization_id == organization_id,
            PgtActivityObjective.assessment_activity_id.in_([a.id for a in activities]),
        )
        .all()
        if activities
        else []
    )
    objectives_by_activity: Dict[uuid.UUID, List[str]] = defaultdict(list)
    for row in objectives:
        objectives_by_activity[row.assessment_activity_id].append(row.objective_code)

    proposals = (
        _current_indicative_by_activity(db, organization_id, assessments)
        if classification_view == "indicative"
        else _current_proposals_by_activity(db, organization_id, assessment_ids)
    )
    evidence_cache = (
        _preload_evidence_support(db, organization_id, proposals)
        if classification_on_outstanding and classification_view == "verified"
        else None
    )
    instance_to_facility = {meta["financing_instance_id"]: fid for fid, meta in facility_meta.items()}

    # Classification buckets are attributed amounts only (mutually exclusive by activity line).
    class_buckets = {
        "approved_green": ZERO,
        "approved_amber": ZERO,
        "not_aligned": ZERO,
        "undetermined": ZERO,
        "unsupported": ZERO,
        "methodology_blocked": ZERO,
        "pending_review": ZERO,
        "unclassified": ZERO,
        "stale_current": ZERO,
        "package_reassessment_required": ZERO,
        "evidence_blocked": ZERO,
        "allocation_conflict": ZERO,
        "indicative_green": ZERO,
        "indicative_amber": ZERO,
        "indicative_not_aligned": ZERO,
        "indicative_not_eligible": ZERO,
        "indicative_undetermined": ZERO,
        "indicative_unsupported": ZERO,
        "indicative_methodology_blocked": ZERO,
        "eligible": ZERO,
    }
    sector_breakdown: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    activity_breakdown: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    workflow = defaultdict(int)
    outstanding_rows: List[Dict[str, Any]] = []
    facility_drill: List[Dict[str, Any]] = []
    synthetic_ids: List[str] = []
    demo_ids: List[str] = []
    conflicts: List[Dict[str, Any]] = []
    selected_assessment_ids = set()

    # Per-facility aggregation state (one facility may have multiple assessments).
    facility_state: Dict[uuid.UUID, Dict[str, Any]] = {
        fid: {
            "has_assessment": False,
            "bound": False,
            "conflicted": False,
            "attributed": ZERO,
            "classified": ZERO,
            "pending": ZERO,
            "unclassified": ZERO,
            "unallocated": ZERO,
        }
        for fid in facility_amounts
    }
    unbound_assessed_amount = ZERO

    for assessment in assessments:
        workflow[assessment.status] += 1
        facility_id = None
        if assessment.financing_facility_id and assessment.financing_facility_id in facility_amounts:
            facility_id = assessment.financing_facility_id
        else:
            facility_id = instance_to_facility.get(assessment.financing_instance_id)

        bound = assessment.financing_snapshot_id is not None and facility_id is not None
        facility_amount = facility_amounts.get(facility_id) if facility_id else None

        if facility_id is not None:
            facility_state[facility_id]["has_assessment"] = True
            if bound:
                facility_state[facility_id]["bound"] = True
        elif facility_amount is None:
            # Assessment exists but financing cannot be valued in this filter.
            pass

        activity_rows = []
        attributed_lines: List[Tuple[PgtAssessmentActivity, Decimal, str, Optional[PgtClassificationProposal]]] = []
        for activity in activities_by_assessment.get(assessment.id, []):
            contrib, contrib_status = _activity_contribution(facility_amount, activity)
            proposal = proposals.get((assessment.id, activity.id))
            bucket = _bucket_for_proposal(proposal) if classification_on_outstanding else "basis_not_outstanding"
            if proposal is not None and (
                classification_view == "indicative"
                or proposal.status == "approved_local_pilot"
            ):
                selected_assessment_ids.add(assessment.id)
            code = (activity.activity_code or "transversal").upper()
            card = activity_by_code(code) if activity.activity_code else None
            sector = (card or {}).get("sector") or "Unspecified"

            evidence_blocked, evidence_reasons = (
                _evidence_blocks_positive(db, organization_id, proposal, cache=evidence_cache)
                if classification_on_outstanding and classification_view == "verified"
                else (False, [])
            )
            if evidence_blocked and bucket in {"approved_green", "approved_amber"}:
                bucket = "evidence_blocked"
                outstanding_rows.append(
                    {
                        "assessment_id": str(assessment.id),
                        "activity_id": str(activity.id),
                        "activity_code": code,
                        "proposal_id": str(proposal.id) if proposal else None,
                        "status": proposal.status if proposal else None,
                        "proposed_outcome": proposal.proposed_outcome if proposal else None,
                        "reason": "evidence_cannot_support_current_positive",
                        "detail": evidence_reasons,
                    }
                )

            if (
                contrib is not None
                and contrib_status == "attributed"
                and classification_on_outstanding
                and bound
            ):
                attributed_lines.append((activity, contrib, bucket, proposal))

            if proposal and proposal.status in {"draft_proposal", "submitted_for_review", "returned_for_revision"}:
                outstanding_rows.append(
                    {
                        "assessment_id": str(assessment.id),
                        "activity_id": str(activity.id),
                        "activity_code": code,
                        "proposal_id": str(proposal.id),
                        "status": proposal.status,
                        "proposed_outcome": proposal.proposed_outcome,
                        "reason": "classification_review_outstanding",
                    }
                )
            if code not in SUPPORTED_ACTIVITY_CODES and activity.activity_code and card is not None:
                if proposal is None or proposal.proposed_outcome != "unsupported_activity":
                    outstanding_rows.append(
                        {
                            "assessment_id": str(assessment.id),
                            "activity_id": str(activity.id),
                            "activity_code": code,
                            "proposal_id": str(proposal.id) if proposal else None,
                            "status": proposal.status if proposal else "not_evaluated",
                            "proposed_outcome": proposal.proposed_outcome if proposal else None,
                            "reason": "supported_catalogue_outside_classification_allowlist",
                        }
                    )
            if bucket == "stale_current":
                outstanding_rows.append(
                    {
                        "assessment_id": str(assessment.id),
                        "activity_id": str(activity.id),
                        "activity_code": code,
                        "proposal_id": str(proposal.id) if proposal else None,
                        "status": "superseded_stale",
                        "proposed_outcome": proposal.proposed_outcome if proposal else None,
                        "reason": "latest_proposal_is_stale_no_resurrection",
                    }
                )
            if bucket == "package_reassessment_required":
                outstanding_rows.append(
                    {
                        "assessment_id": str(assessment.id),
                        "activity_id": str(activity.id),
                        "activity_code": code,
                        "proposal_id": str(proposal.id) if proposal else None,
                        "status": proposal.status if proposal else None,
                        "proposed_outcome": proposal.proposed_outcome if proposal else None,
                        "package_version": proposal.package_version if proposal else None,
                        "active_package_version": PACKAGE_VERSION,
                        "reason": "approval_package_version_differs_from_active_runtime_reassessment_required",
                    }
                )

            activity_rows.append(
                {
                    "activity_id": str(activity.id),
                    "activity_code": code,
                    "line_role": activity.line_role,
                    "allocation_share": None if activity.allocation_share is None else str(activity.allocation_share),
                    "allocation_amount": None if activity.allocation_amount is None else str(activity.allocation_amount),
                    "objectives": objectives_by_activity.get(activity.id, []),
                    "contribution": _money(contrib) if contrib_status == "attributed" else None,
                    "contribution_status": contrib_status,
                    "classification_bucket": bucket,
                    "proposal_status": proposal.status if proposal else None,
                    "proposed_outcome": proposal.proposed_outcome if proposal else None,
                    "in_allowlist": code in SUPPORTED_ACTIVITY_CODES,
                    "priority_classifiable": code in PRIORITY,
                    "evidence_blocked": evidence_blocked,
                }
            )

        allocation_conflict = False
        attributed_sum = sum((line[1] for line in attributed_lines), ZERO)
        if bound and facility_amount is not None and attributed_sum > facility_amount:
            allocation_conflict = True
            conflicts.append(
                {
                    "assessment_id": str(assessment.id),
                    "facility_id": str(facility_id),
                    "facility_amount": _money(facility_amount),
                    "allocated_sum": _money(attributed_sum),
                    "detail": "Activity allocations exceed facility amount; classification attribution excluded",
                }
            )
            if facility_id is not None:
                facility_state[facility_id]["conflicted"] = True
            class_buckets["allocation_conflict"] += facility_amount
            outstanding_rows.append(
                {
                    "assessment_id": str(assessment.id),
                    "activity_id": None,
                    "activity_code": None,
                    "proposal_id": None,
                    "status": "allocation_conflict",
                    "proposed_outcome": None,
                    "reason": "overlapping_allocations_exceed_facility",
                }
            )

        if bound and facility_amount is not None and not allocation_conflict and classification_on_outstanding:
            for activity, contrib, bucket, proposal in attributed_lines:
                code = (activity.activity_code or "transversal").upper()
                card = activity_by_code(code) if activity.activity_code else None
                sector = (card or {}).get("sector") or "Unspecified"
                if bucket in class_buckets:
                    class_buckets[bucket] += contrib
                if _eligibility_met(proposal) and bucket not in {
                    "evidence_blocked",
                    "stale_current",
                    "package_reassessment_required",
                }:
                    class_buckets["eligible"] += contrib
                if bucket not in {"allocation_conflict"} and (
                    classification_view != "indicative" or bucket.startswith("indicative_")
                ):
                    sector_breakdown[sector] += contrib
                    activity_breakdown[code] += contrib
                if facility_id is not None:
                    facility_state[facility_id]["attributed"] += contrib
                    if bucket in {
                        "approved_green",
                        "approved_amber",
                        "indicative_green",
                        "indicative_amber",
                        "indicative_not_aligned",
                        "indicative_not_eligible",
                        "indicative_undetermined",
                        "indicative_unsupported",
                        "indicative_methodology_blocked",
                        "not_aligned",
                        "undetermined",
                        "unsupported",
                        "methodology_blocked",
                        "evidence_blocked",
                    }:
                        facility_state[facility_id]["classified"] += contrib
                    elif bucket == "pending_review":
                        facility_state[facility_id]["pending"] += contrib
                    else:
                        facility_state[facility_id]["unclassified"] += contrib
            remainder = facility_amount - attributed_sum
            if remainder > ZERO and facility_id is not None:
                facility_state[facility_id]["unallocated"] += remainder

        if not bound and facility_id is None:
            # Count once later via assessments without facility value.
            pass

        if _is_walkthrough(assessment):
            synthetic_ids.append(str(assessment.id))
        if _is_demo_pilot(assessment):
            demo_ids.append(str(assessment.id))

        facility_drill.append(
            {
                "assessment_id": str(assessment.id),
                "status": assessment.status,
                "financing_instance_id": assessment.financing_instance_id,
                "facility_id": str(facility_id) if facility_id else None,
                "counterparty_id": str(assessment.counterparty_id),
                "period_start": assessment.period_start.isoformat(),
                "period_end": assessment.period_end.isoformat(),
                "financing_bound": bound,
                "facility_amount": _money(facility_amount),
                "allocation_conflict": allocation_conflict,
                "activities": activity_rows,
                "synthetic_local_walkthrough": _is_walkthrough(assessment),
                "demo_pilot_fixture": _is_demo_pilot(assessment),
            }
        )

    assessed_amount = ZERO
    unassessed_amount = ZERO
    exclusive = {key: ZERO for key in EXCLUSIVE_FACILITY_ROLES}
    for fid, amount in facility_amounts.items():
        if amount is None:
            continue
        state = facility_state[fid]
        if not state["has_assessment"]:
            unassessed_amount += amount
            exclusive["unassessed"] += amount
            continue
        assessed_amount += amount
        if not state["bound"]:
            exclusive["assessed_unbound"] += amount
            unbound_assessed_amount += amount
        elif state["conflicted"]:
            exclusive["assessed_bound_conflicted"] += amount
        else:
            # Partition bound facility amount into exclusive slices.
            classified = min(state["classified"], amount)
            pending = min(state["pending"], amount - classified)
            unclassified = min(state["unclassified"], amount - classified - pending)
            unallocated = amount - classified - pending - unclassified
            if unallocated < ZERO:
                unallocated = ZERO
            exclusive["assessed_bound_classified"] += classified
            exclusive["assessed_bound_pending"] += pending
            exclusive["assessed_bound_unclassified"] += unclassified
            exclusive["assessed_bound_unallocated"] += unallocated

    exclusive_sum = sum(exclusive.values(), ZERO)
    reconciliation_ok = exclusive_sum == total
    classification_bucket_keys = (
        ("indicative_green", "indicative_amber", "indicative_not_aligned", "indicative_not_eligible", "indicative_undetermined", "indicative_unsupported", "indicative_methodology_blocked")
        if classification_view == "indicative"
        else ("approved_green", "approved_amber", "not_aligned", "undetermined", "unsupported", "methodology_blocked")
    )
    class_attr_sum = sum(
        (
            class_buckets[key]
            for key in (
                *classification_bucket_keys,
                "pending_review",
                "unclassified",
                "stale_current",
                "evidence_blocked",
                "allocation_conflict",
            )
        ),
        ZERO,
    )

    coverage_ratio = None
    if total > ZERO:
        coverage_ratio = format((assessed_amount / total).quantize(Decimal("0.0001")), "f")

    return {
        "local_pilot": True,
        "reportable": False,
        "official": False,
        "label": "Pakistan Green Taxonomy",
        "methodology_ref": "docs/pgt/PGT_6_PORTFOLIO_METHODOLOGY.md",
        "integrity_ref": "docs/pgt/PGT_6_1_PORTFOLIO_INTEGRITY.md",
        "filters": {
            "reporting_year": reporting_year,
            "classification_view": classification_view,
            "currency": currency,
            "amount_basis": amount_basis,
            "period_start": period_start.isoformat() if period_start else None,
            "period_end": period_end.isoformat() if period_end else None,
            "exclude_synthetic_walkthrough": exclude_synthetic_walkthrough,
            "exclude_extreme_amounts": exclude_test_fixtures,
            "exclude_synthetic_test_fixtures": exclude_test_fixtures,
            "extreme_exclusion_uses_amount_threshold": False,
            "synthetic_test_provenance": "facility purpose tag [synthetic-test-fixture] or reference prefix SYNTHETIC-TEST-/TEST-EXTREME-/SMOKE-PRECISION-/RC-DEMO-20261220-",
        },
        "classification_derived_on_outstanding_only": True,
        "classification_buckets_available": classification_on_outstanding,
        "fx_conversion_supported": False,
        "financing": {
            "total": _money(total),
            "assessed": _money(assessed_amount),
            "unassessed": _money(unassessed_amount),
            "coverage_ratio": coverage_ratio,
            "facility_count": len(facility_meta),
            "known_amount_facilities": known_count,
            "zero_amount_facilities": zero_count,
            "missing_amount_facilities": missing_count,
            "excluded_extreme_facility_count": len(excluded_synthetic_test),
            "excluded_synthetic_test_facility_count": len(excluded_synthetic_test),
        },
        "reconciliation": {
            "amount_basis": amount_basis,
            "currency": currency,
            "total": _money(total),
            "exclusive_facility_roles": {key: _money(value) for key, value in exclusive.items()},
            "exclusive_sum": _money(exclusive_sum),
            "balanced": reconciliation_ok,
            "note": (
                "exclusive_facility_roles partition each facility amount once. "
                "classification_local_pilot buckets attribute activity lines and may overlap "
                "eligible (which is a quality overlay, not exclusive)."
            ),
            "overlapping_metrics": {
                "eligible": "Subset overlay of attributed lines with eligibility_met; not exclusive vs Green/Amber",
                "assessed": "Facility-level: any in-filter assessment linked to the facility (bound or unbound)",
            },
            "unbound_assessed": _money(unbound_assessed_amount),
            "classification_attribution_sum": _money(class_attr_sum) if classification_on_outstanding else None,
            "allocation_conflicts": conflicts,
        },
        "assessments": {
            "count": len(assessments),
            "by_status": dict(workflow),
        },
        "classification_local_pilot": {
            "label": "Pakistan Green Taxonomy",
            "view": classification_view,
            "assessment_count": len(selected_assessment_ids),
            "indicative_green": _money(class_buckets["indicative_green"]) if classification_on_outstanding and classification_view == "indicative" else None,
            "indicative_amber": _money(class_buckets["indicative_amber"]) if classification_on_outstanding and classification_view == "indicative" else None,
            "indicative_not_aligned": _money(class_buckets["indicative_not_aligned"] + class_buckets["indicative_not_eligible"]) if classification_on_outstanding and classification_view == "indicative" else None,
            "indicative_undetermined": _money(class_buckets["indicative_undetermined"]) if classification_on_outstanding and classification_view == "indicative" else None,
            "indicative_unsupported": _money(class_buckets["indicative_unsupported"]) if classification_on_outstanding and classification_view == "indicative" else None,
            "indicative_methodology_blocked": _money(class_buckets["indicative_methodology_blocked"]) if classification_on_outstanding and classification_view == "indicative" else None,
            "approved_green": _money(class_buckets["approved_green"]) if classification_on_outstanding and classification_view == "verified" else None,
            "approved_amber": _money(class_buckets["approved_amber"]) if classification_on_outstanding and classification_view == "verified" else None,
            "not_aligned": _money(class_buckets["indicative_not_aligned"] + class_buckets["indicative_not_eligible"]) if classification_on_outstanding and classification_view == "indicative" else (_money(class_buckets["not_aligned"]) if classification_on_outstanding else None),
            "undetermined": _money(class_buckets["indicative_undetermined"]) if classification_on_outstanding and classification_view == "indicative" else (_money(class_buckets["undetermined"]) if classification_on_outstanding else None),
            "unsupported": _money(class_buckets["indicative_unsupported"]) if classification_on_outstanding and classification_view == "indicative" else (_money(class_buckets["unsupported"]) if classification_on_outstanding else None),
            "methodology_blocked": _money(class_buckets["indicative_methodology_blocked"]) if classification_on_outstanding and classification_view == "indicative" else (_money(class_buckets["methodology_blocked"]) if classification_on_outstanding else None),
            "pending_review": _money(class_buckets["pending_review"]) if classification_on_outstanding else None,
            "unclassified": _money(class_buckets["unclassified"]) if classification_on_outstanding else None,
            "stale_current": _money(class_buckets["stale_current"]) if classification_on_outstanding else None,
            "package_reassessment_required": _money(class_buckets["package_reassessment_required"])
            if classification_on_outstanding
            else None,
            "evidence_blocked": _money(class_buckets["evidence_blocked"]) if classification_on_outstanding else None,
            "allocation_conflict": _money(class_buckets["allocation_conflict"]) if classification_on_outstanding else None,
            "unallocated": _money(exclusive["assessed_bound_unallocated"]) if classification_on_outstanding else None,
            "eligible": _money(class_buckets["eligible"]) if classification_on_outstanding else None,
            "note": (
                None
                if classification_on_outstanding
                else "Classification totals require amount_basis=outstanding_financing"
            ),
        },
        "sector_breakdown": [
            {"sector": key, "amount": _money(value)}
            for key, value in sorted(sector_breakdown.items(), key=lambda item: (-item[1], item[0]))
        ],
        "activity_breakdown": [
            {"activity_code": key, "amount": _money(value)}
            for key, value in sorted(activity_breakdown.items(), key=lambda item: (-item[1], item[0]))
        ],
        "outstanding": outstanding_rows[:200],
        "facilities": list(facility_meta.values()),
        "assessment_drilldown": facility_drill,
        "synthetic_assessment_ids": synthetic_ids,
        "demo_pilot_assessment_ids": demo_ids,
        "data_quality": {
            "stale_approvals_excluded": True,
            "stale_not_resurrected_from_older_proposals": True,
            "prior_package_approvals_require_reassessment": True,
            "pcaf_never_substituted": True,
            "committed_never_substituted_for_outstanding": True,
            "objectives_do_not_multiply_financing": True,
            "zero_distinct_from_missing": True,
            "allocation_conflicts_not_silently_capped": True,
            "evidence_expiry_blocks_positive_totals": True,
            "amounts_as_decimal_strings": True,
        },
        "feature_flags": {
            "pgt_classification_enabled": classification_enabled(),
            "pgt_indicative_classification_enabled": os.environ.get("PGT_INDICATIVE_CLASSIFICATION_ENABLED") == "1",
            "financing_register_enabled": os.environ.get("FINANCING_REGISTER_ENABLED") == "1",
        },
    }
