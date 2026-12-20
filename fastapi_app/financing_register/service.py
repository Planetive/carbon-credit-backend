"""Financing register business logic. Does not classify taxonomy or run PCAF formulas."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, load_only

from ..financing_instance import extract_financing_instance_id, extract_reporting_year, is_aggregate_formula
from ..ghg_models import FinancedEmission
from ..pgt.models import PgtAssessment
from ..portfolio_models import Counterparty
from . import (
    AMOUNT_KINDS,
    FACILITY_STATUSES,
    FEATURE_FLAG,
    INSTRUMENT_LABELS,
    INSTRUMENT_TYPES,
)
from .models import (
    FinancingActivityAllocation,
    FinancingAuditEvent,
    FinancingFacility,
    FinancingPositionSnapshot,
)

AMOUNT_MAX = Decimal("999999999999999999.99")
SHARE_MAX = Decimal("1")
_CREATION_DIGEST = "creation_payload_sha256_v1"


def _decimal_amount(value: Any, field: str, *, allow_null: bool = True) -> Optional[Decimal]:
    if value is None:
        if allow_null:
            return None
        raise HTTPException(status_code=422, detail=f"{field} is required")
    if isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        raise HTTPException(status_code=422, detail=f"{field} is missing rather than zero")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=f"{field} is not a number") from exc
    if not number.is_finite():
        raise HTTPException(status_code=422, detail=f"{field} is not finite")
    if number < 0:
        raise HTTPException(status_code=422, detail=f"{field} cannot be negative")
    if number > AMOUNT_MAX:
        raise HTTPException(status_code=422, detail=f"{field} is out of range")
    return _exact_scale(number, field, "0.01", "two")


def _decimal_share(value: Any, field: str) -> Optional[Decimal]:
    if value is None:
        return None
    if isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        raise HTTPException(status_code=422, detail=f"{field} is missing rather than zero")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=f"{field} is not a number") from exc
    if not number.is_finite():
        raise HTTPException(status_code=422, detail=f"{field} is not finite")
    if number < 0 or number > SHARE_MAX:
        raise HTTPException(status_code=422, detail=f"{field} must be between 0 and 1")
    return _exact_scale(number, field, "0.00000001", "eight")


def _exact_scale(number: Decimal, field: str, quantum: str, places: str) -> Decimal:
    quantised = (number or Decimal(0)).quantize(Decimal(quantum))
    if quantised != number:
        raise HTTPException(status_code=422, detail=f"{field} cannot have more than {places} decimal places")
    return quantised


def _currency(value: Any) -> str:
    currency = str(value or "")
    if len(currency) != 3 or currency != currency.upper() or not currency.isalpha():
        raise HTTPException(status_code=422, detail="Currency must be a three-letter code")
    return currency


def _reporting_period(year: Any, period_start: Any, period_end: Any) -> Tuple[int, date, date]:
    try:
        reporting_year = int(year)
        start = period_start if isinstance(period_start, date) else date.fromisoformat(str(period_start))
        end = period_end if isinstance(period_end, date) else date.fromisoformat(str(period_end))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Reporting period is incomplete") from exc
    if reporting_year < 1990 or reporting_year > 2200 or end < start:
        raise HTTPException(status_code=422, detail="Reporting period is invalid")
    return reporting_year, start, end


def _amount_warnings(
    committed: Optional[Decimal],
    disbursed: Optional[Decimal],
    outstanding: Optional[Decimal],
    taxonomy: Optional[Decimal],
) -> List[str]:
    warnings: List[str] = []
    if committed is not None and disbursed is not None and disbursed > committed:
        warnings.append("disbursed_amount exceeds committed_amount")
    if disbursed is not None and outstanding is not None and outstanding > disbursed:
        warnings.append("outstanding_amount exceeds disbursed_amount")
    if committed is not None and outstanding is not None and outstanding > committed:
        warnings.append("outstanding_amount exceeds committed_amount")
    if taxonomy is not None and committed is not None and taxonomy > committed:
        warnings.append("taxonomy_assessment_amount exceeds committed_amount")
    return warnings


def _counterparty(db: Session, organization_id: uuid.UUID, counterparty_id: uuid.UUID) -> Counterparty:
    row = db.query(Counterparty).filter(Counterparty.id == counterparty_id).first()
    if row is None or row.organization_id != organization_id:
        raise HTTPException(status_code=422, detail="Counterparty is not in this organization")
    return row


def _facility(
    db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID, *, key_share: bool = False
) -> FinancingFacility:
    query = (
        db.query(FinancingFacility)
        .filter(FinancingFacility.id == facility_id, FinancingFacility.organization_id == organization_id)
    )
    if key_share and _postgresql(db):
        query = query.with_for_update(read=True, key_share=True)
    row = query.first()
    if row is None:
        raise HTTPException(status_code=404, detail="Facility not found")
    return row


def _snapshot(
    db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID, snapshot_id: uuid.UUID
) -> FinancingPositionSnapshot:
    row = (
        db.query(FinancingPositionSnapshot)
        .filter(
            FinancingPositionSnapshot.id == snapshot_id,
            FinancingPositionSnapshot.organization_id == organization_id,
            FinancingPositionSnapshot.facility_id == facility_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    return row


def _instrument(instrument_type: str, other_description: Optional[str]) -> Tuple[str, Optional[str]]:
    kind = (instrument_type or "").strip()
    if kind not in INSTRUMENT_TYPES:
        raise HTTPException(status_code=422, detail="Instrument type is not recognized")
    description = (other_description or "").strip() or None
    if kind == "other":
        if description is None or len(description) > 500:
            raise HTTPException(status_code=422, detail="Other instrument description is required")
        return kind, description
    if description is not None:
        raise HTTPException(status_code=422, detail="Other instrument description is only allowed for other")
    return kind, None


def _postgresql(db: Session) -> bool:
    bind = getattr(db, "get_bind", lambda: None)()
    return getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"


def _register_table_exists(db: Session) -> bool:
    # PGT can be deployed with 0034 only. Do not query an absent table and abort
    # the outer assessment transaction (or require the 0036 idempotency column).
    return not _postgresql(db) or db.scalar(text("SELECT to_regclass('public.financing_facility')")) is not None


def _facility_identities(db: Session, organization_id: uuid.UUID, *, include_metadata: bool = False):
    query = db.query(FinancingFacility).filter(FinancingFacility.organization_id == organization_id)
    columns = [FinancingFacility.id, FinancingFacility.instance_key, FinancingFacility.counterparty_id]
    if include_metadata:
        columns.extend((
            FinancingFacility.facility_reference,
            FinancingFacility.instrument_type,
            FinancingFacility.instrument_other_description,
            FinancingFacility.currency,
        ))
    return query.options(load_only(*columns)) if isinstance(db, Session) else query


def _pcaf_identity_rows(db: Session, organization_id: uuid.UUID):
    query = db.query(FinancedEmission).filter(FinancedEmission.organization_id == organization_id)
    if isinstance(db, Session):
        query = query.options(load_only(
            FinancedEmission.counterparty_id, FinancedEmission.formula_id, FinancedEmission.inputs
        ))
    for row in query.yield_per(500) if isinstance(db, Session) else query.all():
        if row.counterparty_id is not None and not is_aggregate_formula(row.formula_id):
            key = extract_financing_instance_id(row.inputs)
            if key:
                yield key, row.counterparty_id


def pcaf_counterparties_for_instance(
    db: Session, organization_id: uuid.UUID, instance_key: str
) -> Set[uuid.UUID]:
    return {cp for key, cp in _pcaf_identity_rows(db, organization_id) if key == instance_key}


def facility_for_instance(
    db: Session, organization_id: uuid.UUID, instance_key: str
) -> Optional[FinancingFacility]:
    return _facility_identities(db, organization_id).filter(FinancingFacility.instance_key == instance_key).first()


def resolve_trusted_pcaf_instance(
    db: Session,
    organization_id: uuid.UUID,
    counterparty_id: uuid.UUID,
    instance_key: str,
) -> str:
    """Reuse an existing PCAF key only when ownership is unambiguous for this borrower."""
    wanted = (instance_key or "").strip()
    if not wanted or len(wanted) > 128:
        raise HTTPException(status_code=422, detail="Financing instance key is invalid")
    existing = facility_for_instance(db, organization_id, wanted)
    if existing is not None:
        if existing.counterparty_id != counterparty_id:
            raise HTTPException(
                status_code=409,
                detail="Financing instance key is already owned by another facility",
            )
        raise HTTPException(status_code=409, detail="Facility already exists for this financing instance key")
    counterparties = pcaf_counterparties_for_instance(db, organization_id, wanted)
    if not counterparties:
        raise HTTPException(
            status_code=422,
            detail="Financing instance key is not a trusted PCAF record for this counterparty",
        )
    if len(counterparties) > 1:
        raise HTTPException(
            status_code=422,
            detail="Financing instance key is ambiguous across counterparties",
        )
    if counterparty_id not in counterparties:
        raise HTTPException(
            status_code=422,
            detail="Financing instance key is not a trusted PCAF record for this counterparty",
        )
    return wanted


def mint_instance_key() -> str:
    return str(uuid.uuid4())


def financing_instance_is_owned(
    db: Session,
    organization_id: uuid.UUID,
    counterparty_id: uuid.UUID,
    financing_instance_id: str,
) -> bool:
    """Trusted when a facility owns the key for this borrower, or an unambiguous PCAF identity does.

    An existing facility for another counterparty blocks the PCAF fallback so collisions
    cannot bypass ownership.
    """
    wanted = (financing_instance_id or "").strip()
    if not wanted or len(wanted) > 128:
        return False
    facility = facility_for_instance(db, organization_id, wanted) if _register_table_exists(db) else None
    if facility is not None:
        if facility.counterparty_id != counterparty_id:
            return False
        if os.environ.get(FEATURE_FLAG) == "1":
            return True
    counterparties = pcaf_counterparties_for_instance(db, organization_id, wanted)
    if len(counterparties) != 1:
        return False
    return counterparty_id in counterparties


def _audit(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_id: Optional[uuid.UUID],
    action: str,
    facility_id: Optional[uuid.UUID] = None,
    snapshot_id: Optional[uuid.UUID] = None,
    allocation_id: Optional[uuid.UUID] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    if actor_id is None:
        raise HTTPException(status_code=500, detail="Authenticated actor is required for audit")
    payload = dict(detail or {})
    for banned in ("password", "token", "authorization", "secret", "api_key"):
        payload.pop(banned, None)
    db.add(
        FinancingAuditEvent(
            organization_id=organization_id,
            facility_id=facility_id,
            snapshot_id=snapshot_id,
            allocation_id=allocation_id,
            actor_id=actor_id,
            action=action,
            detail=jsonable_encoder(payload),
        )
    )


def _commit_with_audit(db: Session) -> None:
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def _public_amounts(
    committed: Optional[Decimal],
    disbursed: Optional[Decimal],
    outstanding: Optional[Decimal],
    taxonomy: Optional[Decimal],
) -> Dict[str, Any]:
    return {
        "committed_amount": _public_decimal(committed),
        "disbursed_amount": _public_decimal(disbursed),
        "outstanding_amount": _public_decimal(outstanding),
        "taxonomy_assessment_amount": _public_decimal(taxonomy),
        "warnings": _amount_warnings(committed, disbursed, outstanding, taxonomy),
    }


def _public_decimal(value: Optional[Decimal]) -> Optional[str]:
    return None if value is None else format(value, "f")


def public_facility(
    db: Session,
    facility: FinancingFacility,
    *,
    latest_snapshot: Optional[FinancingPositionSnapshot] = None,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "id": facility.id,
        "organization_id": facility.organization_id,
        "counterparty_id": facility.counterparty_id,
        "instance_key": facility.instance_key,
        "facility_reference": facility.facility_reference,
        "instrument_type": facility.instrument_type,
        "instrument_label": INSTRUMENT_LABELS.get(facility.instrument_type, facility.instrument_type),
        "instrument_other_description": facility.instrument_other_description,
        "purpose": facility.purpose,
        "currency": facility.currency,
        "origination_date": facility.origination_date,
        "maturity_date": facility.maturity_date,
        "status": facility.status,
        "created_by": facility.created_by,
        "created_at": facility.created_at,
        "updated_at": facility.updated_at,
    }
    if latest_snapshot is None:
        latest_snapshot = (
            db.query(FinancingPositionSnapshot)
            .filter(
                FinancingPositionSnapshot.facility_id == facility.id,
                FinancingPositionSnapshot.organization_id == facility.organization_id,
                FinancingPositionSnapshot.is_effective.is_(True),
            )
            .order_by(
                FinancingPositionSnapshot.as_of_date.desc(),
                FinancingPositionSnapshot.recorded_at.desc(),
                FinancingPositionSnapshot.id.desc(),
            )
            .first()
        )
    body["latest_effective_snapshot"] = public_snapshot(latest_snapshot)
    return body


def public_snapshot(row: Optional[FinancingPositionSnapshot]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    amounts = _public_amounts(
        row.committed_amount,
        row.disbursed_amount,
        row.outstanding_amount,
        row.taxonomy_assessment_amount,
    )
    return {
        "id": row.id,
        "facility_id": row.facility_id,
        "organization_id": row.organization_id,
        "reporting_year": row.reporting_year,
        "period_start": row.period_start,
        "period_end": row.period_end,
        "as_of_date": row.as_of_date,
        "currency": row.currency,
        "source": row.source,
        "is_effective": bool(row.is_effective),
        "supersedes_snapshot_id": row.supersedes_snapshot_id,
        "superseded_by_id": row.superseded_by_id,
        "correction_reason": row.correction_reason,
        "corrected_by": row.corrected_by,
        "recorded_at": row.recorded_at,
        **amounts,
    }


def public_allocation(row: FinancingActivityAllocation) -> Dict[str, Any]:
    return {
        "id": row.id,
        "facility_id": row.facility_id,
        "snapshot_id": row.snapshot_id,
        "label": row.label,
        "share": _public_decimal(row.share),
        "amount": _public_decimal(row.amount),
        "amount_kind": row.amount_kind,
        "created_at": row.created_at,
    }


def list_facilities(
    db: Session,
    organization_id: uuid.UUID,
    *,
    counterparty_id: Optional[uuid.UUID] = None,
    status_name: Optional[str] = None,
    instrument_type: Optional[str] = None,
    reporting_year: Optional[int] = None,
    q: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    query = db.query(FinancingFacility).filter(FinancingFacility.organization_id == organization_id)
    if counterparty_id is not None:
        query = query.filter(FinancingFacility.counterparty_id == counterparty_id)
    if status_name:
        query = query.filter(FinancingFacility.status == status_name)
    if instrument_type:
        query = query.filter(FinancingFacility.instrument_type == instrument_type)

    latest_in_year: Dict[uuid.UUID, FinancingPositionSnapshot] = {}
    if reporting_year is not None:
        snapshots = db.query(FinancingPositionSnapshot).filter(
            FinancingPositionSnapshot.organization_id == organization_id,
            FinancingPositionSnapshot.reporting_year == reporting_year,
            FinancingPositionSnapshot.is_effective.is_(True),
        ).all()
        for snapshot in snapshots:
            previous = latest_in_year.get(snapshot.facility_id)
            if previous is None or _snapshot_order(snapshot) > _snapshot_order(previous):
                latest_in_year[snapshot.facility_id] = snapshot

    needle = (q or "").strip().lower()
    counterparties = {
        row.id: row
        for row in db.query(Counterparty).filter(Counterparty.organization_id == organization_id).all()
    } if needle else {}
    filtered: List[FinancingFacility] = []
    for facility in query.all():
        if reporting_year is not None and facility.id not in latest_in_year:
            continue
        if needle:
            borrower = counterparties.get(facility.counterparty_id)
            hay = " ".join(
                [
                    facility.facility_reference or "",
                    facility.instance_key or "",
                    facility.purpose or "",
                    getattr(borrower, "name", "") or "",
                ]
            ).lower()
            if needle not in hay:
                continue
        filtered.append(facility)
    filtered.sort(key=lambda row: (row.facility_reference or "", str(row.id)))
    page = filtered[offset : offset + limit]
    return {
        "items": [public_facility(db, row, latest_snapshot=latest_in_year.get(row.id)) for row in page],
        "total": len(filtered),
        "limit": limit,
        "offset": offset,
    }


def _snapshot_order(row: FinancingPositionSnapshot):
    return (row.as_of_date, row.recorded_at or datetime.min.replace(tzinfo=timezone.utc), row.id)


def _creation_payload(body: Dict[str, Any]) -> Dict[str, Any]:
    reference = str(body.get("facility_reference") or "").strip()
    if not reference or len(reference) > 128:
        raise HTTPException(status_code=422, detail="Facility reference is required")
    instrument_type, other_description = _instrument(
        str(body.get("instrument_type") or ""),
        body.get("instrument_other_description"),
    )
    currency = _currency(body.get("currency"))
    status_name = str(body.get("status") or "active")
    if status_name not in FACILITY_STATUSES:
        raise HTTPException(status_code=422, detail="Facility status is not recognized")
    purpose = (str(body["purpose"]).strip() if body.get("purpose") is not None else None) or None
    origination = body.get("origination_date")
    maturity = body.get("maturity_date")
    if origination is not None and not isinstance(origination, date):
        origination = date.fromisoformat(str(origination))
    if maturity is not None and not isinstance(maturity, date):
        maturity = date.fromisoformat(str(maturity))
    if origination is not None and maturity is not None and maturity < origination:
        raise HTTPException(status_code=422, detail="Maturity date is before origination date")

    reuse = body.get("reuse_financing_instance_id")
    if reuse is not None:
        reuse = str(reuse).strip()
    if reuse is not None and not 1 <= len(reuse) <= 128:
        raise HTTPException(status_code=422, detail="Financing instance key is invalid")
    snapshot_body = body.get("initial_snapshot")
    return {
        "counterparty_id": body["counterparty_id"],
        "facility_reference": reference,
        "instrument_type": instrument_type,
        "instrument_other_description": other_description,
        "purpose": purpose,
        "currency": currency,
        "origination_date": origination,
        "maturity_date": maturity,
        "status": status_name,
        "reuse_financing_instance_id": reuse,
        "initial_snapshot": None if snapshot_body is None else _snapshot_payload(snapshot_body, currency),
    }


def _lock_create_key(db: Session, organization_id: uuid.UUID, key: str) -> None:
    if _postgresql(db):
        digest = hashlib.sha256(f"financing-facility-create:{organization_id}:{key}".encode()).digest()
        db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": int.from_bytes(digest[:8], "big", signed=True)},
        )


def create_facility(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    body: Dict[str, Any],
    idempotency_key: Optional[str],
) -> Dict[str, Any]:
    facility, _ = create_or_replay_facility(db, organization_id, actor_id, body, idempotency_key)
    return facility


def create_or_replay_facility(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    body: Dict[str, Any],
    idempotency_key: Optional[str],
) -> Tuple[Dict[str, Any], bool]:
    key = idempotency_key.strip() if idempotency_key is not None else None
    if key is not None and not 1 <= len(key) <= 128:
        raise HTTPException(status_code=422, detail="Idempotency-Key must have 1–128 characters")
    try:
        prior = None
        if key is not None:
            # Lock before reading, in the same transaction as the write and audit.
            _lock_create_key(db, organization_id, key)
            prior = db.query(FinancingFacility).filter(
                FinancingFacility.organization_id == organization_id,
                FinancingFacility.idempotency_key == key,
            ).first()

        try:
            payload = _creation_payload(body)
        except HTTPException as exc:
            if prior is not None and exc.status_code == 422:
                raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different payload") from exc
            raise
        digest = None
        if key is not None:
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
            digest = hashlib.sha256(encoded).hexdigest()

        if prior is not None:
            creation = db.query(FinancingAuditEvent).filter(
                FinancingAuditEvent.organization_id == organization_id,
                FinancingAuditEvent.facility_id == prior.id,
                FinancingAuditEvent.action == "facility.created",
            ).order_by(FinancingAuditEvent.created_at, FinancingAuditEvent.id).first()
            original = (creation.detail or {}).get(_CREATION_DIGEST) if creation is not None else None
            # Pre-fingerprint keys cannot be verified from mutable facility metadata.
            if original is None:
                raise HTTPException(status_code=409, detail="Original payload for this Idempotency-Key cannot be verified")
            if original != digest:
                raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different payload")
            result = public_facility(db, prior)
            db.commit()  # Release the transaction lock on read-only replay too.
            return result, True

        counterparty_id = payload["counterparty_id"]
        _counterparty(db, organization_id, counterparty_id)
        reuse = payload.pop("reuse_financing_instance_id")
        snapshot_body = payload.pop("initial_snapshot")
        instance_key = (
            resolve_trusted_pcaf_instance(db, organization_id, counterparty_id, reuse)
            if reuse is not None else mint_instance_key()
        )
        facility = FinancingFacility(
            organization_id=organization_id,
            instance_key=instance_key,
            idempotency_key=key,
            created_by=actor_id,
            **payload,
        )
        db.add(facility)
        db.flush()

        snapshot = None
        if snapshot_body is not None:
            snapshot = _insert_snapshot(db, facility, actor_id, snapshot_body, correction=None)

        _audit(
            db,
            organization_id=organization_id,
            actor_id=actor_id,
            action="facility.created",
            facility_id=facility.id,
            snapshot_id=None if snapshot is None else snapshot.id,
            detail={
                "instance_key": instance_key,
                "facility_reference": facility.facility_reference,
                "reused_pcaf_key": bool(reuse),
                **({_CREATION_DIGEST: digest} if digest is not None else {}),
            },
        )
        _commit_with_audit(db)
        return public_facility(db, facility), False
    except IntegrityError as exc:
        db.rollback()
        _raise_unique_conflict(exc)
        raise
    except Exception:
        db.rollback()
        raise


def _raise_unique_conflict(exc: IntegrityError) -> None:
    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    detail = {
        "financing_facility_org_reference_key": "Facility reference is already in use",
        "financing_facility_org_instance_key": "Facility already exists for this financing instance key",
        "financing_snapshot_effective_position_key": "An effective snapshot already exists for this position",
    }.get(constraint)
    if detail is not None:
        raise HTTPException(status_code=409, detail=detail) from exc


def update_facility(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    facility_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    facility = _facility(db, organization_id, facility_id)
    forbidden = {"instance_key", "counterparty_id", "organization_id", "id", "reuse_financing_instance_id"}
    if forbidden.intersection(body):
        raise HTTPException(status_code=422, detail="Facility identity cannot be changed")
    changed: Dict[str, Any] = {}
    if "facility_reference" in body:
        reference = str(body.get("facility_reference") or "").strip()
        if not reference or len(reference) > 128:
            raise HTTPException(status_code=422, detail="Facility reference is required")
        facility.facility_reference = reference
        changed["facility_reference"] = reference
    if "instrument_type" in body or "instrument_other_description" in body:
        instrument_type, other_description = _instrument(
            str(body.get("instrument_type") or facility.instrument_type),
            body.get(
                "instrument_other_description",
                facility.instrument_other_description if "instrument_type" not in body else None,
            ),
        )
        facility.instrument_type = instrument_type
        facility.instrument_other_description = other_description
        changed["instrument_type"] = instrument_type
    if "purpose" in body:
        purpose = (str(body["purpose"]).strip() if body.get("purpose") is not None else None) or None
        facility.purpose = purpose
        changed["purpose"] = purpose
    if "currency" in body:
        raise HTTPException(status_code=422, detail="Facility currency cannot be changed after creation")
    if "status" in body:
        status_name = str(body.get("status") or "")
        if status_name not in FACILITY_STATUSES:
            raise HTTPException(status_code=422, detail="Facility status is not recognized")
        facility.status = status_name
        changed["status"] = status_name
    if "origination_date" in body:
        value = body.get("origination_date")
        facility.origination_date = None if value is None else (
            value if isinstance(value, date) else date.fromisoformat(str(value))
        )
        changed["origination_date"] = facility.origination_date
    if "maturity_date" in body:
        value = body.get("maturity_date")
        facility.maturity_date = None if value is None else (
            value if isinstance(value, date) else date.fromisoformat(str(value))
        )
        changed["maturity_date"] = facility.maturity_date
    if (
        facility.origination_date is not None
        and facility.maturity_date is not None
        and facility.maturity_date < facility.origination_date
    ):
        raise HTTPException(status_code=422, detail="Maturity date is before origination date")
    try:
        facility.updated_at = datetime.now(timezone.utc)
        _audit(
            db,
            organization_id=organization_id,
            actor_id=actor_id,
            action="facility.updated",
            facility_id=facility.id,
            detail={"changed": changed},
        )
        _commit_with_audit(db)
        return public_facility(db, facility)
    except IntegrityError as exc:
        db.rollback()
        _raise_unique_conflict(exc)
        raise
    except Exception:
        db.rollback()
        raise


def get_facility(db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID) -> Dict[str, Any]:
    return public_facility(db, _facility(db, organization_id, facility_id))


def _parse_snapshot_amounts(body: Dict[str, Any]) -> Dict[str, Optional[Decimal]]:
    return {
        "committed_amount": _decimal_amount(body.get("committed_amount"), "committed_amount"),
        "disbursed_amount": _decimal_amount(body.get("disbursed_amount"), "disbursed_amount"),
        "outstanding_amount": _decimal_amount(body.get("outstanding_amount"), "outstanding_amount"),
        "taxonomy_assessment_amount": _decimal_amount(
            body.get("taxonomy_assessment_amount"), "taxonomy_assessment_amount"
        ),
    }


def _snapshot_payload(body: Dict[str, Any], facility_currency: str) -> Dict[str, Any]:
    year, period_start, period_end = _reporting_period(
        body.get("reporting_year"), body.get("period_start"), body.get("period_end")
    )
    as_of = body.get("as_of_date")
    if as_of is None:
        raise HTTPException(status_code=422, detail="as_of_date is required")
    if not isinstance(as_of, date):
        as_of = date.fromisoformat(str(as_of))
    currency = _currency(body.get("currency") or facility_currency)
    if currency != facility_currency:
        raise HTTPException(status_code=422, detail="Snapshot currency must match the facility currency")
    return {
        "reporting_year": year,
        "period_start": period_start,
        "period_end": period_end,
        "as_of_date": as_of,
        "currency": currency,
        **_parse_snapshot_amounts(body),
    }


def _insert_snapshot(
    db: Session,
    facility: FinancingFacility,
    actor_id: uuid.UUID,
    body: Dict[str, Any],
    *,
    correction: Optional[Dict[str, Any]],
) -> FinancingPositionSnapshot:
    row = FinancingPositionSnapshot(
        organization_id=facility.organization_id,
        facility_id=facility.id,
        source="register_entry",
        is_effective=True,
        **_snapshot_payload(body, facility.currency),
    )
    if correction is not None:
        row.supersedes_snapshot_id = correction["supersedes_snapshot_id"]
        row.correction_reason = correction["correction_reason"]
        row.corrected_by = actor_id
    db.add(row)
    db.flush()
    if correction is not None:
        prior = correction["prior"]
        # PostgreSQL triggers clear effectiveness and set superseded_by_id.
        # In-memory sessions have no triggers, so emulate that state after insert.
        if hasattr(db, "tables"):
            prior.is_effective = False
            prior.superseded_by_id = row.id
        else:
            db.refresh(prior)
    return row


def list_snapshots(
    db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID
) -> Dict[str, Any]:
    _facility(db, organization_id, facility_id)
    rows = (
        db.query(FinancingPositionSnapshot)
        .filter(
            FinancingPositionSnapshot.organization_id == organization_id,
            FinancingPositionSnapshot.facility_id == facility_id,
        )
        .all()
    )
    rows.sort(key=_snapshot_order, reverse=True)
    return {"items": [public_snapshot(row) for row in rows], "total": len(rows)}


def create_snapshot(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    facility_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    facility = _facility(db, organization_id, facility_id)
    try:
        row = _insert_snapshot(db, facility, actor_id, body, correction=None)
        _audit(
            db,
            organization_id=organization_id,
            actor_id=actor_id,
            action="snapshot.created",
            facility_id=facility.id,
            snapshot_id=row.id,
            detail={"reporting_year": row.reporting_year, "as_of_date": str(row.as_of_date)},
        )
        _commit_with_audit(db)
        return public_snapshot(row) or {}
    except IntegrityError as exc:
        db.rollback()
        _raise_unique_conflict(exc)
        raise
    except Exception:
        db.rollback()
        raise


def correct_snapshot(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    facility_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    facility = _facility(db, organization_id, facility_id)
    prior = _snapshot(db, organization_id, facility_id, snapshot_id)
    if not prior.is_effective or prior.superseded_by_id is not None:
        raise HTTPException(status_code=409, detail="Snapshot already has an effective correction")
    reason = str(body.get("correction_reason") or "").strip()
    if not reason or len(reason) > 1000:
        raise HTTPException(status_code=422, detail="Correction reason is required")
    payload = {
        "reporting_year": body.get("reporting_year", prior.reporting_year),
        "period_start": body.get("period_start", prior.period_start),
        "period_end": body.get("period_end", prior.period_end),
        "as_of_date": body.get("as_of_date", prior.as_of_date),
        "currency": body.get("currency", prior.currency),
        "committed_amount": body["committed_amount"] if "committed_amount" in body else prior.committed_amount,
        "disbursed_amount": body["disbursed_amount"] if "disbursed_amount" in body else prior.disbursed_amount,
        "outstanding_amount": body["outstanding_amount"] if "outstanding_amount" in body else prior.outstanding_amount,
        "taxonomy_assessment_amount": (
            body["taxonomy_assessment_amount"]
            if "taxonomy_assessment_amount" in body
            else prior.taxonomy_assessment_amount
        ),
    }
    try:
        row = _insert_snapshot(
            db,
            facility,
            actor_id,
            payload,
            correction={
                "supersedes_snapshot_id": prior.id,
                "correction_reason": reason,
                "prior": prior,
            },
        )
        _audit(
            db,
            organization_id=organization_id,
            actor_id=actor_id,
            action="snapshot.corrected",
            facility_id=facility.id,
            snapshot_id=row.id,
            detail={"supersedes_snapshot_id": str(prior.id), "reason": reason},
        )
        _commit_with_audit(db)
        return public_snapshot(row) or {}
    except IntegrityError as exc:
        db.rollback()
        _raise_unique_conflict(exc)
        raise
    except DBAPIError as exc:
        db.rollback()
        # A concurrent correction can pass the initial check. The trigger locks and
        # rechecks the prior row; only translate its specific conflict.
        original = exc.orig
        message = getattr(getattr(original, "diag", None), "message_primary", None)
        if message == "snapshot already has an effective correction":
            raise HTTPException(status_code=409, detail="Snapshot already has an effective correction") from exc
        raise
    except Exception:
        db.rollback()
        raise


def list_allocations(
    db: Session,
    organization_id: uuid.UUID,
    facility_id: uuid.UUID,
    *,
    snapshot_id: Optional[uuid.UUID] = None,
    amount_kind: Optional[str] = None,
) -> Dict[str, Any]:
    _facility(db, organization_id, facility_id)
    rows = (
        db.query(FinancingActivityAllocation)
        .filter(
            FinancingActivityAllocation.organization_id == organization_id,
            FinancingActivityAllocation.facility_id == facility_id,
        )
        .all()
    )
    items = []
    for row in rows:
        if snapshot_id is not None and row.snapshot_id != snapshot_id:
            continue
        if amount_kind is not None and row.amount_kind != amount_kind:
            continue
        items.append(public_allocation(row))
    return {"items": items, "total": len(items)}


def replace_allocations(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    facility_id: uuid.UUID,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    snapshot_id = body.get("snapshot_id")
    amount_kind = body.get("amount_kind")
    if snapshot_id is None or amount_kind not in AMOUNT_KINDS:
        raise HTTPException(status_code=422, detail="snapshot_id and amount_kind are required")
    allocations = body.get("allocations") or []
    if not isinstance(allocations, list):
        raise HTTPException(status_code=422, detail="allocations must be a list")

    try:
        # Corrections lock the facility before the snapshot. Take the facility's
        # FK/key-share lock first so replace cannot invert that order on insert.
        facility = _facility(db, organization_id, facility_id, key_share=True)
        # Lock the effective snapshot before delete/replace so concurrent writers cannot bypass caps.
        snapshot = (
            db.query(FinancingPositionSnapshot)
            .filter(
                FinancingPositionSnapshot.id == snapshot_id,
                FinancingPositionSnapshot.organization_id == organization_id,
                FinancingPositionSnapshot.facility_id == facility_id,
            )
            .with_for_update()
            .first()
        )
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        if not snapshot.is_effective or snapshot.superseded_by_id is not None:
            raise HTTPException(status_code=409, detail="Allocations cannot be written against a superseded snapshot")

        existing = (
            db.query(FinancingActivityAllocation)
            .filter(
                FinancingActivityAllocation.organization_id == organization_id,
                FinancingActivityAllocation.facility_id == facility_id,
                FinancingActivityAllocation.snapshot_id == snapshot.id,
                FinancingActivityAllocation.amount_kind == amount_kind,
            )
            .all()
        )
        for row in existing:
            db.delete(row)
        db.flush()

        created: List[FinancingActivityAllocation] = []
        share_sum = Decimal("0")
        amount_sum = Decimal("0")
        known = {
            "committed": snapshot.committed_amount,
            "disbursed": snapshot.disbursed_amount,
            "outstanding": snapshot.outstanding_amount,
            "taxonomy_assessment": snapshot.taxonomy_assessment_amount,
        }[amount_kind]

        for item in allocations:
            label = str(item.get("label") or "").strip()
            if not label or len(label) > 500:
                raise HTTPException(status_code=422, detail="Allocation label is required")
            share = _decimal_share(item.get("share"), "share")
            amount = _decimal_amount(item.get("amount"), "amount")
            if share is None and amount is None:
                raise HTTPException(status_code=422, detail="Allocation requires share or amount")
            if share is not None:
                share_sum += share
            if amount is not None:
                amount_sum += amount
            if share_sum > SHARE_MAX:
                raise HTTPException(
                    status_code=422,
                    detail="Allocation shares exceed one for this snapshot and amount basis",
                )
            if known is not None and amount_sum > known:
                raise HTTPException(
                    status_code=422,
                    detail="Allocated amounts exceed the known snapshot amount for this basis",
                )
            row = FinancingActivityAllocation(
                organization_id=organization_id,
                facility_id=facility.id,
                snapshot_id=snapshot.id,
                label=label,
                share=share,
                amount=amount,
                amount_kind=amount_kind,
            )
            db.add(row)
            created.append(row)
        db.flush()
        _audit(
            db,
            organization_id=organization_id,
            actor_id=actor_id,
            action="allocations.replaced",
            facility_id=facility.id,
            snapshot_id=snapshot.id,
            detail={
                "amount_kind": amount_kind,
                "count": len(created),
                "replaced_count": len(existing),
            },
        )
        _commit_with_audit(db)
        return {
            "snapshot_id": snapshot.id,
            "amount_kind": amount_kind,
            "items": [public_allocation(row) for row in created],
            "total": len(created),
        }
    except Exception:
        db.rollback()
        raise


def _snapshot_position_status(snapshot: Optional[FinancingPositionSnapshot]) -> Optional[str]:
    if snapshot is None:
        return None
    if snapshot.is_effective and snapshot.superseded_by_id is None:
        return "current"
    return "superseded"


def _linked_snapshot(
    db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID, snapshot_id: Optional[uuid.UUID]
) -> Optional[FinancingPositionSnapshot]:
    if snapshot_id is None:
        return None
    return (
        db.query(FinancingPositionSnapshot)
        .filter(
            FinancingPositionSnapshot.id == snapshot_id,
            FinancingPositionSnapshot.organization_id == organization_id,
            FinancingPositionSnapshot.facility_id == facility_id,
        )
        .first()
    )


def list_links(
    db: Session,
    organization_id: uuid.UUID,
    facility_id: uuid.UUID,
    *,
    include_pcaf: bool,
    include_pgt: bool,
) -> Dict[str, Any]:
    """Return confirmed facility assessments only.

    Historical PCAF rows that merely share a financing identity, and PGT drafts
    that were never bound to this facility, are not presented as facility assessments.
    """
    facility = _facility(db, organization_id, facility_id)
    pcaf_items: List[Dict[str, Any]] = []
    pgt_items: List[Dict[str, Any]] = []
    if include_pcaf:
        for row in (
            db.query(FinancedEmission)
            .filter(
                FinancedEmission.organization_id == organization_id,
                FinancedEmission.counterparty_id == facility.counterparty_id,
            )
            .all()
        ):
            if is_aggregate_formula(getattr(row, "formula_id", None)):
                continue
            if getattr(row, "financing_facility_id", None) != facility.id:
                continue
            snapshot = _linked_snapshot(db, organization_id, facility.id, getattr(row, "financing_snapshot_id", None))
            pcaf_items.append(
                {
                    "id": row.id,
                    "assessment_type": "pcaf",
                    "formula_id": row.formula_id,
                    "status": getattr(row, "status", None),
                    "reporting_year": extract_reporting_year(row) or getattr(row, "reporting_year", None),
                    "period_start": getattr(row, "financing_period_start", None),
                    "period_end": getattr(row, "financing_period_end", None),
                    "financing_position_date": snapshot.as_of_date if snapshot else None,
                    "financing_position_status": _snapshot_position_status(snapshot),
                    "financed_emissions": getattr(row, "financed_emissions", None),
                    "financing_snapshot_id": getattr(row, "financing_snapshot_id", None),
                    "href": None,
                }
            )
    if include_pgt:
        for row in (
            db.query(PgtAssessment)
            .filter(
                PgtAssessment.organization_id == organization_id,
                PgtAssessment.counterparty_id == facility.counterparty_id,
            )
            .all()
        ):
            bound_here = getattr(row, "financing_facility_id", None) == facility.id
            identity_only = (
                getattr(row, "financing_facility_id", None) is None
                and row.financing_instance_id == facility.instance_key
            )
            if not bound_here and not identity_only:
                continue
            snapshot = _linked_snapshot(db, organization_id, facility.id, getattr(row, "financing_snapshot_id", None))
            pgt_items.append(
                {
                    "id": row.id,
                    "assessment_type": "pgt",
                    "status": row.status,
                    "reporting_year": row.reporting_year,
                    "methodology_version": row.methodology_version,
                    "period_start": row.period_start,
                    "period_end": row.period_end,
                    "financing_position_date": snapshot.as_of_date if snapshot else None,
                    "financing_position_status": _snapshot_position_status(snapshot) if snapshot else "unbound",
                    "taxonomy_outcome": row.status,
                    "financing_snapshot_id": getattr(row, "financing_snapshot_id", None),
                    "confirmed_facility_binding": bound_here,
                }
            )
    return {"pcaf": pcaf_items, "pgt": pgt_items}


def list_history(
    db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID, *, limit: int = 50, offset: int = 0
) -> Dict[str, Any]:
    _facility(db, organization_id, facility_id)
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    rows = (
        db.query(FinancingAuditEvent)
        .filter(
            FinancingAuditEvent.organization_id == organization_id,
            FinancingAuditEvent.facility_id == facility_id,
        )
        .all()
    )
    rows.sort(key=lambda row: row.created_at, reverse=True)
    page = rows[offset : offset + limit]
    return {
        "items": [
            {
                "id": row.id,
                "action": row.action,
                "actor_id": row.actor_id,
                "facility_id": row.facility_id,
                "snapshot_id": row.snapshot_id,
                "allocation_id": row.allocation_id,
                "detail": {key: value for key, value in (row.detail or {}).items() if key != _CREATION_DIGEST},
                "created_at": row.created_at,
            }
            for row in page
        ],
        "total": len(rows),
        "limit": limit,
        "offset": offset,
    }


def financing_options_for_pgt(
    db: Session,
    organization_id: uuid.UUID,
    *,
    counterparty_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Selectable trusted financing identities for the PGT assessment picker."""
    register_enabled = os.environ.get(FEATURE_FLAG) == "1"
    facilities = _facility_identities(
        db, organization_id, include_metadata=register_enabled
    ).all() if _register_table_exists(db) else []
    # Decide ownership over all rows in the org. Filtering earlier can turn a
    # collision into an apparently trusted legacy option for the wrong borrower.
    facility_by_key = {row.instance_key: row for row in facilities}
    options: Dict[str, Dict[str, Any]] = {}

    if register_enabled:
        for facility in facilities:
            if counterparty_id is not None and facility.counterparty_id != counterparty_id:
                continue
            options[facility.instance_key] = {
                "financing_instance_id": facility.instance_key,
                "source": "facility",
                "facility_id": facility.id,
                "facility_reference": facility.facility_reference,
                "counterparty_id": facility.counterparty_id,
                "instrument_type": facility.instrument_type,
                "instrument_label": INSTRUMENT_LABELS.get(facility.instrument_type, facility.instrument_type),
                "instrument_other_description": facility.instrument_other_description,
                "currency": facility.currency,
            }

    keys_by_counterparty: Dict[str, Set[uuid.UUID]] = {}
    for key, cp in _pcaf_identity_rows(db, organization_id):
        keys_by_counterparty.setdefault(key, set()).add(cp)

    for key, counterparties in keys_by_counterparty.items():
        if len(counterparties) != 1:
            continue
        cp = next(iter(counterparties))
        if counterparty_id is not None and cp != counterparty_id:
            continue
        facility = facility_by_key.get(key)
        if facility is not None and (register_enabled or facility.counterparty_id != cp):
            continue
        options[key] = {
            "financing_instance_id": key,
            "source": "pcaf",
            "facility_id": None,
            "facility_reference": None,
            "counterparty_id": cp,
            "instrument_type": None,
            "instrument_label": "Legacy PCAF financing",
            "instrument_other_description": None,
            "currency": None,
        }

    items = sorted(options.values(), key=lambda row: (
        row["facility_reference"] or row["financing_instance_id"], row["financing_instance_id"]
    ))
    return {"items": items, "total": len(items)}
