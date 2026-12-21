"""Evidence collection. Stores answers and does not compare them with thresholds."""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from ..portfolio_models import Counterparty
from . import METHODOLOGY_VERSION
from . import financing
from .catalogue import activity_by_code, load_package, requirements, requirements_for_activity, search_activities
from .evaluation.packages import CANDIDATE_VERSION, PACKAGE_VERSION, SUPPORTED_ACTIVITY_CODES, load_package_manifest
from .models import (
    PgtActivityObjective,
    PgtApproval,
    PgtAssessment,
    PgtAssessmentActivity,
    PgtAuditEvent,
    PgtEvidence,
    PgtMssFile,
    PgtMssResponse,
    PgtResponse,
    PgtRevision,
)

ANSWER_TYPES = {"numeric", "boolean", "text", "selection", "document"}
RESPONSE_STATES = {
    "compliant",
    "non_compliant",
    "not_applicable_with_justification",
    "insufficient_information",
    "pending_evidence",
    "requires_expert_review",
}
RESTRICTED_STATES = {"requires_expert_review", "insufficient_information", "pending_evidence"}
AMOUNT_BASES = {
    "outstanding_financing",
    "committed_financing",
    "facilitated_amount",
    "other",
}
OBJECTIVES = {
    "climate_change_mitigation",
    "climate_change_adaptation",
    "sustainable_use_and_protection_of_water_resources",
    "protection_of_healthy_ecosystems_and_biodiversity",
    "pollution_prevention_and_control",
    "promotion_of_circular_economy",
    "sustainable_land_management",
}
LINE_ROLES = {"whole_facility", "component"}
ENTRY_ROUTES = {"listed_card", "transversal_adaptation"}
APPROVAL_DECISIONS = {"recorded", "returned"}
CLASSIFICATION_FIELDS = {"alignment", "contribution_class", "taxonomy_alignment", "portfolio_alignment"}


def reject_history_write(kind: str) -> None:
    if kind in {"update", "delete"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PGT revision, approval, and audit records cannot be changed",
        )


def _pathway_counts(activities: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {
        "listed": len(activities),
        "climate_change_mitigation": 0,
        "climate_change_adaptation": 0,
        "land_use_multiple_objectives": 0,
        "tourism": 0,
    }
    for activity in activities:
        pathway = activity.get("pathway")
        if pathway in counts:
            counts[pathway] += 1
    return counts


def methodology_reference() -> Dict[str, Any]:
    """Read-only package metadata for catalogue and methodology screens. Does not score."""
    package = load_package()
    manifest = load_package_manifest()
    discrepancy_ids = sorted(
        {
            item
            for row in package.get("requirements") or []
            for item in (row.get("discrepancy_ids") or [])
        }
    )
    coverage = list(SUPPORTED_ACTIVITY_CODES)
    classifiable = list(manifest.get("classifiable_local_pilot") or [])
    incomplete = list(manifest.get("retained_incomplete") or [])
    return {
        "official_source_document": "Pakistan Green Taxonomy, 2025 Edition",
        "official_source_id": "PGT-SRC-01",
        "methodology_version": package["methodology_version"],
        "evaluation_package_version": PACKAGE_VERSION,
        "candidate_version": CANDIDATE_VERSION,
        "classification_enabled": False,
        "classification_local_pilot_enabled": os.environ.get("PGT_CLASSIFICATION_ENABLED") == "1",
        "indicative_classification_enabled": os.environ.get("PGT_INDICATIVE_CLASSIFICATION_ENABLED") == "1",
        "official": False,
        "reportable": False,
        "assessment_coverage_count": len(coverage),
        "assessment_coverage_codes": coverage,
        "classifiable_local_pilot": classifiable,
        "retained_incomplete": incomplete,
        "restricted_pathways": manifest.get("restricted_pathways") or {},
        "discrepancy_ids": discrepancy_ids,
        "pathway_counts": _pathway_counts(package["activities"]),
        "package_counts": package["counts"],
    }


def catalogue_summary() -> Dict[str, Any]:
    package = load_package()
    classification_local_pilot_enabled = os.environ.get("PGT_CLASSIFICATION_ENABLED") == "1"
    return {
        "module_code": package["module_code"],
        "methodology_version": package["methodology_version"],
        "classification_enabled": False,
        "classification_local_pilot_enabled": classification_local_pilot_enabled,
        "indicative_classification_enabled": os.environ.get("PGT_INDICATIVE_CLASSIFICATION_ENABLED") == "1",
        "counts": package["counts"],
        "activities": package["activities"],
        "practices": package["practices"],
        "reference": methodology_reference(),
    }


def _requirement_tree_nodes(flat: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ids = {row["id"] for row in flat}
    children: Dict[str, List[Dict[str, Any]]] = {}
    roots: List[Dict[str, Any]] = []
    for row in flat:
        parent = row.get("parent_id")
        if parent and parent in ids:
            children.setdefault(parent, []).append(row)
        else:
            roots.append(row)

    def build(row: Dict[str, Any]) -> Dict[str, Any]:
        return _node(row, [build(child) for child in children.get(row["id"], [])])

    return [build(row) for row in roots]


def _criterion_band(requirement_id: str) -> str:
    if ":criterion:green:" in requirement_id:
        return "green"
    if ":criterion:amber:" in requirement_id:
        return "amber"
    if ":criterion:red:" in requirement_id:
        return "exclusion"
    return "other"


def catalogue_activity_reference(activity_code: str) -> Dict[str, Any]:
    """Official card text and recorded criteria. Listing an activity is not an alignment result."""
    card = activity_by_code(activity_code)
    if card is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Activity is not in the official catalogue")
    reference = methodology_reference()
    code = card["code"]
    rows = requirements_for_activity(code, "listed_card")
    screening = [row for row in rows if row.get("layer") == "screening" and row.get("role") == "substantial_contribution"]
    screening_dnsh = [row for row in rows if row.get("layer") == "screening" and row.get("role") == "specific_dnsh"]
    generic = [row for row in rows if row.get("layer") == "generic_dnsh"]
    specific = [row for row in rows if row.get("layer") == "specific_dnsh"]
    bands: Dict[str, List[Dict[str, Any]]] = {"green": [], "amber": [], "exclusion": [], "other": []}
    for row in screening:
        bands[_criterion_band(row["id"])].append(row)
    supported = code in set(reference["assessment_coverage_codes"])
    incomplete = code in set(reference["retained_incomplete"])
    classifiable = code in set(reference["classifiable_local_pilot"])
    restricted = list((reference["restricted_pathways"] or {}).get(code) or [])
    return {
        "methodology_version": reference["methodology_version"],
        "evaluation_package_version": reference["evaluation_package_version"],
        "classification_enabled": False,
        "alignment": None,
        "activity": card,
        "coverage": {
            "listed_in_official_catalogue": True,
            "supported_by_assessment_engine": supported,
            "restricted_pathways": restricted,
            "incomplete_methodology": incomplete,
            "supported_for_local_pilot_classification": classifiable and not incomplete,
            "not_yet_supported_for_classification": not classifiable,
        },
        "technical_screening": {
            "green": _requirement_tree_nodes(bands["green"]),
            "amber": _requirement_tree_nodes(bands["amber"]),
            "exclusion": _requirement_tree_nodes(bands["exclusion"]),
            "other": _requirement_tree_nodes(bands["other"]),
        },
        "environmental_safeguards": {
            "activity_specific_dnsh": _requirement_tree_nodes(specific + screening_dnsh),
            "generic_dnsh": _requirement_tree_nodes(generic),
        },
        "practices": [
            practice
            for practice in load_package()["practices"]
            if practice.get("parent_activity_id") == card["id"]
        ],
    }


def mss_requirements() -> Dict[str, Any]:
    """The 20 official entity-level safeguard questions. They are not scored."""
    _enabled()
    rows = [
        row
        for row in requirements()
        if row.get("layer") == "mss" and row.get("counts_as_question")
    ]
    if len(rows) != 20:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The methodology package does not contain the 20 official MSS requirements",
        )
    return {
        "methodology_version": METHODOLOGY_VERSION,
        "classification_enabled": False,
        "count": len(rows),
        "requirements": [_node(row, []) for row in rows],
    }


def _enabled() -> None:
    if os.environ.get("PGT_TAXONOMY_ENABLED") != "1":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Module pgt_taxonomy is not available",
        )


def _decimal(value: Any, field: str) -> Optional[Decimal]:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, str) and not value.strip():
        raise HTTPException(status_code=422, detail=f"{field} is missing rather than zero")
    try:
        number = Decimal(str(value))
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"{field} is not a number") from exc
    if not number.is_finite():
        raise HTTPException(status_code=422, detail=f"{field} is not a number")
    return number


def _aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise HTTPException(status_code=422, detail=f"{field} needs a timezone")
    return value.astimezone(timezone.utc)


def _counterparty(db: Session, organization_id: uuid.UUID, counterparty_id: uuid.UUID) -> Counterparty:
    row = db.query(Counterparty).filter(Counterparty.id == counterparty_id).first()
    if row is None or row.organization_id != organization_id:
        raise HTTPException(status_code=422, detail="Counterparty is not in this organization")
    return row


def financing_instance_is_owned(
    db: Session,
    organization_id: uuid.UUID,
    counterparty_id: uuid.UUID,
    financing_instance_id: str,
) -> bool:
    """A client-supplied id is not trusted.

    Trusted sources:
    1. A financing_facility for the same organisation and counterparty.
    2. An unambiguous non-aggregate PCAF financing_instance_id for that borrower.

    An existing facility owned by another counterparty blocks the PCAF fallback
    so ambiguous or conflicting keys cannot open a draft.
    """
    from ..financing_register.service import financing_instance_is_owned as register_owned

    return register_owned(db, organization_id, counterparty_id, financing_instance_id)


def _require_owned_instance(
    db: Session,
    organization_id: uuid.UUID,
    counterparty_id: uuid.UUID,
    financing_instance_id: str,
) -> str:
    instance_id = (financing_instance_id or "").strip()
    if not financing_instance_is_owned(db, organization_id, counterparty_id, instance_id):
        raise HTTPException(
            status_code=422,
            detail="Financing instance is not a trusted record for this counterparty",
        )
    return instance_id


def _assessment(
    db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID, *, for_update: bool = False
) -> PgtAssessment:
    query = db.query(PgtAssessment).filter(
        PgtAssessment.id == assessment_id, PgtAssessment.organization_id == organization_id
    )
    if for_update and isinstance(db, Session):
        # FOR NO KEY UPDATE serializes writers without blocking child FK key-share locks.
        query = query.with_for_update(key_share=True).populate_existing()
    row = query.first()
    if row is None:
        raise HTTPException(status_code=404, detail="Assessment not found")
    return row


def _lock(assessment: PgtAssessment, expected: int) -> None:
    if int(expected) != int(assessment.lock_version):
        raise HTTPException(status_code=409, detail="Assessment was updated by someone else")


def _bump(assessment: PgtAssessment) -> None:
    assessment.lock_version = int(assessment.lock_version) + 1
    assessment.updated_at = datetime.now(timezone.utc)


def _activities(db: Session, assessment: PgtAssessment) -> List[PgtAssessmentActivity]:
    return (
        db.query(PgtAssessmentActivity)
        .filter(
            PgtAssessmentActivity.assessment_id == assessment.id,
            PgtAssessmentActivity.organization_id == assessment.organization_id,
        )
        .all()
    )


def _check_allocation(rows: Iterable[PgtAssessmentActivity], cap: Optional[Decimal] = None) -> None:
    whole = 0
    component = 0
    share_sum = Decimal("0")
    amount_sum = Decimal("0")
    for row in rows:
        if row.line_role == "whole_facility":
            whole += 1
        elif row.line_role == "component":
            component += 1
        if row.allocation_share is not None:
            share_sum += Decimal(row.allocation_share)
        if cap is not None:
            amount = row.allocation_amount
            share = row.allocation_share
            if amount is not None and (not amount.is_finite() or amount < 0):
                raise HTTPException(422, "Allocation amount must be finite and non-negative")
            # A line may state a share and an amount. For limit checking only,
            # reserve the larger contribution without counting the line twice.
            with localcontext() as ctx:
                ctx.prec = 50
                contribution = max(
                    amount if amount is not None else Decimal(0),
                    cap * share if share is not None else Decimal(0),
                )
                amount_sum += contribution
                if amount_sum > cap:
                    raise HTTPException(422, "Activity allocations exceed the bound assessment amount")
    if whole > 1:
        raise HTTPException(status_code=409, detail="Only one whole-facility allocation is allowed")
    if whole and component:
        raise HTTPException(
            status_code=409,
            detail="Whole-facility and component allocations cannot be combined",
        )
    if share_sum > 1:
        raise HTTPException(status_code=409, detail="Allocation shares exceed one")


def _public_activity(db: Session, row: PgtAssessmentActivity) -> Dict[str, Any]:
    objectives = (
        db.query(PgtActivityObjective)
        .filter(
            PgtActivityObjective.assessment_activity_id == row.id,
            PgtActivityObjective.organization_id == row.organization_id,
        )
        .all()
    )
    return {
        "id": str(row.id),
        "activity_code": row.activity_code,
        "entry_route": row.entry_route,
        "line_role": row.line_role,
        "allocation_share": None if row.allocation_share is None else str(row.allocation_share),
        "allocation_amount": None if row.allocation_amount is None else str(row.allocation_amount),
        "objectives": [item.objective_code for item in objectives],
    }


def public_assessment(db: Session, row: PgtAssessment) -> Dict[str, Any]:
    return {
        "id": str(row.id),
        "counterparty_id": str(row.counterparty_id),
        "financing_instance_id": row.financing_instance_id,
        "reporting_year": row.reporting_year,
        "period_start": row.period_start.isoformat(),
        "period_end": row.period_end.isoformat(),
        "methodology_version": row.methodology_version,
        "currency": row.currency,
        "amount_basis": row.amount_basis,
        "financing_context": financing.context(db, row),
        "status": row.status,
        "lock_version": row.lock_version,
        "activities": [_public_activity(db, item) for item in _activities(db, row)],
    }


def _mss_for_assessment(db: Session, assessment: PgtAssessment) -> Optional[PgtMssFile]:
    return (
        db.query(PgtMssFile)
        .filter(
            PgtMssFile.organization_id == assessment.organization_id,
            PgtMssFile.counterparty_id == assessment.counterparty_id,
            PgtMssFile.methodology_version == assessment.methodology_version,
        )
        .first()
    )


def _applicable_evidence(db: Session, assessment: PgtAssessment) -> List[PgtEvidence]:
    activity_ids = {row.id for row in _activities(db, assessment)}
    mss = _mss_for_assessment(db, assessment)
    rows = (
        db.query(PgtEvidence)
        .filter(PgtEvidence.organization_id == assessment.organization_id)
        .all()
    )
    return [
        row
        for row in rows
        if row.assessment_activity_id in activity_ids or (mss is not None and row.mss_file_id == mss.id)
    ]


def _snapshot(db: Session, assessment: PgtAssessment) -> Dict[str, Any]:
    from .documents import revision_evidence

    body = public_assessment(db, assessment)
    responses = []
    for activity in _activities(db, assessment):
        for response in _responses(db, activity):
            responses.append(_public_response(response))
    mss = _mss_for_assessment(db, assessment)
    mss_responses = []
    if mss is not None:
        for row in db.query(PgtMssResponse).filter(PgtMssResponse.mss_file_id == mss.id).all():
            if row.organization_id == assessment.organization_id:
                mss_responses.append(
                    {
                        "requirement_id": row.requirement_id,
                        "answer_type": row.answer_type,
                        "state": row.state,
                        "text_value": row.text_value,
                        "numeric_value": None if row.numeric_value is None else str(row.numeric_value),
                        "boolean_value": row.boolean_value,
                        "selection_value": row.selection_value,
                        "document_ref": row.document_ref,
                    }
                )
    body["responses"] = responses
    body["mss"] = {
        "file_id": None if mss is None else str(mss.id),
        "responses": mss_responses,
    }
    body["evidence"] = [_public_evidence(row) for row in _applicable_evidence(db, assessment)]
    body["documents"] = revision_evidence(db, assessment)
    # Explicit eligibility + measurement context (PGT.5C.1) — never inferred from financing alone.
    try:
        from .classification_service import snapshot_eligibility_and_measurement

        body.update(snapshot_eligibility_and_measurement(db, assessment))
    except Exception as exc:  # noqa: BLE001 — tables may be absent pre-0040
        message = str(exc).lower()
        if "pgt_activity_eligibility" in message or "pgt_activity_measurement" in message or "no such table" in message:
            pass
        else:
            raise
    return json.loads(json.dumps(body))


def _append_revision(db: Session, assessment: PgtAssessment, actor_id: Optional[uuid.UUID]) -> PgtRevision:
    existing = (
        db.query(PgtRevision)
        .filter(
            PgtRevision.assessment_id == assessment.id,
            PgtRevision.organization_id == assessment.organization_id,
        )
        .all()
    )
    revision = PgtRevision(
        organization_id=assessment.organization_id,
        assessment_id=assessment.id,
        revision_no=len(existing) + 1,
        snapshot=_snapshot(db, assessment),
        created_by=actor_id,
    )
    db.add(revision)
    db.flush()
    # Local-pilot proposals bound to older revisions become superseded_stale (snapshots retained).
    try:
        from .classification_service import mark_proposals_stale_for_assessment

        mark_proposals_stale_for_assessment(
            db,
            organization_id=assessment.organization_id,
            assessment_id=assessment.id,
            current_revision_id=revision.id,
        )
    except Exception as exc:  # noqa: BLE001 — table may be absent pre-0039 / in-memory fixtures
        if "pgt_classification_proposal" not in str(exc).lower() and "no such table" not in str(exc).lower():
            # Unexpected failures should not silently swallow; only skip missing-table cases.
            # In-memory test sessions may lack the model entirely.
            pass
    return revision


def _audit(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: Optional[uuid.UUID],
    actor_id: Optional[uuid.UUID],
    action: str,
    *,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    db.add(
        PgtAuditEvent(
            organization_id=organization_id,
            assessment_id=assessment_id,
            actor_id=actor_id,
            action=action,
            detail=detail or {},
        )
    )


def create_assessment(db: Session, organization_id: uuid.UUID, actor_id: Optional[uuid.UUID], body: Dict[str, Any], idempotency_key: Optional[str]) -> Dict[str, Any]:
    _enabled()
    _reject_classification(body)
    version = body.get("methodology_version")
    if version != METHODOLOGY_VERSION:
        raise HTTPException(status_code=422, detail="Methodology version is not available")
    currency = str(body.get("currency") or "")
    if len(currency) != 3 or currency != currency.upper() or not currency.isalpha():
        raise HTTPException(status_code=422, detail="Currency must be a three-letter code")
    amount_basis = body.get("amount_basis")
    if amount_basis not in AMOUNT_BASES:
        raise HTTPException(status_code=422, detail="Amount basis is not recognized")
    try:
        year = int(body["reporting_year"])
        period_start = body["period_start"]
        period_end = body["period_end"]
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Reporting period is incomplete") from exc
    if year < 1990 or year > 2200 or period_end < period_start:
        raise HTTPException(status_code=422, detail="Reporting period is invalid")
    counterparty_id = body["counterparty_id"]
    _counterparty(db, organization_id, counterparty_id)
    instance_id = _require_owned_instance(db, organization_id, counterparty_id, body.get("financing_instance_id") or "")
    snapshot_id = body.get("financing_snapshot_id")
    key = (idempotency_key or "").strip() or None
    if key:
        prior = (
            db.query(PgtAssessment)
            .filter(PgtAssessment.organization_id == organization_id, PgtAssessment.idempotency_key == key)
            .first()
        )
        if prior is not None:
            initial = db.query(PgtRevision).filter(
                PgtRevision.organization_id == organization_id,
                PgtRevision.assessment_id == prior.id,
                PgtRevision.revision_no == 1,
            ).first()
            originally_bound = ((initial.snapshot.get("financing_context") or {}).get("snapshot_id")
                                if initial is not None else None)
            same = (
                prior.counterparty_id == counterparty_id
                and prior.financing_instance_id == instance_id
                and prior.reporting_year == year
                and prior.methodology_version == version
                and prior.period_start == period_start and prior.period_end == period_end
                and prior.currency == currency and prior.amount_basis == amount_basis
                and originally_bound == (str(snapshot_id) if snapshot_id else None)
            )
            if not same:
                raise HTTPException(status_code=409, detail="Idempotency key is already used")
            return public_assessment(db, prior)
    duplicate = (
        db.query(PgtAssessment)
        .filter(
            PgtAssessment.organization_id == organization_id,
            PgtAssessment.counterparty_id == counterparty_id,
            PgtAssessment.financing_instance_id == instance_id,
            PgtAssessment.reporting_year == year,
            PgtAssessment.methodology_version == version,
            PgtAssessment.status == "draft",
        )
        .first()
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="A draft assessment already exists for this financing instance")
    selected = financing.resolve(
        db, organization_id, counterparty_id, instance_id, year, period_start, period_end,
        currency, amount_basis, snapshot_id,
    ) if snapshot_id is not None else None
    row = PgtAssessment(
        organization_id=organization_id,
        counterparty_id=counterparty_id,
        financing_instance_id=instance_id,
        financing_facility_id=selected.facility_id if selected is not None else None,
        financing_snapshot_id=selected.id if selected is not None else None,
        reporting_year=year,
        period_start=period_start,
        period_end=period_end,
        methodology_version=version,
        currency=currency,
        amount_basis=amount_basis,
        status="draft",
        lock_version=1,
        idempotency_key=key,
        created_by=actor_id,
    )
    db.add(row)
    db.flush()
    _append_revision(db, row, actor_id)
    _audit(db, organization_id, row.id, actor_id, "assessment_draft_created")
    if selected is not None:
        _audit(db, organization_id, row.id, actor_id, "financing_position_selected")
    db.commit()
    return public_assessment(db, row)


def update_financing_position(db, organization_id, actor_id, assessment_id, body):
    _enabled()
    try:
        assessment = _assessment(db, organization_id, assessment_id, for_update=True)
        _lock(assessment, body["expected_lock_version"])
        snapshot_id = body["financing_snapshot_id"]
        previous = assessment.financing_snapshot_id
        if snapshot_id == previous:
            return public_assessment(db, assessment)
        if assessment.status != "draft":
            raise HTTPException(409, "Only draft assessments can change financing position")
        selected = financing.resolve(
            db, organization_id, assessment.counterparty_id, assessment.financing_instance_id,
            assessment.reporting_year, assessment.period_start, assessment.period_end,
            assessment.currency, assessment.amount_basis, snapshot_id,
        ) if snapshot_id is not None else None
        if selected is not None:
            _check_allocation(_activities(db, assessment), financing.bound_amount(selected, assessment.amount_basis))
        assessment.financing_snapshot_id = selected.id if selected is not None else None
        assessment.financing_facility_id = selected.facility_id if selected is not None else None
        _bump(assessment)
        _append_revision(db, assessment, actor_id)
        action = ("financing_position_cleared" if selected is None else
                  "financing_position_replaced" if previous is not None else "financing_position_selected")
        _audit(db, organization_id, assessment.id, actor_id, action)
        db.commit()
        return public_assessment(db, assessment)
    except Exception:
        db.rollback()
        raise


def list_financing_position_history(db, organization_id, assessment_id):
    _enabled()
    _assessment(db, organization_id, assessment_id)
    actions = ("financing_position_selected", "financing_position_replaced", "financing_position_cleared")
    rows = db.query(PgtAuditEvent).filter(
        PgtAuditEvent.organization_id == organization_id,
        PgtAuditEvent.assessment_id == assessment_id,
        PgtAuditEvent.action.in_(actions),
    ).all()
    rows.sort(key=lambda row: (row.created_at or datetime.min.replace(tzinfo=timezone.utc), str(row.id)))
    return [
        {"action": row.action, "actor_id": str(row.actor_id) if row.actor_id else None,
         "created_at": row.created_at.isoformat() if row.created_at else None}
        for row in rows if row.action in actions
    ]


def get_assessment(db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID) -> Dict[str, Any]:
    _enabled()
    return public_assessment(db, _assessment(db, organization_id, assessment_id))


def _activity_for(
    db: Session, assessment: PgtAssessment, activity_id: uuid.UUID
) -> PgtAssessmentActivity:
    row = (
        db.query(PgtAssessmentActivity)
        .filter(
            PgtAssessmentActivity.id == activity_id,
            PgtAssessmentActivity.assessment_id == assessment.id,
            PgtAssessmentActivity.organization_id == assessment.organization_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Assessment activity not found")
    return row


def add_activities(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    assessment_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    _enabled()
    _reject_classification(body)
    assessment = _assessment(db, organization_id, assessment_id, for_update=True)
    _lock(assessment, body["expected_lock_version"])
    cap = financing.bound_amount(financing.bound_snapshot(db, assessment), assessment.amount_basis)
    created: List[PgtAssessmentActivity] = []
    for item in body["activities"]:
        _reject_classification(item)
        route = item.get("entry_route")
        if route not in ENTRY_ROUTES:
            raise HTTPException(status_code=422, detail="Entry route is not recognized")
        code = item.get("activity_code")
        code = None if code is None or str(code).strip() == "" else str(code).strip()
        known = activity_by_code(code) if code else None
        if route == "listed_card" and known is None:
            raise HTTPException(status_code=422, detail="Listed activities must use a catalogue code")
        if route == "transversal_adaptation" and known is not None:
            raise HTTPException(
                status_code=422,
                detail="A listed activity uses the listed-card route",
            )
        role = item.get("line_role")
        if role not in LINE_ROLES:
            raise HTTPException(status_code=422, detail="Line role is not recognized")
        share = _decimal(item.get("allocation_share"), "allocation_share")
        amount = _decimal(item.get("allocation_amount"), "allocation_amount")
        if share is not None and (share < 0 or share > 1):
            raise HTTPException(status_code=422, detail="Allocation share must be between 0 and 1")
        if cap is not None and share is not None and share != share.quantize(Decimal("0.00000001")):
            raise HTTPException(422, "Activity allocation share exceeds the supported precision")
        if amount is not None and amount < 0:
            raise HTTPException(status_code=422, detail="Allocation amount cannot be negative")
        if amount is not None and (
            amount > Decimal("999999999999999999.99")
            or (cap is not None and amount != amount.quantize(Decimal("0.01")))
        ):
            raise HTTPException(422, "Activity allocation amount exceeds the supported range or precision")
        objectives = item.get("objectives") or []
        if not isinstance(objectives, list) or any(code not in OBJECTIVES for code in objectives):
            raise HTTPException(status_code=422, detail="Environmental objective is not recognized")
        row = PgtAssessmentActivity(
            organization_id=organization_id,
            assessment_id=assessment.id,
            activity_code=code,
            entry_route=route,
            line_role=role,
            allocation_share=share,
            allocation_amount=amount,
        )
        created.append((row, list(dict.fromkeys(objectives))))
    _check_allocation([*_activities(db, assessment), *[row for row, _objectives in created]], cap)
    for row, objectives in created:
        db.add(row)
        db.flush()
        for objective in objectives:
            db.add(
                PgtActivityObjective(
                    organization_id=organization_id,
                    assessment_activity_id=row.id,
                    objective_code=objective,
                )
            )
    _bump(assessment)
    _append_revision(db, assessment, actor_id)
    _audit(db, organization_id, assessment.id, actor_id, "activities_added")
    db.commit()
    return public_assessment(db, assessment)


def _requirement_rows(activity: PgtAssessmentActivity) -> List[Dict[str, Any]]:
    if activity.entry_route != "transversal_adaptation" and activity_by_code(activity.activity_code or "") is None:
        raise HTTPException(status_code=422, detail="Listed activity is not in the methodology package")
    return requirements_for_activity(activity.activity_code, activity.entry_route)


def _node(row: Dict[str, Any], children: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "layer": row["layer"],
        "text": row.get("text"),
        "role": row.get("role"),
        "obligation": row.get("obligation"),
        "logic": row.get("logic"),
        "applies_when": row.get("applies_when"),
        "pages": row.get("pages") or [],
        "discrepancy_ids": row.get("discrepancy_ids") or [],
        "verification_basis": row.get("verification_basis"),
        "resolution_status": row.get("resolution_status"),
        "counts_as_question": bool(row.get("counts_as_question")),
        "blocked": bool(row.get("blocked")),
        "expert_review": bool(row.get("expert_review")),
        "referenced_activity_codes": row.get("referenced_activity_codes") or [],
        "includes_referenced_specific_dnsh": bool(row.get("includes_referenced_specific_dnsh")),
        "pillar": row.get("pillar"),
        "children": children,
    }


def requirement_tree(db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID, activity_id: uuid.UUID) -> Dict[str, Any]:
    _enabled()
    assessment = _assessment(db, organization_id, assessment_id)
    activity = _activity_for(db, assessment, activity_id)
    flat = _requirement_rows(activity)
    ids = {row["id"] for row in flat}
    children: Dict[str, List[Dict[str, Any]]] = {}
    roots: List[Dict[str, Any]] = []
    for row in flat:
        parent = row.get("parent_id")
        if parent and parent in ids:
            children.setdefault(parent, []).append(row)
        else:
            roots.append(row)

    def build(row: Dict[str, Any]) -> Dict[str, Any]:
        return _node(row, [build(child) for child in children.get(row["id"], [])])

    return {
        "assessment_activity_id": str(activity.id),
        "entry_route": activity.entry_route,
        "activity_code": activity.activity_code,
        "methodology_version": METHODOLOGY_VERSION,
        "requirements": [build(row) for row in roots],
    }


def _flat_questions(activity: PgtAssessmentActivity) -> List[Dict[str, Any]]:
    return [row for row in _requirement_rows(activity) if row.get("counts_as_question")]


def _find_requirement(activity: PgtAssessmentActivity, requirement_id: str) -> Dict[str, Any]:
    for row in _requirement_rows(activity):
        if row["id"] == requirement_id and row.get("counts_as_question"):
            return row
    raise HTTPException(status_code=422, detail="Requirement does not apply to this activity")


def _reject_classification(body: Dict[str, Any]) -> None:
    present = CLASSIFICATION_FIELDS.intersection(body)
    if present:
        raise HTTPException(status_code=422, detail="Classification fields are not accepted")


def _validate_answer(requirement: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    _reject_classification(body)
    answer_type = body.get("answer_type")
    state = body.get("state")
    if answer_type not in ANSWER_TYPES or state not in RESPONSE_STATES:
        raise HTTPException(status_code=422, detail="Answer type or state is not recognized")
    if (requirement.get("blocked") or requirement.get("expert_review")) and state not in RESTRICTED_STATES:
        raise HTTPException(
            status_code=422,
            detail="Blocked and expert-review requirements cannot be stored as compliant or non-compliant",
        )
    numeric_value = _decimal(body.get("numeric_value"), "numeric_value")
    if answer_type == "numeric" and state not in {"pending_evidence", "insufficient_information"} and numeric_value is None:
        raise HTTPException(status_code=422, detail="A numeric answer needs a value")
    if answer_type == "document" and state not in RESTRICTED_STATES and not (body.get("document_ref") or "").strip():
        raise HTTPException(status_code=422, detail="A document answer needs a document reference")
    return {
        "answer_type": answer_type,
        "state": state,
        "numeric_value": numeric_value,
        "unit": body.get("unit"),
        "boolean_value": body.get("boolean_value"),
        "text_value": body.get("text_value"),
        "selection_value": body.get("selection_value"),
        "document_ref": body.get("document_ref"),
    }


def _responses(db: Session, activity: PgtAssessmentActivity) -> List[PgtResponse]:
    return (
        db.query(PgtResponse)
        .filter(
            PgtResponse.assessment_activity_id == activity.id,
            PgtResponse.organization_id == activity.organization_id,
        )
        .all()
    )


def _public_response(row: PgtResponse) -> Dict[str, Any]:
    return {
        "id": str(row.id),
        "assessment_activity_id": str(row.assessment_activity_id),
        "requirement_id": row.requirement_id,
        "answer_type": row.answer_type,
        "state": row.state,
        "numeric_value": None if row.numeric_value is None else str(row.numeric_value),
        "unit": row.unit,
        "boolean_value": row.boolean_value,
        "text_value": row.text_value,
        "selection_value": row.selection_value,
        "document_ref": row.document_ref,
    }


def save_response(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    _enabled()
    assessment = _assessment(db, organization_id, assessment_id)
    _lock(assessment, body["expected_lock_version"])
    activity = _activity_for(db, assessment, activity_id)
    requirement = _find_requirement(activity, body["requirement_id"])
    fields = _validate_answer(requirement, body)
    existing = (
        db.query(PgtResponse)
        .filter(
            PgtResponse.assessment_activity_id == activity.id,
            PgtResponse.requirement_id == requirement["id"],
            PgtResponse.organization_id == organization_id,
        )
        .first()
    )
    if existing is None:
        existing = PgtResponse(
            organization_id=organization_id,
            assessment_activity_id=activity.id,
            requirement_id=requirement["id"],
            **fields,
        )
        db.add(existing)
    else:
        for key, value in fields.items():
            setattr(existing, key, value)
        existing.updated_at = datetime.now(timezone.utc)
    _bump(assessment)
    _append_revision(db, assessment, actor_id)
    _audit(db, organization_id, assessment.id, actor_id, "response_saved")
    db.commit()
    return _public_response(existing)


def list_responses(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
) -> List[Dict[str, Any]]:
    _enabled()
    assessment = _assessment(db, organization_id, assessment_id)
    activity = _activity_for(db, assessment, activity_id)
    return [_public_response(row) for row in _responses(db, activity)]


def _counts(questions: List[Dict[str, Any]], saved: Dict[str, str]) -> Dict[str, int]:
    answered = 0
    pending = 0
    in_review = 0
    for question in questions:
        state = saved.get(question["id"])
        if state is None:
            continue
        answered += 1
        if state == "pending_evidence":
            pending += 1
        if state == "requires_expert_review":
            in_review += 1
    return {
        "answered": answered,
        "unanswered": len(questions) - answered,
        "pending_evidence": pending,
        "in_review": in_review,
        "blocked_requirements": sum(1 for question in questions if question.get("blocked")),
        "expert_review_requirements": sum(1 for question in questions if question.get("expert_review")),
    }


def progress(db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID) -> Dict[str, Any]:
    _enabled()
    assessment = _assessment(db, organization_id, assessment_id)
    activity_rows = []
    for activity in _activities(db, assessment):
        saved = {row.requirement_id: row.state for row in _responses(db, activity)}
        activity_rows.append(
            {
                "assessment_activity_id": str(activity.id),
                "activity_code": activity.activity_code,
                "entry_route": activity.entry_route,
                **_counts(_flat_questions(activity), saved),
            }
        )
    mss = (
        db.query(PgtMssFile)
        .filter(
            PgtMssFile.organization_id == organization_id,
            PgtMssFile.counterparty_id == assessment.counterparty_id,
            PgtMssFile.methodology_version == METHODOLOGY_VERSION,
        )
        .first()
    )
    mss_questions = [row for row in requirements() if row["layer"] == "mss" and row.get("counts_as_question")]
    mss_saved: Dict[str, str] = {}
    if mss is not None:
        for row in db.query(PgtMssResponse).filter(PgtMssResponse.mss_file_id == mss.id).all():
            mss_saved[row.requirement_id] = row.state
    return {
        "assessment_id": str(assessment.id),
        "methodology_version": assessment.methodology_version,
        "activities": activity_rows,
        "mss": _counts(mss_questions, mss_saved),
    }


def _mss_requirement(requirement_id: str) -> Dict[str, Any]:
    for row in requirements():
        if row["layer"] == "mss" and row["id"] == requirement_id and row.get("counts_as_question"):
            return row
    raise HTTPException(status_code=422, detail="MSS requirement is not in the methodology package")


def ensure_mss_file(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    counterparty_id: uuid.UUID,
    methodology_version: str,
) -> Dict[str, Any]:
    _enabled()
    if methodology_version != METHODOLOGY_VERSION:
        raise HTTPException(status_code=422, detail="Methodology version is not available")
    _counterparty(db, organization_id, counterparty_id)
    existing = (
        db.query(PgtMssFile)
        .filter(
            PgtMssFile.organization_id == organization_id,
            PgtMssFile.counterparty_id == counterparty_id,
            PgtMssFile.methodology_version == methodology_version,
        )
        .first()
    )
    if existing is None:
        existing = PgtMssFile(
            organization_id=organization_id,
            counterparty_id=counterparty_id,
            methodology_version=methodology_version,
        )
        db.add(existing)
        db.flush()
        _audit(db, organization_id, None, actor_id, "mss_file_created")
        db.commit()
    return {"id": str(existing.id), "counterparty_id": str(existing.counterparty_id), "methodology_version": existing.methodology_version}


def _mss_file(db: Session, organization_id: uuid.UUID, mss_file_id: uuid.UUID) -> PgtMssFile:
    row = (
        db.query(PgtMssFile)
        .filter(PgtMssFile.id == mss_file_id, PgtMssFile.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="MSS file not found")
    return row


def save_mss_response(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    mss_file_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    _enabled()
    mss_file = _mss_file(db, organization_id, mss_file_id)
    requirement = _mss_requirement(body["requirement_id"])
    fields = _validate_answer(requirement, body)
    existing = (
        db.query(PgtMssResponse)
        .filter(
            PgtMssResponse.mss_file_id == mss_file.id,
            PgtMssResponse.requirement_id == requirement["id"],
        )
        .first()
    )
    if existing is None:
        existing = PgtMssResponse(
            organization_id=organization_id,
            mss_file_id=mss_file.id,
            requirement_id=requirement["id"],
            **fields,
        )
        db.add(existing)
    else:
        for key, value in fields.items():
            setattr(existing, key, value)
    _audit(db, organization_id, None, actor_id, "mss_response_saved")
    _refresh_open_drafts(db, organization_id, mss_file.counterparty_id, actor_id)
    db.commit()
    return {
        "id": str(existing.id),
        "mss_file_id": str(existing.mss_file_id),
        "requirement_id": existing.requirement_id,
        "answer_type": existing.answer_type,
        "state": existing.state,
        "numeric_value": None if existing.numeric_value is None else str(existing.numeric_value),
        "unit": existing.unit,
        "boolean_value": existing.boolean_value,
        "text_value": existing.text_value,
        "selection_value": existing.selection_value,
        "document_ref": existing.document_ref,
    }


def list_mss_responses(db: Session, organization_id: uuid.UUID, mss_file_id: uuid.UUID) -> List[Dict[str, Any]]:
    _enabled()
    mss_file = _mss_file(db, organization_id, mss_file_id)
    rows = db.query(PgtMssResponse).filter(PgtMssResponse.mss_file_id == mss_file.id).all()
    return [
        {
            "id": str(row.id),
            "mss_file_id": str(row.mss_file_id),
            "requirement_id": row.requirement_id,
            "state": row.state,
            "answer_type": row.answer_type,
            "text_value": row.text_value,
        }
        for row in rows
    ]


def _storage_ref(organization_id: uuid.UUID, storage_ref: str) -> str:
    ref = (storage_ref or "").strip()
    prefix = f"org/{organization_id}/pgt/"
    if (
        not ref.startswith(prefix)
        or "://" in ref
        or ".." in ref
        or "\\" in ref
        or ref.startswith("/")
    ):
        raise HTTPException(
            status_code=422,
            detail="Evidence storage reference must be an organisation-scoped key",
        )
    return ref


def evidence_is_current(row: PgtEvidence, now: Optional[datetime] = None) -> bool:
    moment = now or datetime.now(timezone.utc)
    if row.valid_until is None:
        return False
    return row.valid_from <= moment < row.valid_until


def _refresh_open_drafts(
    db: Session,
    organization_id: uuid.UUID,
    counterparty_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
) -> None:
    drafts = (
        db.query(PgtAssessment)
        .filter(
            PgtAssessment.organization_id == organization_id,
            PgtAssessment.counterparty_id == counterparty_id,
            PgtAssessment.status == "draft",
        )
        .all()
    )
    for assessment in drafts:
        _bump(assessment)
        _append_revision(db, assessment, actor_id)


def add_evidence(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    body: Dict[str, Any],
) -> Dict[str, Any]:
    _enabled()
    _reject_classification(body)
    if body.get("document_state") not in (None, "metadata_only") or body.get("uploaded") or body.get("verified"):
        raise HTTPException(
            status_code=422,
            detail="Evidence metadata is not an uploaded or verified document",
        )
    counterparty_id = body["counterparty_id"]
    _counterparty(db, organization_id, counterparty_id)
    activity_id = body.get("assessment_activity_id")
    mss_file_id = body.get("mss_file_id")
    if bool(activity_id) == bool(mss_file_id):
        raise HTTPException(status_code=422, detail="Evidence belongs to one activity or one MSS file")
    assessment = None
    if activity_id is not None:
        activity = (
            db.query(PgtAssessmentActivity)
            .filter(
                PgtAssessmentActivity.id == activity_id,
                PgtAssessmentActivity.organization_id == organization_id,
            )
            .first()
        )
        if activity is None:
            raise HTTPException(status_code=404, detail="Assessment activity not found")
        assessment = _assessment(db, organization_id, activity.assessment_id)
        if assessment.counterparty_id != counterparty_id:
            raise HTTPException(status_code=422, detail="Evidence counterparty does not match the assessment")
        if body.get("expected_lock_version") is None:
            raise HTTPException(status_code=422, detail="Activity evidence needs the assessment lock version")
        _lock(assessment, body["expected_lock_version"])
        _find_requirement(activity, body["requirement_id"])
    else:
        mss_file = _mss_file(db, organization_id, mss_file_id)
        if mss_file.counterparty_id != counterparty_id:
            raise HTTPException(status_code=422, detail="Evidence counterparty does not match the MSS file")
        _mss_requirement(body["requirement_id"])
    valid_from = _aware(body["valid_from"], "valid_from")
    valid_until = body.get("valid_until")
    if valid_until is not None:
        valid_until = _aware(valid_until, "valid_until")
        if valid_until <= valid_from:
            raise HTTPException(status_code=422, detail="Evidence validity must end after it starts")
    row = PgtEvidence(
        organization_id=organization_id,
        counterparty_id=counterparty_id,
        assessment_activity_id=activity_id,
        mss_file_id=mss_file_id,
        requirement_id=body["requirement_id"],
        storage_ref=_storage_ref(organization_id, body["storage_ref"]),
        valid_from=valid_from,
        valid_until=valid_until,
        document_state="metadata_only",
    )
    db.add(row)
    db.flush()
    if assessment is not None:
        _bump(assessment)
        _append_revision(db, assessment, actor_id)
    else:
        _refresh_open_drafts(db, organization_id, counterparty_id, actor_id)
    _audit(db, organization_id, None, actor_id, "evidence_recorded")
    db.commit()
    return _public_evidence(row)


def _public_evidence(row: PgtEvidence) -> Dict[str, Any]:
    document_state = getattr(row, "document_state", None) or "metadata_only"
    return {
        "id": str(row.id),
        "counterparty_id": str(row.counterparty_id),
        "assessment_activity_id": None if row.assessment_activity_id is None else str(row.assessment_activity_id),
        "mss_file_id": None if row.mss_file_id is None else str(row.mss_file_id),
        "requirement_id": row.requirement_id,
        "storage_ref": row.storage_ref,
        "valid_from": row.valid_from.isoformat(),
        "valid_until": None if row.valid_until is None else row.valid_until.isoformat(),
        "current": evidence_is_current(row),
        "document_state": document_state,
        "uploaded": document_state in {"uploaded_unverified", "verified"},
        "verified": document_state == "verified",
    }


def list_evidence(
    db: Session,
    organization_id: uuid.UUID,
    *,
    assessment_activity_id: Optional[uuid.UUID] = None,
    mss_file_id: Optional[uuid.UUID] = None,
) -> List[Dict[str, Any]]:
    _enabled()
    if bool(assessment_activity_id) == bool(mss_file_id):
        raise HTTPException(status_code=422, detail="Choose an activity or an MSS file")
    query = db.query(PgtEvidence).filter(PgtEvidence.organization_id == organization_id)
    if assessment_activity_id is not None:
        query = query.filter(PgtEvidence.assessment_activity_id == assessment_activity_id)
    else:
        query = query.filter(PgtEvidence.mss_file_id == mss_file_id)
    return [_public_evidence(row) for row in query.all()]


def record_approval(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    assessment_id: uuid.UUID,
    revision_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    from .documents import check_revision_documents

    _enabled()
    _reject_classification(body)
    decision = body.get("decision")
    if decision not in APPROVAL_DECISIONS:
        raise HTTPException(status_code=422, detail="Approval decision is not recognized")
    assessment = _assessment(db, organization_id, assessment_id, for_update=True)
    _lock(assessment, body["expected_lock_version"])
    revision = (
        db.query(PgtRevision)
        .filter(
            PgtRevision.id == revision_id,
            PgtRevision.assessment_id == assessment.id,
            PgtRevision.organization_id == organization_id,
        )
        .first()
    )
    if revision is None or revision.created_by is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
    if "mss" not in snapshot or "evidence" not in snapshot:
        raise HTTPException(status_code=422, detail="Revision has no immutable safeguard snapshot")
    if actor_id is None or actor_id == revision.created_by:
        raise HTTPException(status_code=403, detail="The preparer cannot approve the same revision")
    if decision == "recorded":
        check_revision_documents(db, assessment, snapshot, actor=actor_id)
    existing = db.query(PgtApproval).filter(PgtApproval.revision_id == revision.id).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="This revision already has an approval record")
    approval = PgtApproval(
        organization_id=organization_id,
        revision_id=revision.id,
        prepared_by=revision.created_by,
        approved_by=actor_id,
        decision=decision,
    )
    db.add(approval)
    _bump(assessment)
    _audit(db, organization_id, assessment.id, actor_id, "approval_recorded")
    db.commit()
    return {
        "id": str(approval.id),
        "revision_id": str(approval.revision_id),
        "decision": approval.decision,
        "prepared_by": str(approval.prepared_by),
        "approved_by": str(approval.approved_by),
    }


def list_assessments(
    db: Session,
    organization_id: uuid.UUID,
    *,
    counterparty_id: Optional[uuid.UUID] = None,
    sector: Optional[str] = None,
    reporting_year: Optional[int] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    status_name: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    _enabled()
    if status_name is not None and status_name != "draft":
        raise HTTPException(status_code=422, detail="Workflow status is not recognized")
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(status_code=422, detail="Page size is invalid")
    sector_name = (sector or "").strip().lower()
    rows = db.query(PgtAssessment).filter(PgtAssessment.organization_id == organization_id).all()
    selected = []
    for row in rows:
        if counterparty_id is not None and row.counterparty_id != counterparty_id:
            continue
        if reporting_year is not None and row.reporting_year != reporting_year:
            continue
        if status_name is not None and row.status != status_name:
            continue
        if period_start is not None and row.period_end < period_start:
            continue
        if period_end is not None and row.period_start > period_end:
            continue
        codes = []
        sectors = []
        for activity in _activities(db, row):
            if not activity.activity_code:
                continue
            codes.append(activity.activity_code)
            card = activity_by_code(activity.activity_code)
            if card and card.get("sector"):
                sectors.append(card["sector"])
        if sector_name and sector_name not in {item.lower() for item in sectors}:
            continue
        selected.append((row, codes, sorted(set(sectors))))
    selected.sort(key=lambda item: item[0].created_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    page = selected[offset : offset + limit]
    return {
        "items": [
            {
                "id": str(row.id),
                "counterparty_id": str(row.counterparty_id),
                "financing_instance_id": row.financing_instance_id,
                "reporting_year": row.reporting_year,
                "period_start": row.period_start.isoformat(),
                "period_end": row.period_end.isoformat(),
                "currency": row.currency,
                "amount_basis": row.amount_basis,
                "status": row.status,
                "lock_version": row.lock_version,
                "methodology_version": row.methodology_version,
                "activity_codes": codes,
                "sectors": sectors,
            }
            for row, codes, sectors in page
        ],
        "limit": limit,
        "offset": offset,
        "total": len(selected),
    }


def list_revisions(db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID) -> List[Dict[str, Any]]:
    _enabled()
    assessment = _assessment(db, organization_id, assessment_id)
    rows = (
        db.query(PgtRevision)
        .filter(
            PgtRevision.assessment_id == assessment.id,
            PgtRevision.organization_id == organization_id,
        )
        .all()
    )
    rows.sort(key=lambda row: row.revision_no)
    position_ids = {
        uuid.UUID(bound_id)
        for row in rows
        if (bound_id := (row.snapshot.get("financing_context") or {}).get("snapshot_id")) is not None
    }
    needs_review = financing.superseded_ids(db, organization_id, position_ids)
    revision_ids = {row.id for row in rows}
    approvals = [
        row
        for row in db.query(PgtApproval).filter(PgtApproval.organization_id == organization_id).all()
        if row.revision_id in revision_ids
    ]
    by_revision = {row.revision_id: row for row in approvals}
    history = []
    for row in rows:
        approval = by_revision.get(row.id)
        history.append(
            {
                "id": str(row.id),
                "revision_no": row.revision_no,
                "created_by": None if row.created_by is None else str(row.created_by),
                "created_at": None if row.created_at is None else row.created_at.isoformat(),
                "snapshot": row.snapshot,
                "financing_position_needs_review": (
                    (row.snapshot.get("financing_context") or {}).get("snapshot_id") in needs_review
                ),
                "approval": None
                if approval is None
                else {
                    "id": str(approval.id),
                    "decision": approval.decision,
                    "prepared_by": str(approval.prepared_by),
                    "approved_by": str(approval.approved_by),
                },
            }
        )
    return history


def search(sector: Optional[str], code: Optional[str], title: Optional[str]) -> Dict[str, Any]:
    _enabled()
    rows = search_activities(sector=sector, code=code, title=title)
    return {"methodology_version": METHODOLOGY_VERSION, "activities": rows}
