"""Exact calculator route to module code. Longest prefix wins."""

from __future__ import annotations

from typing import Dict, Optional


CALC_ROUTE_MODULES: Dict[str, str] = {
    "/uk/fuel": "corporate_stationary",
    "/epa/fuel": "corporate_stationary",
    "/epa/stationary": "corporate_stationary",
    "/ipcc/stationary": "corporate_stationary",
    "/ipcc/kitchen": "corporate_stationary",
    "/ipcc/power": "corporate_stationary",
    "/ipcc/heating": "corporate_stationary",
    "/ipcc/industry": "corporate_stationary",
    "/epa/mobile": "corporate_mobile",
    "/epa/mobile-fuel": "corporate_mobile",
    "/epa/on-road-gasoline": "corporate_mobile",
    "/epa/on-road-diesel": "corporate_mobile",
    "/epa/non-road": "corporate_mobile",
    "/ipcc/vehicular": "corporate_mobile",
    "/ipcc/road": "corporate_mobile",
    "/ipcc/road-vehicle": "corporate_mobile",
    "/ipcc/usa-vehicles": "corporate_mobile",
    "/ipcc/alt-fuel": "corporate_mobile",
    "/epa/refrigerant-leakage": "corporate_refrigerants",
    "/epa/refrigerant": "corporate_refrigerants",
    "/uk/refrigerant": "corporate_refrigerants",
    "/scope2/uk/electricity": "corporate_electricity",
    "/scope2/electricity": "corporate_electricity",
    "/electricity": "corporate_electricity",
    "/scope2/uk/heat-steam": "corporate_heat_steam",
    "/scope2/heat-steam": "corporate_heat_steam",
    "/heat-steam": "corporate_heat_steam",
    "/uk/passenger": "corporate_scope3",
    "/uk/delivery": "corporate_scope3",
    "/waste": "corporate_scope3",
    "/freight": "corporate_scope3",
    "/business-travel": "corporate_scope3",
    "/employee-commuting": "corporate_scope3",
    "/spend-based": "corporate_scope3",
    "/sold-products": "corporate_scope3",
    "/leased": "corporate_scope3",
    "/ipcc/flaring": "og_flaring_venting",
    "/ipcc/venting": "og_flaring_venting",
}


def module_for_calc_path(path: str) -> Optional[str]:
    marker = "/calc"
    index = path.find(marker)
    suffix = path[index + len(marker) :] if index >= 0 else path
    if suffix.startswith("/scope3"):
        return "corporate_scope3"
    suffix = suffix.rstrip("/") or "/"
    best_route = ""
    best_code: Optional[str] = None
    for route, code in CALC_ROUTE_MODULES.items():
        if suffix == route or suffix.startswith(route + "/"):
            if len(route) > len(best_route):
                best_route = route
                best_code = code
    return best_code
