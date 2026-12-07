"""Methodology versions the engines already stamp on a result.

A new save may use only a selectable version. Older versions remain valid as
the pin on a stored row. Nothing here activates AR6 or a Noventra method.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import ScientificRejection


@dataclass(frozen=True)
class MethodologyVersion:
    version: str
    engine: str
    gwp_edition: str
    selectable: bool
    reportable: bool


VERSIONS = {
    item.version: item
    for item in (
        MethodologyVersion("epa_stationary_v1", "stationary_combustion", "AR5", False, True),
        MethodologyVersion("epa_stationary_biogenic_v1", "stationary_combustion", "AR5", True, True),
        MethodologyVersion("epa_mobile_v1", "mobile_combustion", "AR5", False, True),
        MethodologyVersion("epa_mobile_biogenic_v1", "mobile_combustion", "AR5", True, True),
        MethodologyVersion("epa_refrigerant_v1", "refrigerant_leakage", "AR5", True, True),
        MethodologyVersion("scope2_location_electricity_v1", "purchased_electricity", "AR5", True, True),
        MethodologyVersion("scope2_uk_location_electricity_v1", "purchased_electricity", "AR5", True, True),
        MethodologyVersion("scope2_purchased_heat_steam_v1", "purchased_heat_steam", "AR5", True, True),
        MethodologyVersion("scope2_uk_purchased_heat_steam_v1", "purchased_heat_steam", "AR5", True, True),
        MethodologyVersion("scope3_verified_activity_v1", "scope3", "AR5", True, True),
        MethodologyVersion("activity_data", "legacy_import", "AR5", False, False),
        MethodologyVersion("uop-separate-lookthrough", "use_of_proceeds", "AR5", False, False),
        MethodologyVersion("uop-integrated-lookthrough", "use_of_proceeds", "AR5", False, False),
        MethodologyVersion("uop-issuer-reported", "use_of_proceeds", "AR5", False, False),
        MethodologyVersion("ssp-lookthrough", "securitization", "AR5", False, False),
        MethodologyVersion("ssp-reported-pool", "securitization", "AR5", False, False),
    )
}


def methodology_for_new_save(version: str) -> MethodologyVersion:
    found = VERSIONS.get(str(version or "").strip())
    if found is None:
        raise ScientificRejection(f"Unsupported methodology version: {version}")
    if not found.selectable or not found.reportable:
        raise ScientificRejection(f"{found.version} is not selectable for a new reportable save.")
    if found.gwp_edition != "AR5":
        raise ScientificRejection(f"{found.version} is not pinned to the approved AR5 library.")
    return found
