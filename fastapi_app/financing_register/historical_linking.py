"""PGT.4A.5 — Historical PCAF ↔ Financing Register discovery and confirmed linking.

Read-only discovery never invents identifiers or amounts. Confirmed linking creates a
facility that reuses an existing trusted PCAF financing_instance_id and leaves all
position amounts null unless the user later records a dated snapshot explicitly.
PCAF calculation rows are never rewritten.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session, load_only

from ..financing_instance import (
    extract_financing_instance_id,
    extract_reporting_year,
    is_aggregate_formula,
)
from ..ghg_models import FinancedEmission
from ..portfolio_models import Counterparty
from . import service
from .models import FinancingFacility, FinancingPositionSnapshot

# Explicit synthetic/test provenance — never amount magnitude.
SYNTHETIC_TEST_PURPOSE_TAG = "[synthetic-test-fixture]"
SYNTHETIC_TEST_REFERENCE_PREFIXES = (
    "SYNTHETIC-TEST-",
    "TEST-EXTREME-",
    "SMOKE-PRECISION-",
)


def is_synthetic_test_facility(facility: FinancingFacility) -> bool:
    reference = str(facility.facility_reference or "")
    purpose = str(facility.purpose or "")
    if SYNTHETIC_TEST_PURPOSE_TAG in purpose:
        return True
    return any(reference.startswith(prefix) for prefix in SYNTHETIC_TEST_REFERENCE_PREFIXES)


def _pcaf_rows(db: Session, organization_id: uuid.UUID) -> List[FinancedEmission]:
    query = db.query(FinancedEmission).filter(FinancedEmission.organization_id == organization_id)
    if isinstance(db, Session):
        query = query.options(
            load_only(
                FinancedEmission.id,
                FinancedEmission.organization_id,
                FinancedEmission.counterparty_id,
                FinancedEmission.formula_id,
                FinancedEmission.formula_name,
                FinancedEmission.calc_kind,
                FinancedEmission.inputs,
                FinancedEmission.results,
                FinancedEmission.status,
                FinancedEmission.financed_emissions,
                FinancedEmission.attribution_factor,
            )
        )
    return list(query.all())


def _dated_pcaf_hints(row: FinancedEmission) -> Dict[str, Any]:
    """Surface only what PCAF already stores. Never treat as facility outstanding."""
    inputs = row.inputs if isinstance(row.inputs, dict) else {}
    year = extract_reporting_year(row)
    hints: Dict[str, Any] = {
        "reporting_year": year,
        "pcaf_calculation_id": str(row.id),
        "formula_id": row.formula_id,
        "calc_kind": row.calc_kind,
        "status": getattr(row, "status", None),
        # Explicitly labelled so UI cannot confuse these with register positions.
        "pcaf_financed_emissions": None
        if row.financed_emissions is None
        else format(row.financed_emissions, "f"),
        "pcaf_attribution_factor": None
        if row.attribution_factor is None
        else format(row.attribution_factor, "f"),
        "note": (
            "PCAF attribution and financed-emissions totals are methodology outputs. "
            "They must never be copied as facility outstanding, committed, or disbursed amounts."
        ),
    }
    # Optional input keys that may exist on historical calculators — exposed as opaque hints only.
    for key in (
        "outstanding_amount",
        "outstanding",
        "loan_amount",
        "exposure_amount",
        "currency",
        "as_of_date",
        "period_start",
        "period_end",
    ):
        if key in inputs and inputs[key] not in (None, ""):
            hints[f"pcaf_input_{key}"] = inputs[key]
    return hints


def discover_historical_pcaf_links(
    db: Session,
    organization_id: uuid.UUID,
    *,
    counterparty_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Read-only discovery of PCAF financing identities vs Financing Register facilities."""
    if not service._register_table_exists(db):
        raise HTTPException(status_code=503, detail="Financing register is not available")

    facilities = (
        db.query(FinancingFacility)
        .filter(FinancingFacility.organization_id == organization_id)
        .all()
    )
    facility_by_key = {row.instance_key: row for row in facilities}
    snapshots_by_facility: Dict[uuid.UUID, List[FinancingPositionSnapshot]] = defaultdict(list)
    if facilities:
        for snap in (
            db.query(FinancingPositionSnapshot)
            .filter(
                FinancingPositionSnapshot.organization_id == organization_id,
                FinancingPositionSnapshot.facility_id.in_([f.id for f in facilities]),
            )
            .all()
        ):
            snapshots_by_facility[snap.facility_id].append(snap)

    counterparties = {
        row.id: row.name
        for row in db.query(Counterparty)
        .filter(Counterparty.organization_id == organization_id)
        .all()
    }

    # Group non-aggregate PCAF rows by instance key.
    by_key: Dict[str, List[FinancedEmission]] = defaultdict(list)
    missing_identifier: List[Dict[str, Any]] = []
    for row in _pcaf_rows(db, organization_id):
        if is_aggregate_formula(row.formula_id):
            continue
        if counterparty_id is not None and row.counterparty_id != counterparty_id:
            continue
        key = extract_financing_instance_id(row.inputs)
        if not key:
            missing_identifier.append(
                {
                    "pcaf_calculation_id": str(row.id),
                    "counterparty_id": str(row.counterparty_id) if row.counterparty_id else None,
                    "counterparty_name": counterparties.get(row.counterparty_id) if row.counterparty_id else None,
                    "formula_id": row.formula_id,
                    "reporting_year": extract_reporting_year(row),
                    "status": "missing_identifier",
                    "note": "Historical PCAF row has no financing_instance_id; it cannot be linked and will not be assigned one automatically.",
                }
            )
            continue
        by_key[key].append(row)

    linked: List[Dict[str, Any]] = []
    linkable: List[Dict[str, Any]] = []
    ambiguous: List[Dict[str, Any]] = []
    conflicts: List[Dict[str, Any]] = []

    for key, rows in sorted(by_key.items(), key=lambda item: item[0]):
        cps: Set[uuid.UUID] = {row.counterparty_id for row in rows if row.counterparty_id is not None}
        years = sorted({y for y in (extract_reporting_year(row) for row in rows) if y})
        dated = [_dated_pcaf_hints(row) for row in rows]
        facility = facility_by_key.get(key)

        base = {
            "financing_instance_id": key,
            "pcaf_calculation_count": len(rows),
            "reporting_years": years,
            "counterparty_ids": [str(cp) for cp in sorted(cps, key=str)],
            "counterparty_names": [counterparties.get(cp) or str(cp) for cp in sorted(cps, key=str)],
            "dated_pcaf_information": dated,
            "facility_positions": [],
        }

        if len(cps) > 1:
            ambiguous.append(
                {
                    **base,
                    "status": "duplicate_or_ambiguous_identity",
                    "linkable": False,
                    "reason": "Same financing_instance_id appears on more than one counterparty within the organisation",
                }
            )
            continue

        if not cps:
            missing_identifier.append(
                {
                    "financing_instance_id": key,
                    "pcaf_calculation_id": str(rows[0].id),
                    "counterparty_id": None,
                    "status": "missing_counterparty",
                    "note": "PCAF rows lack a counterparty; cross-borrower linking is refused.",
                }
            )
            continue

        cp = next(iter(cps))
        if facility is not None and facility.counterparty_id != cp:
            conflicts.append(
                {
                    **base,
                    "status": "counterparty_conflict",
                    "linkable": False,
                    "facility_id": str(facility.id),
                    "facility_counterparty_id": str(facility.counterparty_id),
                    "pcaf_counterparty_id": str(cp),
                    "reason": "Facility already owns this instance key for a different counterparty",
                }
            )
            continue

        if facility is not None:
            positions = []
            for snap in snapshots_by_facility.get(facility.id, []):
                positions.append(
                    {
                        "snapshot_id": str(snap.id),
                        "reporting_year": snap.reporting_year,
                        "period_start": snap.period_start.isoformat() if snap.period_start else None,
                        "period_end": snap.period_end.isoformat() if snap.period_end else None,
                        "as_of_date": snap.as_of_date.isoformat() if snap.as_of_date else None,
                        "currency": snap.currency,
                        "outstanding_amount": None
                        if snap.outstanding_amount is None
                        else format(snap.outstanding_amount, "f"),
                        "committed_amount": None
                        if snap.committed_amount is None
                        else format(snap.committed_amount, "f"),
                        "is_effective": bool(snap.is_effective),
                    }
                )
            linked.append(
                {
                    **base,
                    "status": "already_linked",
                    "linkable": False,
                    "facility_id": str(facility.id),
                    "facility_reference": facility.facility_reference,
                    "counterparty_id": str(cp),
                    "facility_positions": positions,
                    "synthetic_test_fixture": is_synthetic_test_facility(facility),
                }
            )
            continue

        linkable.append(
            {
                **base,
                "status": "unlinked_linkable",
                "linkable": True,
                "counterparty_id": str(cp),
                "suggested_facility_reference": f"PCAF-{key[:8].upper()}",
                "amounts_inferred": False,
                "initial_snapshot_required": False,
                "note": (
                    "Linking creates a Financing Register facility that reuses this PCAF "
                    "financing_instance_id. Position amounts remain null until separately confirmed."
                ),
            }
        )

    return {
        "organization_id": str(organization_id),
        "counterparty_id": str(counterparty_id) if counterparty_id else None,
        "summary": {
            "already_linked": len(linked),
            "unlinked_linkable": len(linkable),
            "duplicate_or_ambiguous": len(ambiguous),
            "counterparty_conflicts": len(conflicts),
            "missing_identifiers": len(missing_identifier),
        },
        "already_linked": linked,
        "unlinked_linkable": linkable,
        "duplicate_or_ambiguous": ambiguous,
        "counterparty_conflicts": conflicts,
        "missing_identifiers": missing_identifier,
        "rules": {
            "never_infer_amounts": True,
            "never_infer_reporting_year_or_currency": True,
            "never_substitute_pcaf_attribution_for_outstanding": True,
            "never_assign_missing_identifiers": True,
            "no_cross_counterparty_linking": True,
            "no_cross_organisation_linking": True,
            "no_automatic_backfill": True,
            "explicit_confirmation_required": True,
            "pcaf_rows_preserved": True,
        },
    }


def confirm_historical_pcaf_link(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    body: Dict[str, Any],
    *,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a facility that reuses a trusted PCAF key after explicit confirmation.

    Position amounts are never copied from PCAF. initial_snapshot is rejected on this path
    so outstanding cannot be silently backfilled from attribution or exposure figures.
    """
    if not body.get("confirm_historical_link") is True:
        raise HTTPException(
            status_code=422,
            detail="confirm_historical_link must be true to create a historical PCAF link",
        )
    if body.get("initial_snapshot") is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                "Historical PCAF linking leaves financing amounts null. "
                "Record dated positions separately after the facility exists."
            ),
        )

    instance_key = str(body.get("financing_instance_id") or body.get("reuse_financing_instance_id") or "").strip()
    if not instance_key:
        raise HTTPException(status_code=422, detail="financing_instance_id is required")

    try:
        counterparty_id = uuid.UUID(str(body["counterparty_id"]))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="counterparty_id is required") from exc

    # Re-run discovery gate so ambiguous/conflicted keys cannot be forced through.
    discovery = discover_historical_pcaf_links(db, organization_id, counterparty_id=counterparty_id)
    candidate = next(
        (row for row in discovery["unlinked_linkable"] if row["financing_instance_id"] == instance_key),
        None,
    )
    if candidate is None:
        if any(row["financing_instance_id"] == instance_key for row in discovery["already_linked"]):
            raise HTTPException(status_code=409, detail="Facility already exists for this financing instance key")
        if any(row["financing_instance_id"] == instance_key for row in discovery["duplicate_or_ambiguous"]):
            raise HTTPException(status_code=422, detail="Financing instance key is ambiguous across counterparties")
        if any(row["financing_instance_id"] == instance_key for row in discovery["counterparty_conflicts"]):
            raise HTTPException(status_code=409, detail="Financing instance key conflicts with another counterparty facility")
        raise HTTPException(
            status_code=422,
            detail="Financing instance key is not a trusted unlinked PCAF record for this counterparty",
        )

    reference = str(body.get("facility_reference") or candidate["suggested_facility_reference"]).strip()
    payload = {
        "counterparty_id": counterparty_id,
        "facility_reference": reference,
        "instrument_type": str(body.get("instrument_type") or "term_loan"),
        "instrument_other_description": body.get("instrument_other_description"),
        "purpose": body.get("purpose")
        or "Historical PCAF financing identity linked to Financing Register (amounts not inferred)",
        "currency": str(body.get("currency") or "").strip().upper(),
        "origination_date": body.get("origination_date"),
        "maturity_date": body.get("maturity_date"),
        "status": body.get("status") or "active",
        "reuse_financing_instance_id": instance_key,
        "initial_snapshot": None,
    }
    if len(payload["currency"]) != 3:
        raise HTTPException(
            status_code=422,
            detail="currency is required (three-letter code). It is not inferred from PCAF records.",
        )

    facility, replayed = service.create_or_replay_facility(
        db,
        organization_id,
        actor_id,
        payload,
        idempotency_key,
    )

    # Append a dedicated audit marker when this was a fresh historical link.
    if not replayed:
        facility_id = uuid.UUID(str(facility["id"]))
        service._audit(
            db,
            organization_id=organization_id,
            actor_id=actor_id,
            action="facility.historical_pcaf_linked",
            facility_id=facility_id,
            detail={
                "financing_instance_id": instance_key,
                "counterparty_id": str(counterparty_id),
                "pcaf_calculation_count": candidate["pcaf_calculation_count"],
                "reporting_years": candidate["reporting_years"],
                "amounts_inferred": False,
                "pcaf_rows_preserved": True,
                "confirm_historical_link": True,
            },
        )
        service._commit_with_audit(db)
        # Refresh public view after the extra audit commit.
        facility = service.get_facility(db, organization_id, facility_id)

    return {
        "facility": facility,
        "replayed": replayed,
        "historical_pcaf_link": True,
        "financing_instance_id": instance_key,
        "amounts_inferred": False,
        "pcaf_rows_preserved": True,
        "label": "Historical PCAF identity linked — financing amounts not inferred",
    }
