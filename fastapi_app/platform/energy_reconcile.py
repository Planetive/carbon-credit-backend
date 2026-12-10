"""Read-only fuel series and electricity register checks.

Nothing here adds source series together, adds purchased electricity to
on-site generation, or changes a reported quantity.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal


def _text(value) -> str:
    return "" if value is None else str(value).strip().casefold()


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _shown(value):
    number = _number(value)
    return format(number, "f") if number is not None else None


def fuel_series_checks(records: list) -> list[dict]:
    groups = defaultdict(list)
    for record in records:
        for kind, state_name, quantity_name, unit_name in (
            ("volume", "volume_state", "volume_quantity", "volume_unit"),
            ("mass", "mass_state", "mass_quantity", "mass_unit"),
            ("calorific", "calorific_state", "calorific_quantity", "calorific_unit"),
            ("energy", "energy_state", "energy_quantity", "energy_unit"),
        ):
            state = getattr(record, state_name)
            if state not in {"reported", "explicit_zero"}:
                continue
            unit = getattr(record, unit_name)
            if _text(unit) == "":
                continue
            groups[(
                str(record.facility_id),
                str(record.period_start),
                str(record.period_end),
                record.record_class,
                record.fuel_family,
                kind,
                _text(unit),
            )].append(record)
    checks = []
    for key, rows in groups.items():
        by_series = defaultdict(list)
        for row in rows:
            by_series[row.source_series.strip()].append(_shown(getattr(
                row,
                {"volume": "volume_quantity", "mass": "mass_quantity", "calorific": "calorific_quantity", "energy": "energy_quantity"}[key[5]],
            )))
        series = [
            {"source_series": name, "quantities": quantities, "combined_total": None}
            for name, quantities in sorted(by_series.items())
        ]
        numeric = {tuple(item["quantities"]) for item in series}
        if len(series) == 1:
            status = "multiple_records" if len(series[0]["quantities"]) > 1 else "single_series"
        elif len(numeric) == 1:
            status = "suspected_overlap"
        else:
            status = "unconfirmed_boundary"
        checks.append({
            "facility_id": key[0],
            "period_start": key[1],
            "period_end": key[2],
            "record_class": key[3],
            "fuel_family": key[4],
            "measurement": key[5],
            "unit": rows[0].volume_unit if key[5] == "volume" else (
                rows[0].mass_unit if key[5] == "mass" else rows[0].calorific_unit if key[5] == "calorific" else rows[0].energy_unit
            ),
            "status": status,
            "series": series,
            "combined_total": None,
        })
    return checks


def electricity_reconciliation(readings: list, monthly: list) -> list[dict]:
    groups = defaultdict(lambda: {"readings": [], "monthly": []})
    for reading in readings:
        if reading.quantity_state not in {"reported", "explicit_zero"} or _text(reading.unit) == "":
            continue
        groups[(
            str(reading.facility_id), str(reading.meter_id), reading.source_series.strip(),
            reading.reading_band, _text(reading.unit),
        )]["readings"].append(reading)
    for row in monthly:
        if row.quantity_state not in {"reported", "explicit_zero"} or _text(row.unit) == "" or row.meter_id is None:
            continue
        groups[(
            str(row.facility_id), str(row.meter_id), row.source_series.strip(),
            row.reading_band, _text(row.unit),
        )]["monthly"].append(row)
    checks = []
    for key, bucket in groups.items():
        ordered = sorted(
            [row for row in bucket["readings"] if _number(row.quantity) is not None],
            key=lambda row: (row.read_on, str(row.id)),
        )
        if len(ordered) < 2 and not bucket["monthly"]:
            continue
        later = ordered[-1] if ordered else None
        delta = None
        if len(ordered) >= 2:
            earlier = ordered[-2]
            for candidate in ordered:
                if any(str(row.period_end) == str(candidate.read_on) for row in bucket["monthly"]):
                    later = candidate
            previous = [row for row in ordered if (row.read_on, str(row.id)) < (later.read_on, str(later.id))]
            if previous:
                earlier = previous[-1]
            delta = _number(later.quantity) - _number(earlier.quantity)
        roles = defaultdict(list)
        for row in bucket["monthly"]:
            roles[row.electricity_role].append(row)
        status = "readings_only"
        compared_role = None
        if len(roles) > 1:
            status = "not_combined"
        elif len(roles) == 1:
            role, rows = next(iter(roles.items()))
            compared_role = role
            if len(rows) != 1 or delta is None:
                status = "multiple_records" if len(rows) != 1 else "readings_only"
            else:
                monthly_quantity = _number(rows[0].quantity)
                covers = later is not None and str(rows[0].period_end) == str(later.read_on)
                if not covers:
                    status = "readings_only"
                elif monthly_quantity == delta:
                    status = "balanced"
                else:
                    status = "discrepancy"
        if delta is not None and delta < 0 and status == "readings_only":
            status = "discrepancy"
        checks.append({
            "facility_id": key[0],
            "meter_id": key[1],
            "source_series": key[2],
            "reading_band": key[3],
            "unit": later.unit if later is not None else bucket["monthly"][0].unit,
            "later_read_on": None if later is None else str(later.read_on),
            "status": status,
            "register_delta": _shown(delta) if delta is not None else None,
            "compared_role": compared_role,
            "readings_unchanged": True,
            "roles_combined": False,
        })
    return checks
