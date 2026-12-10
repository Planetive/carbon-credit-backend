"""Stock identity for reported material movements. Does not rewrite quantities or calculate emissions."""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

NUMERIC = {"reported", "explicit_zero"}
SPLIT_FEEDS = {"fresh", "recycled", "unknown"}


def _decimal(row: dict) -> Optional[Decimal]:
    state = row["quantity_state"]
    if state == "explicit_zero":
        return Decimal("0")
    if state != "reported" or row.get("quantity") is None:
        return None
    return Decimal(str(row["quantity"]))


def _sum(rows: list[dict], movement_type: str, *, origin: Optional[str] = None) -> tuple[Decimal, int]:
    total = Decimal("0")
    count = 0
    for row in rows:
        if row["movement_type"] != movement_type:
            continue
        if origin is not None and row.get("quantity_origin", "reported") != origin:
            continue
        value = _decimal(row)
        if value is None:
            continue
        total += value
        count += 1
    return total, count


def _unit_key(unit: Optional[str]) -> str:
    return (unit or "").strip().casefold()


def _class_amounts(rows: list[dict], movement_type: str) -> dict[str, str]:
    amounts: dict[str, str] = {}
    for feed in ("fresh", "recycled", "unknown", "not_applicable"):
        class_rows = [row for row in rows if row.get("feed_class") == feed]
        amount, count = _sum(class_rows, movement_type, origin="reported")
        inferred, inferred_count = _sum(class_rows, movement_type, origin="inferred")
        if count and inferred_count:
            amounts[feed] = str(amount)
            amounts[f"{feed}_inferred"] = str(inferred)
        elif count:
            amounts[feed] = str(amount)
        elif inferred_count:
            amounts[f"{feed}_inferred"] = str(inferred)
    return amounts


def reconcile_stock(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (
            str(row["facility_id"]),
            str(row["material_id"]),
            str(row["period_start"]),
            str(row["period_end"]),
            (row.get("inventory_boundary") or "").strip(),
            _unit_key(row.get("unit")),
        )
        groups.setdefault(key, []).append(row)
    return [_group(key, items) for key, items in groups.items()]


def _group(key: tuple, rows: list[dict]) -> dict:
    facility_id, material_id, period_start, period_end, boundary, unit_key = key
    display_unit = next((row.get("unit") for row in rows if (row.get("unit") or "").strip()), "") or ""
    opening, opening_count = _sum(rows, "opening_stock")
    closing, closing_count = _sum(rows, "closing_stock")
    receipts, _receipt_count = _sum(rows, "receipt")
    transfer_in, _ = _sum(rows, "transfer_in")
    transfer_out, _ = _sum(rows, "transfer_out")
    increase, _ = _sum(rows, "adjustment_increase")
    decrease, _ = _sum(rows, "adjustment_decrease")
    reported_consumption, reported_count = _sum(rows, "consumption", origin="reported")
    inferred_consumption, inferred_count = _sum(rows, "consumption", origin="inferred")
    feed_classes = {
        row.get("feed_class")
        for row in rows
        if row["movement_type"] in {"receipt", "consumption"}
        and _decimal(row) is not None
        and row.get("feed_class") in SPLIT_FEEDS
    }
    withheld = sum(1 for row in rows if _decimal(row) is None)
    result = {
        "facility_id": facility_id,
        "material_id": material_id,
        "period_start": period_start,
        "period_end": period_end,
        "inventory_boundary": boundary,
        "unit": display_unit,
        "opening": str(opening) if opening_count else None,
        "receipts": str(receipts),
        "receipts_by_feed": _class_amounts(rows, "receipt"),
        "reported_consumption": str(reported_consumption) if reported_count else None,
        "inferred_consumption": str(inferred_consumption) if inferred_count else None,
        "consumption_by_feed": _class_amounts(rows, "consumption"),
        "closing": str(closing) if closing_count else None,
        "status": "insufficient",
        "expected_closing": None,
        "consumption_basis": None,
        "note": "",
    }
    if not unit_key or unit_key == "unknown" or not boundary:
        result["receipts"] = None
        result["note"] = "The unit or inventory boundary is not comparable."
        return result
    if len(feed_classes) > 1:
        result["status"] = "not_combined"
        result["receipts"] = None
        result["reported_consumption"] = None
        result["inferred_consumption"] = None
        result["note"] = (
            "Fresh, recycled, and unknown quantities stay in their own classes. "
            "They were not added into one feed or one stock identity."
        )
        return result
    if opening_count != 1 or closing_count != 1:
        result["note"] = "Opening stock and closing stock each need one numeric quantity before the identity is checked."
        return result
    if reported_count:
        consumption = reported_consumption
        result["consumption_basis"] = "reported"
    elif inferred_count:
        consumption = inferred_consumption
        result["consumption_basis"] = "inferred"
    else:
        consumption = Decimal("0")
        result["consumption_basis"] = "none"
    expected = opening + receipts + transfer_in - transfer_out - consumption + increase - decrease
    result["expected_closing"] = str(expected)
    result["status"] = "balanced" if expected == closing else "discrepancy"
    notes = []
    if result["status"] == "discrepancy":
        notes.append("The reported closing stock differs from the stock identity. Reported quantities were not changed.")
    if feed_classes == {"unknown"}:
        notes.append("Unknown feed is not treated as fresh material.")
    if result["consumption_basis"] == "inferred":
        notes.append("Consumption in the identity is inferred from stock movements, not a reported consumption quantity.")
    elif inferred_count and reported_count:
        notes.append("Inferred consumption is shown separately and was not added to reported consumption.")
    if result["consumption_basis"] == "none":
        notes.append("No consumption quantity was reported, so none was inferred.")
    if withheld:
        notes.append("Rows without a numeric quantity were left out of the identity.")
    result["note"] = " ".join(notes)
    return result
