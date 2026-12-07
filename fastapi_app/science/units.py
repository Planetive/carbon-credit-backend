"""Dimensional checks and conversions that already exist in the engines.

Unknown units are rejected. A fuel's heating value is never invented. The
gallon, mile, and short-ton factors are the literals already used by
unit_conversions, mobile combustion, and Scope 3 freight. They are not
reconciled to new physical constants.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, Optional, Tuple

from .errors import ScientificRejection

_MASS = "mass"
_ENERGY = "energy"
_VOLUME = "volume"
_DISTANCE = "distance"
_EMISSION = "emission"

_DIMENSION: Dict[str, str] = {
    "kg": _MASS,
    "t": _MASS,
    "tonne": _MASS,
    "short ton": _MASS,
    "mmbtu": _ENERGY,
    "kwh": _ENERGY,
    "mwh": _ENERGY,
    "gwh": _ENERGY,
    "twh": _ENERGY,
    "l": _VOLUME,
    "gal": _VOLUME,
    "gallon": _VOLUME,
    "m3": _VOLUME,
    "km": _DISTANCE,
    "mile": _DISTANCE,
    "tco2e": _EMISSION,
    "kgco2e": _EMISSION,
    "ktco2e": _EMISSION,
    "mtco2e": _EMISSION,
}

# Existing literals. Direction matters: mile→km and km→mile are not forced to invert.
_FACTOR: Dict[Tuple[str, str], Decimal] = {
    ("gal", "l"): Decimal("3.78541"),
    ("gallon", "l"): Decimal("3.78541"),
    ("m3", "l"): Decimal("1000"),
    ("kg", "t"): Decimal("0.001"),
    ("kg", "tonne"): Decimal("0.001"),
    ("short ton", "kg"): Decimal("907.18474"),
    ("kwh", "mwh"): Decimal("0.001"),
    ("gwh", "mwh"): Decimal("1000"),
    ("twh", "mwh"): Decimal("1000000"),
    ("tco2e", "tco2e"): Decimal("1"),
    ("ktco2e", "tco2e"): Decimal("1000"),
    ("mtco2e", "tco2e"): Decimal("1000000"),
    ("kgco2e", "tco2e"): Decimal("0.001"),
    ("mile", "km"): Decimal("1.60934"),
    ("km", "mile"): Decimal("0.621371"),
}

_HHV_PAIRS = {
    ("short ton", "mmbtu per short ton"),
    ("gallon", "mmbtu per gallon"),
    ("gal", "mmbtu per gallon"),
    ("scf", "mmbtu per scf"),
}


def _key(unit: str) -> str:
    text = " ".join(str(unit or "").strip().lower().replace("³", "3").split())
    aliases = {
        "tonnes": "tonne",
        "tons": "short ton",
        "us gallon": "gallon",
        "gallons": "gallon",
        "litre": "l",
        "litres": "l",
        "liter": "l",
        "liters": "l",
        "mm btu": "mmbtu",
        "miles": "mile",
        "kilometer": "km",
        "kilometers": "km",
        "t co2e": "tco2e",
        "kg co2e": "kgco2e",
    }
    return aliases.get(text, text)


def dimension(unit: str) -> str:
    found = _DIMENSION.get(_key(unit))
    if found is None:
        raise ScientificRejection(f"Unsupported unit: {unit}")
    return found


def convert(value: Decimal, from_unit: str, to_unit: str) -> Tuple[Decimal, Decimal]:
    """Return (converted value, factor). Rejects a cross-dimension request."""
    source = _key(from_unit)
    target = _key(to_unit)
    if source not in _DIMENSION or target not in _DIMENSION:
        raise ScientificRejection(f"Unsupported unit conversion: {from_unit} to {to_unit}")
    if _DIMENSION[source] != _DIMENSION[target]:
        raise ScientificRejection(
            f"Incompatible units: {from_unit} is {_DIMENSION[source]} and {to_unit} is {_DIMENSION[target]}."
        )
    if source == target:
        return value, Decimal("1")
    factor = _FACTOR.get((source, target))
    if factor is None:
        raise ScientificRejection(f"No approved conversion from {from_unit} to {to_unit}.")
    return value * factor, factor


def fuel_energy(quantity: Decimal, quantity_unit: str, heating_value: Optional[Decimal], heating_value_unit: Optional[str]) -> Decimal:
    """Quantity times an approved heating value. A missing heating value is refused."""
    if heating_value is None or not str(heating_value_unit or "").strip():
        raise ScientificRejection(
            "Fuel energy conversion requires an approved heating value. None is invented."
        )
    if heating_value < 0:
        raise ScientificRejection("Heating value must be zero or greater.")
    pair = (_key(quantity_unit), " ".join(str(heating_value_unit).strip().lower().split()))
    if pair not in _HHV_PAIRS:
        raise ScientificRejection(
            f"No approved heating-value unit for {quantity_unit} in {heating_value_unit}."
        )
    return quantity * heating_value
