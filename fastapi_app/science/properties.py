"""Chemical properties already present in the preview engines, and the gaps.

Preview molar masses may be read only for the existing flaring and venting
preview. They are not approved for a reportable inventory. Carbon mass
fractions are listed as missing. No fraction is invented.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from fastapi_app.ghg_calc.ipcc_common import FLARING_PRECISE_COMPONENT_FACTORS, VENTING_MOLAR_MASS

from .errors import ScientificRejection


@dataclass(frozen=True)
class ChemicalProperty:
    code: str
    kind: str
    value: Optional[Decimal]
    unit: str
    approval: str
    source: str
    reportable: bool


def _preview_molar(code: str, value: float) -> ChemicalProperty:
    return ChemicalProperty(
        code=code,
        kind="molar_mass",
        value=Decimal(str(value)),
        unit="g/mol",
        approval="preview",
        source="Existing flaring and venting preview constants in ipcc_common.",
        reportable=False,
    )


def _missing_fraction(code: str, label: str) -> ChemicalProperty:
    return ChemicalProperty(
        code=code,
        kind="carbon_mass_fraction",
        value=None,
        unit="kg C / kg fuel",
        approval="missing",
        source=label,
        reportable=False,
    )


PROPERTIES = {
    code: _preview_molar(code, float(VENTING_MOLAR_MASS[code]))
    for code in VENTING_MOLAR_MASS
}
for _code, _row in FLARING_PRECISE_COMPONENT_FACTORS.items():
    PROPERTIES.setdefault(_code, _preview_molar(_code, float(_row["molar_mass"])))

for _gap_code, _gap_label in (
    ("natural_gas", "No approved carbon mass fraction for natural gas."),
    ("furnace_oil", "No approved carbon mass fraction for furnace oil."),
    ("naphtha", "No approved carbon mass fraction for naphtha."),
    ("fuel_oil", "No approved carbon mass fraction for fuel oil."),
):
    PROPERTIES[_gap_code] = _missing_fraction(_gap_code, _gap_label)


def property_for_reportable(code: str) -> Decimal:
    found = PROPERTIES.get(code)
    if found is None or found.value is None or found.approval != "approved" or not found.reportable:
        raise ScientificRejection(
            f"{code} has no approved property for a reportable calculation."
        )
    return found.value


def preview_molar_mass(code: str) -> Decimal:
    found = PROPERTIES.get(code)
    if found is None or found.kind != "molar_mass" or found.value is None or found.approval != "preview":
        raise ScientificRejection(f"{code} is not a preview molar mass.")
    return found.value
