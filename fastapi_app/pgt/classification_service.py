"""PGT.5C local-pilot classification persistence. Not reportable / not official.

Gated by PGT_CLASSIFICATION_ENABLED=1. Client classification outcomes and
reviewed=true flags are never trusted as authorization.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from .classification_models import (
    PgtActivityEligibility,
    PgtActivityMeasurement,
    PgtClassificationApproval,
    PgtClassificationProposal,
    PgtIndicativeClassification,
)
from .document_models import PgtDocument, PgtDocumentLink
from .evaluation.approval import ApprovalRejected, ReviewerIdentity, approve_classification_proposal
from .evaluation.classification import (
    CANDIDATE_VERSION,
    ENGINE_VERSION,
    METHODOLOGY_VERSION,
    PRIORITY_CLASSIFIABLE,
    ClassificationEngine,
)
from .evaluation.local_numeric import LOCAL_MANDATORY_NUMERIC
from .evaluation.packages import PACKAGE_VERSION, SUPPORTED_ACTIVITY_CODES
from .evaluation.pilots import load_pilot_definitions
from .models import PgtAssessment, PgtRevision

CLASSIFIABLE_CODES = frozenset(PRIORITY_CLASSIFIABLE)  # E1, E2, E4
OPEN_PROPOSAL_STATUSES = frozenset(
    {"draft_proposal", "submitted_for_review", "approved_local_pilot", "returned_for_revision"}
)

_AFFIRMATIVE_SELECTIONS = frozenset(
    {
        "yes",
        "true",
        "met",
        "satisfied",
        "compliant",
        "pass",
        "affirmative",
    }
)


def classification_enabled() -> bool:
    from .isolated_guards import classification_pilot_allowed

    return classification_pilot_allowed()


def require_classification_enabled() -> None:
    if not classification_enabled():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Local-pilot classification is not available",
        )


def indicative_classification_enabled() -> bool:
    from .isolated_guards import indicative_classification_allowed
    return indicative_classification_allowed()


def require_indicative_classification_enabled() -> None:
    if not indicative_classification_enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Indicative classification is not available")


def require_classification_inputs_enabled() -> None:
    """Allow questionnaire context editing under either enabled evaluation mode."""
    if not classification_enabled() and not indicative_classification_enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Classification inputs are not available")


def _hash_payload(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _document_covers_period(
    doc: PgtDocument,
    period_start: date,
    period_end: date,
) -> bool:
    if doc.period_start is None or doc.period_end is None:
        return False
    return doc.period_start <= period_start and doc.period_end >= period_end


def _linked_docs_for_requirement(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    requirement_id: str,
) -> List[PgtDocument]:
    links = (
        db.query(PgtDocumentLink)
        .filter(
            PgtDocumentLink.organization_id == organization_id,
            PgtDocumentLink.assessment_id == assessment_id,
            PgtDocumentLink.assessment_activity_id == activity_id,
            PgtDocumentLink.requirement_id == requirement_id,
            PgtDocumentLink.unlinked_at.is_(None),
        )
        .all()
    )
    docs: List[PgtDocument] = []
    for link in links:
        doc = (
            db.query(PgtDocument)
            .filter(
                PgtDocument.id == link.document_id,
                PgtDocument.organization_id == organization_id,
            )
            .first()
        )
        if doc is not None:
            docs.append(doc)
    return docs


def _measurement_for_requirement(
    snapshot: Mapping[str, Any],
    activity_id: uuid.UUID,
    requirement_id: str,
) -> Dict[str, Any]:
    """Load explicit measurement context for one requirement from the revision snapshot."""
    by_activity = snapshot.get("measurement_by_activity") or {}
    rows = by_activity.get(str(activity_id)) or []
    for row in rows:
        if row.get("requirement_id") == requirement_id:
            return dict(row)
    # Flat list fallback.
    for row in snapshot.get("measurement_contexts") or []:
        if str(row.get("assessment_activity_id") or "") == str(activity_id) and row.get("requirement_id") == requirement_id:
            return dict(row)
    return {}


def _apply_measurement_context(
    data: Dict[str, Any],
    measurement: Mapping[str, Any],
    *,
    activity_code: str,
    requirement_id: str,
    indicative: bool = False,
) -> Dict[str, Any]:
    """Merge reviewed measurement context. Document period coverage alone never validates measurement."""
    pilot_id = f"numeric:{requirement_id}"
    pilots = load_pilot_definitions()
    if pilot_id in pilots:
        pilot = pilots[pilot_id]
        data.setdefault("metric", pilot.get("metric"))
        data.setdefault("activity_code", pilot.get("activity_code") or activity_code)
        for condition in pilot.get("typed_conditions") or []:
            if condition.get("type") == "applicability_flag":
                data.setdefault(condition["key"], condition.get("value", True))
    elif requirement_id in LOCAL_MANDATORY_NUMERIC:
        contract = LOCAL_MANDATORY_NUMERIC[requirement_id]
        data.setdefault("metric", contract.get("metric"))
        data.setdefault("activity_code", contract.get("activity_code") or activity_code)
        data.setdefault("unit", contract.get("unit"))
        data.setdefault("measurement_boundary", contract.get("measurement_boundary"))

    if measurement.get("measured_value") is not None:
        data["measured_value"] = measurement.get("measured_value")
    if measurement.get("unit"):
        data["unit"] = measurement.get("unit")
    if measurement.get("metric"):
        data["metric"] = measurement.get("metric")
    if measurement.get("measurement_boundary"):
        data["measurement_boundary"] = measurement.get("measurement_boundary")
    if measurement.get("activity_code"):
        data["activity_code"] = measurement.get("activity_code")

    data["uses_pcaf_attributed_emissions"] = bool(measurement.get("uses_pcaf_attributed_emissions") or False)

    evidence_ids = measurement.get("evidence_document_ids") or []
    reviewer_ok = measurement.get("reviewer_confirmed") is True
    has_boundary = bool(str(measurement.get("measurement_boundary") or "").strip())
    has_period = bool(measurement.get("reporting_period_start") and measurement.get("reporting_period_end"))
    has_evidence = isinstance(evidence_ids, list) and len(evidence_ids) > 0
    substantive = has_boundary and has_period and (indicative or (reviewer_ok and has_evidence))

    # context_confirmed / reporting_period_matched only when substantive reviewed context exists.
    if substantive and measurement.get("context_confirmed") is True:
        data["context_confirmed"] = True
    elif measurement.get("context_confirmed") is False:
        data["context_confirmed"] = False
    # else leave unset → insufficient_information

    if substantive and measurement.get("reporting_period_matched") is True:
        data["reporting_period_matched"] = True
    elif measurement.get("reporting_period_matched") is False:
        data["reporting_period_matched"] = False

    return data


def _map_response_to_input(
    response: Mapping[str, Any],
    *,
    activity_code: str,
    period_start: Optional[date],
    period_end: Optional[date],
    linked_docs: Optional[List[PgtDocument]] = None,
    measurement: Optional[Mapping[str, Any]] = None,
    indicative: bool = False,
) -> Optional[Dict[str, Any]]:
    """Map a saved snapshot response into ClassificationEngine requirement inputs."""
    del period_start, period_end, linked_docs  # period/doc coverage alone must not validate measurement
    state = (response.get("state") or "").strip().lower()
    answer_type = (response.get("answer_type") or "").strip().lower()
    requirement_id = response.get("requirement_id") or ""

    if state in {"unanswered", ""}:
        return None

    if state == "pending_evidence":
        if not indicative:
            return {"pending_evidence": True}
        has_saved_answer = any(
            response.get(key) is not None
            for key in ("numeric_value", "boolean_value")
        ) or any(str(response.get(key) or "").strip() for key in ("selection_value", "text_value"))
        if not has_saved_answer:
            return {}
        response = {**response, "state": ""}

    if state in {"insufficient_information"}:
        return {}

    # Numeric pilots — measurement validity requires explicit reviewed measurement context.
    if answer_type == "numeric" or response.get("numeric_value") is not None:
        data: Dict[str, Any] = {
            "measured_value": response.get("numeric_value"),
            "unit": response.get("unit"),
            "uses_pcaf_attributed_emissions": False,
        }
        return _apply_measurement_context(
            data,
            measurement or {},
            activity_code=activity_code,
            requirement_id=requirement_id,
            indicative=indicative,
        )

    if answer_type == "boolean" or response.get("boolean_value") is not None:
        return {"boolean_value": bool(response.get("boolean_value"))}

    # Qualitative / selection / text answers → reviewed_qualitative_met when affirmative, else false.
    if response.get("boolean_value") is not None:
        return {"reviewed_qualitative_met": bool(response.get("boolean_value"))}

    selection = (response.get("selection_value") or "").strip().lower()
    if selection:
        if selection in _AFFIRMATIVE_SELECTIONS:
            return {"reviewed_qualitative_met": True}
        if selection in {"no", "false", "not_met", "failed", "non_compliant", "negative"}:
            return {"reviewed_qualitative_met": False}
        # Unknown selection is not treated as met.
        return {"reviewed_qualitative_met": False}

    text_value = (response.get("text_value") or "").strip()
    if text_value:
        # Free text alone is not automatic pass — require explicit affirmative states.
        if state in {"compliant", "met", "satisfied"}:
            return {"reviewed_qualitative_met": True}
        if state in {"non_compliant", "not_met"}:
            return {"reviewed_qualitative_met": False}
        return {"judgement_provided": True, "user_assertion": state or "recorded"}

    if state in {"compliant", "met", "satisfied"}:
        return {"reviewed_qualitative_met": True}
    if state in {"non_compliant", "not_met"}:
        return {"reviewed_qualitative_met": False}

    return {"pending_evidence": True} if state == "pending_evidence" else {}


def derive_requirement_inputs_from_snapshot(
    db: Session,
    *,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    activity_code: str,
    snapshot: Mapping[str, Any],
    indicative: bool = False,
) -> Dict[str, Dict[str, Any]]:
    period_start = _parse_date(snapshot.get("period_start"))
    period_end = _parse_date(snapshot.get("period_end"))
    inputs: Dict[str, Dict[str, Any]] = {}

    for response in snapshot.get("responses") or []:
        if str(response.get("assessment_activity_id") or "") != str(activity_id):
            # Generic DNSH answers may be stored on the activity; accept matching activity only.
            # Also accept responses without activity id only if requirement is generic-dnsh.
            rid = response.get("requirement_id") or ""
            if not rid.startswith("pgt2025:generic-dnsh:"):
                continue
            if response.get("assessment_activity_id") and str(response.get("assessment_activity_id")) != str(activity_id):
                continue
        rid = response.get("requirement_id")
        if not rid:
            continue
        linked = _linked_docs_for_requirement(db, organization_id, assessment_id, activity_id, rid)
        mapped = _map_response_to_input(
            response,
            activity_code=activity_code,
            period_start=period_start,
            period_end=period_end,
            linked_docs=linked,
            measurement=_measurement_for_requirement(snapshot, activity_id, rid),
            indicative=indicative,
        )
        if mapped is not None:
            inputs[rid] = mapped

    # Overlay local mandatory numeric measurement contexts (e.g. E11) even when the
    # questionnaire answer was qualitative — measurement is authoritative.
    for rid in LOCAL_MANDATORY_NUMERIC:
        meas = _measurement_for_requirement(snapshot, activity_id, rid)
        if not meas:
            # Also pull from persisted measurement rows embedded under snapshot measurements.
            continue
        if meas.get("measured_value") is None and not meas.get("unit"):
            continue
        base = dict(inputs.get(rid) or {})
        # Strip qualitative bypass keys when measurement is present.
        base.pop("reviewed_qualitative_met", None)
        inputs[rid] = _apply_measurement_context(
            base,
            meas,
            activity_code=activity_code,
            requirement_id=rid,
            indicative=indicative,
        )

    # MSS responses from snapshot.
    mss_block = snapshot.get("mss") or {}
    for response in mss_block.get("responses") or []:
        rid = response.get("requirement_id")
        if not rid:
            continue
        mapped = _map_response_to_input(
            response,
            activity_code=activity_code,
            period_start=period_start,
            period_end=period_end,
            linked_docs=None,
            indicative=indicative,
        )
        if mapped is not None:
            inputs[rid] = mapped

    return inputs


def derive_eligibility_context(
    snapshot: Mapping[str, Any], activity: Mapping[str, Any], *, indicative: bool = False
) -> Dict[str, Any]:
    """Eligibility from explicit stored fields only — never from activity/financing selection alone."""
    import re

    activity_id = str(activity.get("id") or "")
    activity_code = str(activity.get("activity_code") or "").strip().upper()
    by_activity = snapshot.get("eligibility_by_activity") or {}
    eligibility = (
        activity.get("eligibility_context")
        or by_activity.get(activity_id)
        or snapshot.get("eligibility_context")
        or {}
    )
    ctx: Dict[str, Any] = {}
    if indicative:
        ctx["evidence_verification_pending"] = True

    texts_present = all(
        str(eligibility.get(key) or "").strip()
        for key in (
            "activity_description",
            "technology_project_type",
            "financed_purpose",
            "applicable_scope",
        )
    )
    evidence_ids = eligibility.get("evidence_document_ids") or []
    evidence_present = isinstance(evidence_ids, list) and len(evidence_ids) > 0
    reviewer_ok = eligibility.get("reviewer_confirmed") is True
    substantive = texts_present and (indicative or (evidence_present and reviewer_ok))

    for key in (
        "activity_description_confirmed",
        "technology_matches_card",
        "financed_purpose_in_scope",
        "applicable_scope_confirmed",
    ):
        if key not in eligibility:
            continue
        value = eligibility[key]
        # True only when substantive reviewed eligibility context is present.
        if value is True and substantive:
            ctx[key] = True
        elif value is False:
            ctx[key] = False
        elif value is True and not substantive:
            ctx[key] = False
        # None / absent left unset → undetermined

    # Never elevate reviewed alone; surface for engine rejection path.
    if eligibility.get("reviewed") is True and not any(ctx.get(k) is True for k in (
        "activity_description_confirmed",
        "technology_matches_card",
        "financed_purpose_in_scope",
        "applicable_scope_confirmed",
    )):
        ctx["reviewed"] = True

    # Assessment period for pathway sunset windows (e.g. T8 Amber until 2030).
    period_end = snapshot.get("period_end")
    if period_end:
        ctx["assessment_period_end"] = str(period_end)[:10]
        ctx["period_end"] = str(period_end)[:10]

    # Pass through explicit E10 parent linkage when present (tests / structured contexts).
    if eligibility.get("qualifying_parent_activity_code"):
        ctx["qualifying_parent_activity_code"] = str(
            eligibility.get("qualifying_parent_activity_code")
        ).strip().upper()
    if eligibility.get("storage_linked_to_taxonomy_eligible_parent") is True:
        ctx["storage_linked_to_taxonomy_eligible_parent"] = True
    if evidence_present:
        ctx["evidence_document_ids"] = list(evidence_ids)

    # E10 without schema migration: parse reviewed technology/scope text for parent code.
    if activity_code == "E10" and substantive:
        blob = " ".join(
            [
                str(eligibility.get("technology_project_type") or ""),
                str(eligibility.get("applicable_scope") or ""),
                str(eligibility.get("financed_purpose") or ""),
                str(eligibility.get("reviewer_note") or ""),
            ]
        )
        match = re.search(
            r"(?:qualifying\s+)?parent\s+activity\s*[:#]?\s*([A-Za-z]{1,4}\d{1,2})\b",
            blob,
            flags=re.IGNORECASE,
        )
        if match and not ctx.get("qualifying_parent_activity_code"):
            ctx["qualifying_parent_activity_code"] = match.group(1).upper()
        linked_phrases = (
            "linked to taxonomy-eligible",
            "storage linked to",
            "serves taxonomy-eligible",
            "supports taxonomy-eligible",
        )
        if any(p in blob.lower() for p in linked_phrases) or eligibility.get(
            "storage_linked_to_taxonomy_eligible_parent"
        ):
            ctx["storage_linked_to_taxonomy_eligible_parent"] = True

    return ctx


def _public_eligibility(row: PgtActivityEligibility) -> Dict[str, Any]:
    return {
        "assessment_id": str(row.assessment_id),
        "assessment_activity_id": str(row.assessment_activity_id),
        "activity_description": row.activity_description or "",
        "technology_project_type": row.technology_project_type or "",
        "financed_purpose": row.financed_purpose or "",
        "applicable_scope": row.applicable_scope or "",
        "activity_description_confirmed": bool(row.activity_description_confirmed),
        "technology_matches_card": bool(row.technology_matches_card),
        "financed_purpose_in_scope": bool(row.financed_purpose_in_scope),
        "applicable_scope_confirmed": bool(row.applicable_scope_confirmed),
        "evidence_document_ids": list(row.evidence_document_ids or []),
        "reviewer_confirmed": bool(row.reviewer_confirmed),
        "reviewer_note": row.reviewer_note,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _public_measurement(row: PgtActivityMeasurement) -> Dict[str, Any]:
    return {
        "assessment_id": str(row.assessment_id),
        "assessment_activity_id": str(row.assessment_activity_id),
        "requirement_id": row.requirement_id,
        "measured_value": None if row.measured_value is None else str(row.measured_value),
        "unit": row.unit,
        "metric": row.metric,
        "measurement_boundary": row.measurement_boundary,
        "reporting_period_start": row.reporting_period_start.isoformat() if row.reporting_period_start else None,
        "reporting_period_end": row.reporting_period_end.isoformat() if row.reporting_period_end else None,
        "reporting_period_matched": bool(row.reporting_period_matched),
        "context_confirmed": bool(row.context_confirmed),
        "uses_pcaf_attributed_emissions": bool(row.uses_pcaf_attributed_emissions),
        "evidence_document_ids": list(row.evidence_document_ids or []),
        "reviewer_confirmed": bool(row.reviewer_confirmed),
        "reviewer_note": row.reviewer_note,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def snapshot_eligibility_and_measurement(db: Session, assessment: PgtAssessment) -> Dict[str, Any]:
    """Embed eligibility + measurement rows into a revision snapshot."""
    eligibility_rows = (
        db.query(PgtActivityEligibility)
        .filter(
            PgtActivityEligibility.assessment_id == assessment.id,
            PgtActivityEligibility.organization_id == assessment.organization_id,
        )
        .all()
    )
    measurement_rows = (
        db.query(PgtActivityMeasurement)
        .filter(
            PgtActivityMeasurement.assessment_id == assessment.id,
            PgtActivityMeasurement.organization_id == assessment.organization_id,
        )
        .all()
    )
    eligibility_by_activity: Dict[str, Any] = {}
    for row in eligibility_rows:
        payload = _public_eligibility(row)
        eligibility_by_activity[str(row.assessment_activity_id)] = payload
    measurement_by_activity: Dict[str, List[Dict[str, Any]]] = {}
    measurement_contexts: List[Dict[str, Any]] = []
    for row in measurement_rows:
        payload = _public_measurement(row)
        measurement_contexts.append(payload)
        measurement_by_activity.setdefault(str(row.assessment_activity_id), []).append(payload)
    # Also attach onto activities list when present in public_assessment shape.
    return {
        "eligibility_by_activity": eligibility_by_activity,
        "measurement_by_activity": measurement_by_activity,
        "measurement_contexts": measurement_contexts,
    }


def get_eligibility(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
) -> Dict[str, Any]:
    require_classification_inputs_enabled()
    from . import service as pgt

    assessment = pgt._assessment(db, organization_id, assessment_id)
    pgt._activity_for(db, assessment, activity_id)
    row = (
        db.query(PgtActivityEligibility)
        .filter(
            PgtActivityEligibility.assessment_activity_id == activity_id,
            PgtActivityEligibility.organization_id == organization_id,
        )
        .first()
    )
    if row is None:
        return {
            "assessment_id": str(assessment_id),
            "assessment_activity_id": str(activity_id),
            "activity_description": "",
            "technology_project_type": "",
            "financed_purpose": "",
            "applicable_scope": "",
            "activity_description_confirmed": False,
            "technology_matches_card": False,
            "financed_purpose_in_scope": False,
            "applicable_scope_confirmed": False,
            "evidence_document_ids": [],
            "reviewer_confirmed": False,
            "reviewer_note": None,
            "updated_at": None,
        }
    return _public_eligibility(row)


def save_eligibility(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: Mapping[str, Any],
    *,
    actor_can_approve: bool = False,
) -> Dict[str, Any]:
    require_classification_inputs_enabled()
    from . import service as pgt

    assessment = pgt._assessment(db, organization_id, assessment_id)
    pgt._lock(assessment, body["expected_lock_version"])
    pgt._activity_for(db, assessment, activity_id)

    evidence_ids = body.get("evidence_document_ids") or []
    if not isinstance(evidence_ids, list):
        raise HTTPException(status_code=422, detail="evidence_document_ids must be a list")

    requested_reviewer = bool(body.get("reviewer_confirmed"))
    if requested_reviewer and not actor_can_approve:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reviewer confirmation requires authenticated approve permission",
        )

    row = (
        db.query(PgtActivityEligibility)
        .filter(
            PgtActivityEligibility.assessment_activity_id == activity_id,
            PgtActivityEligibility.organization_id == organization_id,
        )
        .first()
    )
    next_fields = {
        "activity_description": str(body.get("activity_description") or "").strip(),
        "technology_project_type": str(body.get("technology_project_type") or "").strip(),
        "financed_purpose": str(body.get("financed_purpose") or "").strip(),
        "applicable_scope": str(body.get("applicable_scope") or "").strip(),
        "activity_description_confirmed": bool(body.get("activity_description_confirmed")),
        "technology_matches_card": bool(body.get("technology_matches_card")),
        "financed_purpose_in_scope": bool(body.get("financed_purpose_in_scope")),
        "applicable_scope_confirmed": bool(body.get("applicable_scope_confirmed")),
        "evidence_document_ids": [str(item) for item in evidence_ids],
    }
    material_keys = (
        "activity_description",
        "technology_project_type",
        "financed_purpose",
        "applicable_scope",
        "activity_description_confirmed",
        "technology_matches_card",
        "financed_purpose_in_scope",
        "applicable_scope_confirmed",
        "evidence_document_ids",
    )
    material_changed = False
    if row is not None:
        for key in material_keys:
            prior = getattr(row, key)
            if key == "evidence_document_ids":
                prior = [str(item) for item in (prior or [])]
            if prior != next_fields[key]:
                material_changed = True
                break
    if actor_can_approve and requested_reviewer and not material_changed:
        reviewer_confirmed = True
        reviewer_note = (str(body["reviewer_note"]).strip() if body.get("reviewer_note") else None)
    elif actor_can_approve and requested_reviewer and material_changed:
        # Approver may re-confirm after reviewing the changed inputs in the same save.
        reviewer_confirmed = True
        reviewer_note = (str(body["reviewer_note"]).strip() if body.get("reviewer_note") else None)
    elif material_changed:
        # Material input changes invalidate prior reviewer confirmation and approval applicability.
        reviewer_confirmed = False
        reviewer_note = None
    elif actor_can_approve:
        reviewer_confirmed = requested_reviewer
        reviewer_note = (str(body["reviewer_note"]).strip() if body.get("reviewer_note") else None)
    else:
        reviewer_confirmed = bool(row.reviewer_confirmed) if row is not None else False
        reviewer_note = row.reviewer_note if row is not None else None
    fields = {
        **next_fields,
        "reviewer_confirmed": reviewer_confirmed,
        "reviewer_note": reviewer_note,
        "updated_by": actor_id,
    }
    if row is None:
        row = PgtActivityEligibility(
            organization_id=organization_id,
            assessment_id=assessment_id,
            assessment_activity_id=activity_id,
            **fields,
        )
        db.add(row)
    else:
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = datetime.now(timezone.utc)

    db.flush()
    pgt._bump(assessment)
    pgt._append_revision(db, assessment, actor_id)
    pgt._audit(
        db,
        organization_id,
        assessment.id,
        actor_id,
        "activity_eligibility_saved",
        detail={"assessment_activity_id": str(activity_id)},
    )
    db.commit()
    db.refresh(row)
    return _public_eligibility(row)


def get_measurement(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    requirement_id: str,
) -> Dict[str, Any]:
    require_classification_inputs_enabled()
    from . import service as pgt

    assessment = pgt._assessment(db, organization_id, assessment_id)
    pgt._activity_for(db, assessment, activity_id)
    row = (
        db.query(PgtActivityMeasurement)
        .filter(
            PgtActivityMeasurement.assessment_activity_id == activity_id,
            PgtActivityMeasurement.requirement_id == requirement_id,
            PgtActivityMeasurement.organization_id == organization_id,
        )
        .first()
    )
    if row is None:
        return {
            "assessment_id": str(assessment_id),
            "assessment_activity_id": str(activity_id),
            "requirement_id": requirement_id,
            "measured_value": None,
            "unit": None,
            "metric": None,
            "measurement_boundary": None,
            "reporting_period_start": None,
            "reporting_period_end": None,
            "reporting_period_matched": False,
            "context_confirmed": False,
            "uses_pcaf_attributed_emissions": False,
            "evidence_document_ids": [],
            "reviewer_confirmed": False,
            "reviewer_note": None,
            "updated_at": None,
        }
    return _public_measurement(row)


def save_measurement(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: Mapping[str, Any],
    *,
    actor_can_approve: bool = False,
) -> Dict[str, Any]:
    require_classification_inputs_enabled()
    from . import service as pgt
    from decimal import Decimal, InvalidOperation

    assessment = pgt._assessment(db, organization_id, assessment_id)
    pgt._lock(assessment, body["expected_lock_version"])
    pgt._activity_for(db, assessment, activity_id)

    requirement_id = str(body.get("requirement_id") or "").strip()
    if not requirement_id:
        raise HTTPException(status_code=422, detail="requirement_id is required")

    evidence_ids = body.get("evidence_document_ids") or []
    if not isinstance(evidence_ids, list):
        raise HTTPException(status_code=422, detail="evidence_document_ids must be a list")

    if body.get("uses_pcaf_attributed_emissions") is True:
        raise HTTPException(status_code=422, detail="PCAF-attributed emissions are not accepted for measurement pilots")

    requested_reviewer = bool(body.get("reviewer_confirmed"))
    if requested_reviewer and not actor_can_approve:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reviewer confirmation requires authenticated approve permission",
        )

    measured_value = None
    raw_value = body.get("measured_value")
    if raw_value is not None and str(raw_value).strip() != "":
        try:
            measured_value = Decimal(str(raw_value))
        except (InvalidOperation, ValueError) as exc:
            raise HTTPException(status_code=422, detail="measured_value is invalid") from exc

    period_start = _parse_date(body.get("reporting_period_start"))
    period_end = _parse_date(body.get("reporting_period_end"))
    if (period_start is None) != (period_end is None):
        raise HTTPException(status_code=422, detail="reporting period start and end must both be set or both empty")
    if period_start and period_end and period_end < period_start:
        raise HTTPException(status_code=422, detail="reporting_period_end must be on or after reporting_period_start")

    row = (
        db.query(PgtActivityMeasurement)
        .filter(
            PgtActivityMeasurement.assessment_activity_id == activity_id,
            PgtActivityMeasurement.requirement_id == requirement_id,
            PgtActivityMeasurement.organization_id == organization_id,
        )
        .first()
    )
    next_fields = {
        "measured_value": measured_value,
        "unit": (str(body["unit"]).strip() if body.get("unit") else None),
        "metric": (str(body["metric"]).strip() if body.get("metric") else None),
        "measurement_boundary": (str(body["measurement_boundary"]).strip() if body.get("measurement_boundary") else None),
        "reporting_period_start": period_start,
        "reporting_period_end": period_end,
        "reporting_period_matched": bool(body.get("reporting_period_matched")),
        "context_confirmed": bool(body.get("context_confirmed")),
        "uses_pcaf_attributed_emissions": False,
        "evidence_document_ids": [str(item) for item in evidence_ids],
    }
    material_keys = (
        "measured_value",
        "unit",
        "metric",
        "measurement_boundary",
        "reporting_period_start",
        "reporting_period_end",
        "reporting_period_matched",
        "context_confirmed",
        "evidence_document_ids",
    )
    material_changed = False
    if row is not None:
        for key in material_keys:
            prior = getattr(row, key)
            if key == "evidence_document_ids":
                prior = [str(item) for item in (prior or [])]
            if prior != next_fields[key]:
                material_changed = True
                break
    if actor_can_approve and requested_reviewer:
        reviewer_confirmed = True
        reviewer_note = (str(body["reviewer_note"]).strip() if body.get("reviewer_note") else None)
    elif material_changed:
        reviewer_confirmed = False
        reviewer_note = None
    elif actor_can_approve:
        reviewer_confirmed = requested_reviewer
        reviewer_note = (str(body["reviewer_note"]).strip() if body.get("reviewer_note") else None)
    else:
        reviewer_confirmed = bool(row.reviewer_confirmed) if row is not None else False
        reviewer_note = row.reviewer_note if row is not None else None
    fields = {
        **next_fields,
        "reviewer_confirmed": reviewer_confirmed,
        "reviewer_note": reviewer_note,
        "updated_by": actor_id,
    }
    if row is None:
        row = PgtActivityMeasurement(
            organization_id=organization_id,
            assessment_id=assessment_id,
            assessment_activity_id=activity_id,
            requirement_id=requirement_id,
            **fields,
        )
        db.add(row)
    else:
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = datetime.now(timezone.utc)

    db.flush()
    pgt._bump(assessment)
    pgt._append_revision(db, assessment, actor_id)
    pgt._audit(
        db,
        organization_id,
        assessment.id,
        actor_id,
        "activity_measurement_saved",
        detail={"assessment_activity_id": str(activity_id), "requirement_id": requirement_id},
    )
    db.commit()
    db.refresh(row)
    return _public_measurement(row)


def mark_proposals_stale_for_assessment(
    db: Session,
    *,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    current_revision_id: Optional[uuid.UUID] = None,
) -> int:
    """Mark open proposals targeting older revisions as superseded_stale. Never deletes snapshots."""
    rows = (
        db.query(PgtClassificationProposal)
        .filter(
            PgtClassificationProposal.organization_id == organization_id,
            PgtClassificationProposal.assessment_id == assessment_id,
            PgtClassificationProposal.status.in_(tuple(OPEN_PROPOSAL_STATUSES)),
        )
        .all()
    )
    updated = 0
    for row in rows:
        if current_revision_id is not None and row.revision_id == current_revision_id:
            continue
        row.status = "superseded_stale"
        updated += 1
    assessment = (
        db.query(PgtAssessment)
        .filter(PgtAssessment.id == assessment_id, PgtAssessment.organization_id == organization_id)
        .first()
    )
    if assessment is not None and assessment.classification_current_proposal_id is not None:
        current = (
            db.query(PgtClassificationProposal)
            .filter(
                PgtClassificationProposal.id == assessment.classification_current_proposal_id,
                PgtClassificationProposal.organization_id == organization_id,
            )
            .first()
        )
        if current is None or current.status == "superseded_stale":
            assessment.classification_current_proposal_id = None
    return updated


def _public_proposal(row: PgtClassificationProposal, *, approval: Optional[PgtClassificationApproval] = None) -> Dict[str, Any]:
    body = {
        "id": str(row.id),
        "organization_id": str(row.organization_id),
        "assessment_id": str(row.assessment_id),
        "assessment_activity_id": str(row.assessment_activity_id),
        "activity_code": row.activity_code,
        "revision_id": str(row.revision_id),
        "methodology_version": row.methodology_version,
        "package_version": row.package_version,
        "engine_version": row.engine_version,
        "candidate_version": row.candidate_version,
        "proposed_outcome": row.proposed_outcome,
        "status": row.status,
        "snapshot": row.snapshot,
        "evidence_refs": row.evidence_refs,
        "prepared_by": str(row.prepared_by),
        "submitted_by": None if row.submitted_by is None else str(row.submitted_by),
        "submitted_at": None if row.submitted_at is None else row.submitted_at.isoformat(),
        "lock_token": row.lock_token,
        "content_hash": row.content_hash,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "reportable": False,
        "official": False,
        "local_pilot": True,
        "not_reportable": True,
        "label": "Pakistan Green Taxonomy",
    }
    if approval is not None:
        body["approval"] = {
            "id": str(approval.id),
            "decision": approval.decision,
            "prepared_by": str(approval.prepared_by),
            "approved_by": str(approval.approved_by),
            "decision_rationale": approval.decision_rationale,
            "evidence_references": approval.evidence_references,
            "created_at": approval.created_at.isoformat() if approval.created_at else None,
            "reportable": False,
            "official": False,
        }
    return body


def evaluate_revision(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    assessment_id: uuid.UUID,
    revision_id: uuid.UUID,
    activity_id: uuid.UUID,
    *,
    expected_lock_version: Optional[int] = None,
) -> Dict[str, Any]:
    require_classification_enabled()
    from . import service as pgt

    pgt._enabled()
    assessment = pgt._assessment(db, organization_id, assessment_id, for_update=True)
    if expected_lock_version is not None:
        pgt._lock(assessment, expected_lock_version)

    revision = (
        db.query(PgtRevision)
        .filter(
            PgtRevision.id == revision_id,
            PgtRevision.organization_id == organization_id,
            PgtRevision.assessment_id == assessment_id,
        )
        .first()
    )
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")

    # Reject evaluating against a non-latest revision when a newer one exists.
    revisions = (
        db.query(PgtRevision)
        .filter(
            PgtRevision.assessment_id == assessment_id,
            PgtRevision.organization_id == organization_id,
        )
        .all()
    )
    latest = max(revisions, key=lambda row: row.revision_no) if revisions else None
    if latest is not None and latest.id != revision.id:
        raise HTTPException(status_code=409, detail="Classification revision is stale; evaluate the current revision")

    activity = pgt._activity_for(db, assessment, activity_id)
    activity_code = (activity.activity_code or "").strip().upper()
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}

    activity_public = next(
        (item for item in (snapshot.get("activities") or []) if str(item.get("id")) == str(activity_id)),
        {
            "id": str(activity.id),
            "activity_code": activity_code,
            "entry_route": activity.entry_route,
        },
    )

    requirement_inputs = derive_requirement_inputs_from_snapshot(
        db,
        organization_id=organization_id,
        assessment_id=assessment_id,
        activity_id=activity_id,
        activity_code=activity_code,
        snapshot=snapshot,
    )
    eligibility_context = derive_eligibility_context(snapshot, activity_public)

    engine = ClassificationEngine()
    proposal = engine.classify(
        activity_code or "UNKNOWN",
        requirement_inputs=requirement_inputs,
        eligibility_context=eligibility_context,
        evidence_references=list(snapshot.get("evidence") or []) + list(snapshot.get("documents") or []),
        preparer_id=str(actor_id),
        assessment_revision_id=str(revision.id),
    )

    # Never persist positive alignment for incomplete / non-priority codes.
    proposed_outcome = proposal.proposed_outcome
    if activity_code not in CLASSIFIABLE_CODES and proposed_outcome in {"green_aligned", "amber_aligned"}:
        proposed_outcome = "undetermined"
    if activity_code not in SUPPORTED_ACTIVITY_CODES:
        proposed_outcome = "unsupported_activity"

    snapshot_payload = proposal.to_dict()
    snapshot_payload["proposed_outcome"] = proposed_outcome
    snapshot_payload["local_pilot"] = True
    snapshot_payload["reportable"] = False
    snapshot_payload["official"] = False
    snapshot_payload["package_version"] = PACKAGE_VERSION
    snapshot_payload["immutable_snapshot_contract"] = {
        "snapshot_kind": "pgt_classification_proposal_v1",
        "mutable": False,
        "persistable_local_pilot": True,
        "reportable": False,
        "official": False,
    }

    content_hash = _hash_payload(snapshot_payload)
    row = PgtClassificationProposal(
        organization_id=organization_id,
        assessment_id=assessment_id,
        assessment_activity_id=activity_id,
        activity_code=activity_code or "UNKNOWN",
        revision_id=revision.id,
        methodology_version=METHODOLOGY_VERSION,
        package_version=PACKAGE_VERSION,
        engine_version=ENGINE_VERSION,
        candidate_version=CANDIDATE_VERSION,
        proposed_outcome=proposed_outcome,
        status="draft_proposal",
        snapshot=snapshot_payload,
        evidence_refs=list(snapshot.get("documents") or []),
        prepared_by=actor_id,
        lock_token=str(assessment.lock_version),
        content_hash=content_hash,
        reportable=False,
        official=False,
    )
    db.add(row)
    db.flush()
    assessment.classification_current_proposal_id = row.id
    pgt._audit(
        db,
        organization_id,
        assessment_id,
        actor_id,
        "classification_proposal_created",
        detail={"proposal_id": str(row.id), "proposed_outcome": proposed_outcome, "local_pilot": True},
    )
    db.commit()
    db.refresh(row)
    return _public_proposal(row)


def evaluate_indicative_revision(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    assessment_id: uuid.UUID,
    revision_id: uuid.UUID,
    activity_id: uuid.UUID,
    *,
    expected_lock_version: Optional[int] = None,
) -> Dict[str, Any]:
    """Evaluate questionnaire answers without documentary verification, in an isolated store."""
    require_indicative_classification_enabled()
    from . import service as pgt

    pgt._enabled()
    assessment = pgt._assessment(db, organization_id, assessment_id, for_update=True)
    if expected_lock_version is not None:
        pgt._lock(assessment, expected_lock_version)
    revision = (
        db.query(PgtRevision)
        .filter_by(id=revision_id, organization_id=organization_id, assessment_id=assessment_id)
        .first()
    )
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    latest = (
        db.query(PgtRevision)
        .filter_by(assessment_id=assessment_id, organization_id=organization_id)
        .order_by(PgtRevision.revision_no.desc())
        .first()
    )
    if latest is not None and latest.id != revision.id:
        raise HTTPException(status_code=409, detail="Classification revision is stale; evaluate the current revision")
    activity = pgt._activity_for(db, assessment, activity_id)
    activity_code = (activity.activity_code or "").strip().upper() or "UNKNOWN"
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
    activity_public = next(
        (item for item in (snapshot.get("activities") or []) if str(item.get("id")) == str(activity_id)),
        {"id": str(activity.id), "activity_code": activity_code, "entry_route": activity.entry_route},
    )
    requirement_inputs = derive_requirement_inputs_from_snapshot(
        db, organization_id=organization_id, assessment_id=assessment_id,
        activity_id=activity_id, activity_code=activity_code, snapshot=snapshot, indicative=True,
    )
    eligibility_context = derive_eligibility_context(snapshot, activity_public, indicative=True)
    proposal = ClassificationEngine().classify(
        activity_code, requirement_inputs=requirement_inputs, eligibility_context=eligibility_context,
        evidence_references=[], preparer_id=str(actor_id), assessment_revision_id=str(revision.id),
    )
    outcome = proposal.proposed_outcome
    if activity_code not in CLASSIFIABLE_CODES and outcome in {"green_aligned", "amber_aligned"}:
        outcome = "undetermined"
    if activity_code not in SUPPORTED_ACTIVITY_CODES:
        outcome = "unsupported_activity"
    payload = proposal.to_dict()
    payload.update({
        "proposed_outcome": outcome,
        "indicative": True,
        "status": "evidence_verification_pending",
        "evidence_verification": "pending",
        "reportable": False,
        "official": False,
        "label": "Indicative classification — evidence verification pending",
    })
    payload["immutable_snapshot_contract"] = {
        "snapshot_kind": "pgt_indicative_classification_v1",
        "mutable": False,
        "indicative_only": True,
        "submittable": False,
        "approvable": False,
        "reportable": False,
        "official": False,
    }
    row = PgtIndicativeClassification(
        organization_id=organization_id, assessment_id=assessment_id,
        assessment_activity_id=activity_id, revision_id=revision.id,
        activity_code=activity_code, proposed_outcome=outcome,
        snapshot=payload, prepared_by=actor_id, reportable=False, official=False,
    )
    db.add(row)
    db.flush()
    pgt._audit(db, organization_id, assessment_id, actor_id, "indicative_classification_evaluated", detail={
        "indicative_id": str(row.id), "revision_id": str(revision.id),
        "activity_id": str(activity_id), "outcome": outcome,
    })
    db.commit()
    db.refresh(row)
    return _public_indicative(row)


def _public_indicative(row: PgtIndicativeClassification) -> Dict[str, Any]:
    return {
        "id": str(row.id), "organization_id": str(row.organization_id),
        "assessment_id": str(row.assessment_id), "assessment_activity_id": str(row.assessment_activity_id),
        "activity_code": row.activity_code, "revision_id": str(row.revision_id),
        "methodology_version": METHODOLOGY_VERSION,
        "package_version": PACKAGE_VERSION,
        "engine_version": ENGINE_VERSION,
        "candidate_version": CANDIDATE_VERSION,
        "proposed_outcome": row.proposed_outcome, "status": "evidence_verification_pending",
        "snapshot": row.snapshot, "evidence_refs": [], "prepared_by": str(row.prepared_by),
        "submitted_by": None, "submitted_at": None, "lock_token": "", "content_hash": "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "reportable": False, "official": False, "indicative": True,
        "evidence_verification": "pending",
        "label": "Indicative classification — evidence verification pending",
    }


def get_indicative_history(
    db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID,
    activity_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    require_indicative_classification_enabled()
    from . import service as pgt
    pgt._enabled()
    pgt._assessment(db, organization_id, assessment_id)
    query = db.query(PgtIndicativeClassification).filter_by(
        organization_id=organization_id, assessment_id=assessment_id
    )
    if activity_id:
        query = query.filter_by(assessment_activity_id=activity_id)
    rows = query.order_by(PgtIndicativeClassification.created_at.desc()).all()
    return {"assessment_id": str(assessment_id), "indicative": True, "reportable": False,
            "official": False, "items": [_public_indicative(row) for row in rows]}


def get_proposal(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    proposal_id: uuid.UUID,
) -> Dict[str, Any]:
    require_classification_enabled()
    from . import service as pgt

    pgt._enabled()
    pgt._assessment(db, organization_id, assessment_id)
    row = (
        db.query(PgtClassificationProposal)
        .filter(
            PgtClassificationProposal.id == proposal_id,
            PgtClassificationProposal.organization_id == organization_id,
            PgtClassificationProposal.assessment_id == assessment_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Classification proposal not found")
    approval = (
        db.query(PgtClassificationApproval)
        .filter(
            PgtClassificationApproval.proposal_id == row.id,
            PgtClassificationApproval.organization_id == organization_id,
        )
        .first()
    )
    return _public_proposal(row, approval=approval)


def list_history(
    db: Session,
    organization_id: uuid.UUID,
    assessment_id: uuid.UUID,
    *,
    activity_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    require_classification_enabled()
    from . import service as pgt

    pgt._enabled()
    pgt._assessment(db, organization_id, assessment_id)
    query = db.query(PgtClassificationProposal).filter(
        PgtClassificationProposal.organization_id == organization_id,
        PgtClassificationProposal.assessment_id == assessment_id,
    )
    if activity_id is not None:
        query = query.filter(PgtClassificationProposal.assessment_activity_id == activity_id)
    rows = query.order_by(PgtClassificationProposal.created_at.desc()).all()
    return {
        "assessment_id": str(assessment_id),
        "local_pilot": True,
        "reportable": False,
        "official": False,
        "items": [_public_proposal(row) for row in rows],
    }


def submit_for_review(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    assessment_id: uuid.UUID,
    proposal_id: uuid.UUID,
    *,
    expected_lock_version: Optional[int] = None,
) -> Dict[str, Any]:
    require_classification_enabled()
    from . import service as pgt

    pgt._enabled()
    assessment = pgt._assessment(db, organization_id, assessment_id, for_update=True)
    if expected_lock_version is not None:
        pgt._lock(assessment, expected_lock_version)
    row = (
        db.query(PgtClassificationProposal)
        .filter(
            PgtClassificationProposal.id == proposal_id,
            PgtClassificationProposal.organization_id == organization_id,
            PgtClassificationProposal.assessment_id == assessment_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Classification proposal not found")
    if row.status == "superseded_stale":
        raise HTTPException(status_code=409, detail="Classification proposal is stale")
    if row.status != "draft_proposal":
        raise HTTPException(status_code=409, detail="Only draft proposals can be submitted for review")
    row.status = "submitted_for_review"
    row.submitted_by = actor_id
    row.submitted_at = datetime.now(timezone.utc)
    pgt._audit(
        db,
        organization_id,
        assessment_id,
        actor_id,
        "classification_proposal_submitted",
        detail={"proposal_id": str(row.id)},
    )
    db.commit()
    db.refresh(row)
    return _public_proposal(row)


def decide_proposal(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    assessment_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: Mapping[str, Any],
) -> Dict[str, Any]:
    require_classification_enabled()
    from . import service as pgt

    pgt._enabled()
    assessment = pgt._assessment(db, organization_id, assessment_id, for_update=True)
    expected_lock = body.get("expected_lock_version")
    if expected_lock is not None:
        pgt._lock(assessment, expected_lock)

    row = (
        db.query(PgtClassificationProposal)
        .filter(
            PgtClassificationProposal.id == proposal_id,
            PgtClassificationProposal.organization_id == organization_id,
            PgtClassificationProposal.assessment_id == assessment_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Classification proposal not found")
    if row.status == "superseded_stale":
        raise HTTPException(status_code=409, detail="Classification proposal is stale")
    if row.status != "submitted_for_review":
        raise HTTPException(status_code=409, detail="Proposal must be submitted before a decision")

    decision = (body.get("decision") or "").strip()
    if decision not in {"approved_local_pilot", "returned_for_revision"}:
        raise HTTPException(status_code=422, detail="Decision must be approved_local_pilot or returned_for_revision")

    rationale = (body.get("decision_rationale") or body.get("rationale") or "").strip()
    evidence_references = body.get("evidence_references") or []
    if not isinstance(evidence_references, list):
        raise HTTPException(status_code=422, detail="evidence_references must be a list")

    # Ignore any client-supplied proposed_outcome.
    _ = body.get("proposed_outcome")

    if decision == "approved_local_pilot":
        try:
            offline = approve_classification_proposal(
                row.snapshot,
                reviewer=ReviewerIdentity(reviewer_id=str(actor_id), authenticated=True),
                assessment_revision_id=str(row.revision_id),
                expected_revision_id=str(row.revision_id),
                methodology_version=row.methodology_version,
                evidence_references=evidence_references,
                decision_rationale=rationale,
                client_reviewed_flag=body.get("reviewed"),
            )
        except ApprovalRejected as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc
        approval_snapshot = offline
    else:
        if not rationale:
            raise HTTPException(status_code=422, detail="Decision rationale is required")
        if str(row.prepared_by) == str(actor_id):
            # Return-for-revision may be same user in some workflows, but task says reuse
            # self-approval rules from approval.py for approve path. For return, still forbid
            # preparer==approver at DB level — prepared_by <> approved_by on approval row.
            # Use a distinct approver identity requirement even for returns.
            raise HTTPException(status_code=409, detail="The preparer cannot decide the same proposal")
        approval_snapshot = {
            "proposal_id": str(row.id),
            "decision": decision,
            "system_proposed_outcome": row.proposed_outcome,
            "reviewer_approved_outcome": None,
            "decision_rationale": rationale,
            "evidence_references": evidence_references,
            "reportable": False,
            "official": False,
            "local_pilot": True,
        }

    if str(row.prepared_by) == str(actor_id):
        raise HTTPException(status_code=409, detail="The preparer cannot approve the same proposal")

    approval = PgtClassificationApproval(
        organization_id=organization_id,
        proposal_id=row.id,
        revision_id=row.revision_id,
        decision=decision,
        prepared_by=row.prepared_by,
        approved_by=actor_id,
        decision_rationale=rationale,
        evidence_references=evidence_references,
        methodology_version=row.methodology_version,
        engine_version=row.engine_version,
        package_version=row.package_version,
        snapshot=approval_snapshot,
        reportable=False,
        official=False,
    )
    db.add(approval)
    row.status = decision
    pgt._audit(
        db,
        organization_id,
        assessment_id,
        actor_id,
        "classification_proposal_decided",
        detail={"proposal_id": str(row.id), "decision": decision, "local_pilot": True},
    )
    db.commit()
    db.refresh(row)
    db.refresh(approval)
    return _public_proposal(row, approval=approval)
