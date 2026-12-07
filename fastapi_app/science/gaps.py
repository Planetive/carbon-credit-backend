"""Scientific data Noventra still needs. Identifiers only. No factor values."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OpenRequirement:
    code: str
    subject: str
    reason: str


OPEN_REQUIREMENTS = (
    OpenRequirement(
        "pakistan_grid_electricity",
        "Pakistan electricity",
        "No approved location-based Pakistan grid factor. A legacy screen constant is not an approved factor row.",
    ),
    OpenRequirement(
        "ar6_gwp",
        "AR6 GWP",
        "No verified AR6 100-year values are loaded. AR6 cannot be selected.",
    ),
    OpenRequirement(
        "pta_process",
        "PTA process",
        "No approved industrial process factor for PTA. The module stays planned.",
    ),
    OpenRequirement(
        "industrial_wastewater",
        "Industrial wastewater",
        "No approved IPCC industrial wastewater factors. COD, BOD, and treatment path are not loaded.",
    ),
    OpenRequirement(
        "pakistan_fuel_composition",
        "Pakistan fuel composition",
        "No approved furnace-oil grade or site gas analysis. EPA fuel names are not a Pakistan official factor.",
    ),
    OpenRequirement(
        "carbon_mass_fractions",
        "Carbon mass fractions",
        "Natural gas, furnace oil, naphtha, and fuel oil have no approved carbon mass fraction.",
    ),
    OpenRequirement(
        "sf6_nameplate",
        "SF6",
        "The refrigerant engine refuses SF6. No approved nameplate method or factor is loaded.",
    ),
    OpenRequirement(
        "purchased_cooling",
        "Purchased cooling",
        "Deferred. No factor is activated.",
    ),
    OpenRequirement(
        "market_based_electricity",
        "Market-based electricity",
        "Deferred. Location-based electricity remains the reportable method.",
    ),
)
