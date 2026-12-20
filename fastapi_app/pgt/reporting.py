"""PGT.7 reporting payloads — local-pilot only; never official/regulatory templates.

Sources reviewed for boundary (not copied as templates):
- Pakistan Green Taxonomy 2025 (eligibility vs alignment Annex 3)
- Official PGT FAQs
- SH&SFD Circular No. 06 of 2025 (reference-guide instruction; no prescribed ratio template)
- Local docs/pgt/sources/*

Circular 06 directs banks/DFIs to use PGT as a reference for green-banking policies.
It does not prescribe an official alignment-ratio reporting template. This module
therefore emits internal Local Pilot — Not Reportable reports only.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from . import portfolio, service
from .catalogue import activity_by_code
from .classification_models import (
    PgtActivityEligibility,
    PgtActivityMeasurement,
    PgtClassificationApproval,
)
from .classification_service import classification_enabled, list_history
from .document_models import PgtDocument, PgtDocumentLink
from .documents import validity as document_validity
from .documents import _today as document_validity_today
from .evaluation.packages import SUPPORTED_ACTIVITY_CODES
from .models import (
    PgtAssessmentActivity,
    PgtActivityObjective,
    PgtMssFile,
    PgtMssResponse,
    PgtResponse,
    PgtRevision,
)


LABEL = "Local Pilot — Not Reportable"
BOUNDARY = (
    "Internal Rethink Carbon local-pilot reporting boundary. "
    "Not an official SBP Green Taxonomy disclosure. "
    "Not a regulatory alignment ratio. "
    "Pilot approvals are never official classifications."
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def assessment_report(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
) -> Dict[str, Any]:
    detail = service.get_assessment(db, organization_id, assessment_id)
    progress = service.progress(db, organization_id, assessment_id)
    activities = (
        db.query(PgtAssessmentActivity)
        .filter(
            PgtAssessmentActivity.organization_id == organization_id,
            PgtAssessmentActivity.assessment_id == assessment_id,
        )
        .all()
    )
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
    objectives_by_activity: Dict[uuid.UUID, List[str]] = {}
    for row in objectives:
        objectives_by_activity.setdefault(row.assessment_activity_id, []).append(row.objective_code)

    eligibility_rows = (
        db.query(PgtActivityEligibility)
        .filter(
            PgtActivityEligibility.organization_id == organization_id,
            PgtActivityEligibility.assessment_id == assessment_id,
        )
        .all()
    )
    eligibility_by_activity = {row.assessment_activity_id: row for row in eligibility_rows}
    measurement_rows = (
        db.query(PgtActivityMeasurement)
        .filter(
            PgtActivityMeasurement.organization_id == organization_id,
            PgtActivityMeasurement.assessment_id == assessment_id,
        )
        .all()
    )
    measurements_by_activity: Dict[uuid.UUID, List[PgtActivityMeasurement]] = {}
    for row in measurement_rows:
        measurements_by_activity.setdefault(row.assessment_activity_id, []).append(row)

    activity_ids = [a.id for a in activities]
    responses = (
        db.query(PgtResponse)
        .filter(
            PgtResponse.organization_id == organization_id,
            PgtResponse.assessment_activity_id.in_(activity_ids),
        )
        .all()
        if activity_ids
        else []
    )
    responses_by_activity: Dict[uuid.UUID, List[PgtResponse]] = {}
    for row in responses:
        responses_by_activity.setdefault(row.assessment_activity_id, []).append(row)

    history = (
        list_history(db, organization_id, assessment_id, activity_id=None)
        if classification_enabled()
        else {"items": []}
    )

    links = (
        db.query(PgtDocumentLink)
        .filter(
            PgtDocumentLink.organization_id == organization_id,
            PgtDocumentLink.assessment_id == assessment_id,
            PgtDocumentLink.unlinked_at.is_(None),
        )
        .all()
    )
    doc_ids = [link.document_id for link in links]
    docs = (
        db.query(PgtDocument)
        .filter(PgtDocument.organization_id == organization_id, PgtDocument.id.in_(doc_ids))
        .all()
        if doc_ids
        else []
    )
    docs_by_id = {row.id: row for row in docs}
    today = document_validity_today()
    evidence_register = []
    for link in links:
        doc = docs_by_id.get(link.document_id)
        if doc is None:
            continue
        evidence_register.append(
            {
                "document_id": str(doc.id),
                "filename": doc.original_filename,
                "category": doc.category,
                "requirement_id": link.requirement_id,
                "assessment_activity_id": str(link.assessment_activity_id) if link.assessment_activity_id else None,
                "review_status": doc.review_status,
                "scan_status": doc.scan_status,
                "validity": document_validity(doc, today),
                "issue_date": doc.issue_date.isoformat() if doc.issue_date else None,
                "expiry_date": doc.expiry_date.isoformat() if doc.expiry_date else None,
                "confidential": True,
                "content_omitted": True,
            }
        )

    revisions = (
        db.query(PgtRevision)
        .filter(
            PgtRevision.organization_id == organization_id,
            PgtRevision.assessment_id == assessment_id,
        )
        .all()
    )
    latest_revision = max(revisions, key=lambda row: row.revision_no) if revisions else None

    activity_sections = []
    outstanding_requirements: List[Dict[str, Any]] = []
    for activity in activities:
        code = (activity.activity_code or "transversal").upper()
        card = activity_by_code(code) if activity.activity_code else None
        elig = eligibility_by_activity.get(activity.id)
        meas = measurements_by_activity.get(activity.id, [])
        activity_responses = responses_by_activity.get(activity.id, [])

        screening = []
        generic_dnsh = []
        specific_dnsh = []
        for resp in activity_responses:
            rid = resp.requirement_id or ""
            entry = {
                "requirement_id": rid,
                "state": resp.state,
                "answer_type": resp.answer_type,
                "boolean_value": resp.boolean_value,
                "numeric_value": None if resp.numeric_value is None else str(resp.numeric_value),
                "unit": resp.unit,
                "text_value": resp.text_value,
            }
            if ":criterion:green:" in rid or ":criterion:amber:" in rid or ":screening:" in rid:
                screening.append(entry)
            elif ":generic_dnsh:" in rid or ":dnsh:generic:" in rid:
                generic_dnsh.append(entry)
            elif ":specific_dnsh:" in rid or ":dnsh:specific:" in rid:
                specific_dnsh.append(entry)
            if resp.state in {"not_answered", "insufficient_evidence", "non_compliant", "open"}:
                outstanding_requirements.append(
                    {
                        "activity_code": code,
                        "requirement_id": rid,
                        "state": resp.state,
                    }
                )

        proposals = [item for item in (history.get("items") or []) if item.get("assessment_activity_id") == str(activity.id)]
        activity_sections.append(
            {
                "activity_id": str(activity.id),
                "activity_code": code,
                "sector": (card or {}).get("sector"),
                "title": (card or {}).get("title") or (card or {}).get("name"),
                "line_role": activity.line_role,
                "allocation_share": None if activity.allocation_share is None else str(activity.allocation_share),
                "allocation_amount": None if activity.allocation_amount is None else str(activity.allocation_amount),
                "objectives": objectives_by_activity.get(activity.id, []),
                "in_classification_allowlist": code in SUPPORTED_ACTIVITY_CODES,
                "eligibility": None
                if elig is None
                else {
                    "activity_description": elig.activity_description,
                    "technology_project_type": elig.technology_project_type,
                    "financed_purpose": elig.financed_purpose,
                    "applicable_scope": elig.applicable_scope,
                    "confirmations": {
                        "activity_description_confirmed": elig.activity_description_confirmed,
                        "technology_matches_card": elig.technology_matches_card,
                        "financed_purpose_in_scope": elig.financed_purpose_in_scope,
                        "applicable_scope_confirmed": elig.applicable_scope_confirmed,
                    },
                    "reviewer_confirmed": elig.reviewer_confirmed,
                    "evidence_document_ids": list(elig.evidence_document_ids or []),
                },
                "technical_screening": screening,
                "generic_dnsh": generic_dnsh,
                "specific_dnsh": specific_dnsh,
                "measurements": [
                    {
                        "requirement_id": row.requirement_id,
                        "measured_value": None if row.measured_value is None else str(row.measured_value),
                        "unit": row.unit,
                        "metric": row.metric,
                        "measurement_boundary": row.measurement_boundary,
                        "reporting_period_start": row.reporting_period_start.isoformat() if row.reporting_period_start else None,
                        "reporting_period_end": row.reporting_period_end.isoformat() if row.reporting_period_end else None,
                        "reporting_period_matched": row.reporting_period_matched,
                        "context_confirmed": row.context_confirmed,
                        "reviewer_confirmed": row.reviewer_confirmed,
                        "uses_pcaf_attributed_emissions": row.uses_pcaf_attributed_emissions,
                    }
                    for row in meas
                ],
                "classification_history": proposals,
            }
        )

    mss_file = (
        db.query(PgtMssFile)
        .filter(
            PgtMssFile.organization_id == organization_id,
            PgtMssFile.counterparty_id == uuid.UUID(str(detail["counterparty_id"])),
            PgtMssFile.methodology_version == detail.get("methodology_version"),
        )
        .first()
    )
    mss_section = []
    if mss_file is not None:
        for row in (
            db.query(PgtMssResponse)
            .filter(
                PgtMssResponse.organization_id == organization_id,
                PgtMssResponse.mss_file_id == mss_file.id,
            )
            .all()
        ):
            mss_section.append(
                {
                    "requirement_id": row.requirement_id,
                    "state": row.state,
                    "answer_type": row.answer_type,
                    "boolean_value": row.boolean_value,
                    "text_value": row.text_value,
                }
            )

    history_items = history.get("items") or []
    # Latest proposal per activity (history is newest-first) for PDF summary.
    current_by_activity: Dict[str, Dict[str, Any]] = {}
    for item in history_items:
        activity_key = item.get("assessment_activity_id") or item.get("activity_code") or ""
        if not activity_key or activity_key in current_by_activity:
            continue
        current_by_activity[activity_key] = item
    current_classifications = [
        {
            "activity_code": item.get("activity_code"),
            "assessment_activity_id": item.get("assessment_activity_id"),
            "proposal_id": item.get("id"),
            "status": item.get("status"),
            "proposed_outcome": item.get("proposed_outcome"),
            "package_version": item.get("package_version"),
            "engine_version": item.get("engine_version"),
            "reportable": False,
            "official": False,
            "label": LABEL,
        }
        for item in current_by_activity.values()
    ]
    # Single-line summary for PDF borrower/financing table when one current proposal exists.
    primary_current = current_classifications[0] if len(current_classifications) == 1 else None
    if primary_current is None and current_classifications:
        statuses = sorted({row.get("status") or "—" for row in current_classifications})
        outcomes = sorted({row.get("proposed_outcome") or "—" for row in current_classifications})
        classification_summary = {
            "status": ", ".join(statuses),
            "proposed_outcome": ", ".join(outcomes),
            "activity_count": len(current_classifications),
        }
    elif primary_current is not None:
        classification_summary = {
            "status": primary_current.get("status"),
            "proposed_outcome": primary_current.get("proposed_outcome"),
            "activity_code": primary_current.get("activity_code"),
            "activity_count": 1,
        }
    else:
        classification_summary = {
            "status": None,
            "proposed_outcome": None,
            "activity_count": 0,
        }

    # Context evidence used by classification/eligibility when no PgtDocumentLink rows exist.
    context_evidence_references: List[Any] = []
    proposal_ids = [uuid.UUID(str(item["id"])) for item in history_items if item.get("id")]
    approvals_by_proposal: Dict[str, PgtClassificationApproval] = {}
    if proposal_ids:
        for row in (
            db.query(PgtClassificationApproval)
            .filter(
                PgtClassificationApproval.organization_id == organization_id,
                PgtClassificationApproval.proposal_id.in_(proposal_ids),
            )
            .all()
        ):
            approvals_by_proposal[str(row.proposal_id)] = row
    for item in history_items:
        for ref in item.get("evidence_refs") or []:
            context_evidence_references.append(
                {
                    "source": "proposal_evidence_refs",
                    "activity_code": item.get("activity_code"),
                    "proposal_id": item.get("id"),
                    "reference": ref,
                }
            )
        approval = item.get("approval") or {}
        approval_refs = list(approval.get("evidence_references") or [])
        if not approval_refs:
            approval_row = approvals_by_proposal.get(str(item.get("id") or ""))
            if approval_row is not None:
                approval_refs = list(approval_row.evidence_references or [])
        for ref in approval_refs:
            context_evidence_references.append(
                {
                    "source": "approval_evidence_references",
                    "activity_code": item.get("activity_code"),
                    "proposal_id": item.get("id"),
                    "reference": ref,
                }
            )
    for activity in activity_sections:
        elig = activity.get("eligibility") or {}
        for doc_id in elig.get("evidence_document_ids") or []:
            context_evidence_references.append(
                {
                    "source": "eligibility_evidence_document_ids",
                    "activity_code": activity.get("activity_code"),
                    "reference": doc_id,
                }
            )

    return {
        "report_type": "individual_assessment",
        "local_pilot": True,
        "reportable": False,
        "official": False,
        "label": LABEL,
        "reporting_boundary": BOUNDARY,
        "generated_at": _now(),
        "brand": "Rethink Carbon",
        "borrower_and_financing": {
            "assessment_id": detail["id"],
            "counterparty_id": detail["counterparty_id"],
            "financing_instance_id": detail["financing_instance_id"],
            "financing_facility_id": detail.get("financing_facility_id"),
            "financing_snapshot_id": detail.get("financing_snapshot_id"),
            "reporting_year": detail["reporting_year"],
            "period_start": detail["period_start"],
            "period_end": detail["period_end"],
            "currency": detail["currency"],
            "amount_basis": detail["amount_basis"],
            "status": detail["status"],
        },
        "classification": {
            "label": LABEL,
            "reportable": False,
            "official": False,
            "current": current_classifications,
            "summary": classification_summary,
        },
        "economic_activities": activity_sections,
        "minimum_social_safeguards": mss_section,
        "progress": progress,
        "outstanding_requirements": outstanding_requirements,
        "methodology_limitations": [
            "Classification outcomes are local-pilot only and not reportable.",
            "Unsupported catalogue activities outside the classification allowlist cannot receive positive alignment.",
            "Quantitative measurement context is required where activity cards specify intensity thresholds.",
            "Evidence expiry, rejection, or supersession can invalidate current positive applicability without an assessment edit.",
        ],
        "evidence_register": evidence_register,
        "context_evidence_references": context_evidence_references,
        "source_references": [
            "docs/pgt/sources/PGT 2025.pdf",
            "docs/pgt/sources/PGT FAQ.pdf",
            "docs/pgt/sources/SH_SFD_Circular_No_06.pdf",
            "docs/pgt/PGT_5A_CLASSIFICATION_METHODOLOGY.md",
            "docs/pgt/PGT_6_PORTFOLIO_METHODOLOGY.md",
            "docs/pgt/PGT_7_REPORTING_EXPORTS.md",
        ],
        "versions": {
            "methodology_version": detail.get("methodology_version"),
            "latest_revision_no": latest_revision.revision_no if latest_revision else None,
            "latest_revision_id": str(latest_revision.id) if latest_revision else None,
            "engine_versions": sorted(
                {
                    item.get("engine_version")
                    for item in history_items
                    if item.get("engine_version")
                }
            ),
            "package_versions": sorted(
                {
                    item.get("package_version")
                    for item in history_items
                    if item.get("package_version")
                }
            ),
        },
        "proposed_classification_and_approvals": history_items,
        "disclaimer": (
            "LOCAL PILOT — NOT REPORTABLE. Do not present these results as official SBP "
            "Green Taxonomy classifications or regulatory alignment ratios."
        ),
    }


def portfolio_report(
    db: Session,
    organization_id: uuid.UUID,
    *,
    reporting_year: int,
    currency: str,
    amount_basis: str = "outstanding_financing",
    period_start=None,
    period_end=None,
    exclude_synthetic_walkthrough: bool = True,
    exclude_extreme_amounts: bool = True,
) -> Dict[str, Any]:
    overview = portfolio.portfolio_overview(
        db,
        organization_id,
        reporting_year=reporting_year,
        currency=currency,
        amount_basis=amount_basis,
        period_start=period_start,
        period_end=period_end,
        exclude_synthetic_walkthrough=exclude_synthetic_walkthrough,
        exclude_extreme_amounts=exclude_extreme_amounts,
    )
    return {
        "report_type": "portfolio",
        "local_pilot": True,
        "reportable": False,
        "official": False,
        "label": LABEL,
        "reporting_boundary": BOUNDARY,
        "generated_at": _now(),
        "brand": "Rethink Carbon",
        "filters": overview["filters"],
        "financing": overview["financing"],
        "assessment_coverage": {
            "assessments": overview["assessments"],
            "coverage_ratio": overview["financing"]["coverage_ratio"],
            "note": "Internal coverage of assessed facilities vs selected financing perimeter — not a regulatory alignment ratio.",
        },
        "classification_local_pilot": overview["classification_local_pilot"],
        "sector_breakdown": overview["sector_breakdown"],
        "activity_breakdown": overview["activity_breakdown"],
        "financing_reconciliation": overview["reconciliation"],
        "outstanding_assessments_and_evidence": overview["outstanding"],
        "data_quality_limitations": {
            **overview["data_quality"],
            "limitations": [
                "Classification-derived totals require outstanding financing basis.",
                "Currencies are never mixed; FX conversion is not supported.",
                "Stale approvals are never resurrected from older non-stale proposals.",
                "Allocation conflicts are surfaced and excluded from classification attribution.",
                "Synthetic walkthrough and synthetic/test fixture provenance are excluded by default (not by amount threshold).",
                "Internal coverage metrics must not be disclosed as official SBP alignment ratios.",
            ],
        },
        "methodology_and_boundary": {
            "methodology_ref": overview["methodology_ref"],
            "integrity_ref": overview.get("integrity_ref"),
            "reporting_ref": "docs/pgt/PGT_7_REPORTING_EXPORTS.md",
            "sources_reviewed": [
                "Pakistan Green Taxonomy 2025 — eligibility/alignment (Annex 3)",
                "Official PGT FAQs",
                "SH&SFD Circular No. 06 of 2025 — reference-guide instruction only",
            ],
            "official_template_invented": False,
            "boundary": BOUNDARY,
        },
        "assessment_identifiers": [
            row["assessment_id"] for row in overview.get("assessment_drilldown") or []
        ],
        "disclaimer": (
            "LOCAL PILOT — NOT REPORTABLE. Portfolio classification buckets are internal "
            "analytics only and must not be described as regulatory alignment ratios."
        ),
        "overview_echo": {
            "financing_total": overview["financing"]["total"],
            "approved_green": overview["classification_local_pilot"].get("approved_green"),
            "reconciliation_balanced": overview["reconciliation"]["balanced"],
        },
    }
