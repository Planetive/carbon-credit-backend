"""Backend-authoritative module registry. Codes and status only. No formulas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class MethodSpec:
    method_id: str
    reportable: bool
    generic_write: bool


@dataclass(frozen=True)
class ModuleSpec:
    code: str
    name: str
    description: str
    status: str  # active | preview | planned | deferred
    industries: Tuple[str, ...]
    activities: Tuple[str, ...]
    methods: Tuple[MethodSpec, ...]
    permissions: Tuple[str, ...]
    dependencies: Tuple[str, ...]

    @property
    def callable(self) -> bool:
        return self.status == "active"

    @property
    def reporting_eligible(self) -> bool:
        """Active module with at least one method that is allowed in a report.

        Entitlement does not flip this. Preview, planned, deferred, and
        incomplete save paths stay False.
        """
        return self.status == "active" and any(method.reportable for method in self.methods)


INDUSTRY_CODES = (
    "financial_services",
    "oil_and_gas",
    "chemical_manufacturing",
    "agriculture",
    "technology",
    "electronics",
    "other",
)

CUSTOMER_TYPES = ("corporate_operator", "financial_institution", "mixed")
ACCESS_MODES = ("legacy", "enforced")

CORPORATE_CALC_MODULES = (
    "corporate_stationary",
    "corporate_mobile",
    "corporate_refrigerants",
    "corporate_electricity",
    "corporate_heat_steam",
    "corporate_scope3",
    "corporate_legacy_import",
)


def _m(method_id: str, *, reportable: bool, generic_write: bool = False) -> MethodSpec:
    return MethodSpec(method_id, reportable, generic_write)


_ALL = INDUSTRY_CODES

MODULES: Dict[str, ModuleSpec] = {
    spec.code: spec
    for spec in (
        ModuleSpec(
            "corporate_stationary",
            "Stationary combustion",
            "Fuel burned in boilers, heaters, furnaces, and generators.",
            "active",
            _ALL,
            ("stationary_combustion",),
            (
                _m("epa_stationary", reportable=True),
                _m("epa_stationary_biogenic_v1", reportable=True),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "corporate_mobile",
            "Mobile combustion",
            "Vehicles and non-road equipment.",
            "active",
            _ALL,
            ("mobile_combustion",),
            (
                _m("epa_mobile_v1", reportable=True),
                _m("epa_mobile_biogenic_v1", reportable=True),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "corporate_refrigerants",
            "Refrigerant leakage",
            "HVAC and process chiller leakage. SF6 stays excluded.",
            "active",
            _ALL,
            ("refrigerant_leakage",),
            (_m("epa_refrigerant_v1", reportable=True),),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "corporate_electricity",
            "Purchased electricity",
            "Location-based purchased electricity. Market-based electricity is a separate deferred module.",
            "active",
            _ALL,
            ("purchased_electricity",),
            (
                _m("location_based", reportable=True),
                _m("scope2_location_electricity_v1", reportable=True),
                _m("scope2_uk_location_electricity_v1", reportable=True),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "corporate_heat_steam",
            "Purchased heat and steam",
            "Heat or steam bought from another organization. Purchased cooling is deferred.",
            "active",
            _ALL,
            ("purchased_heat_steam",),
            (
                _m("purchased_energy", reportable=True),
                _m("scope2_purchased_heat_steam_v1", reportable=True),
                _m("scope2_uk_purchased_heat_steam_v1", reportable=True),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "corporate_scope3",
            "Scope 3",
            "Value-chain categories already implemented, including verified saves.",
            "active",
            _ALL,
            ("scope3",),
            (
                _m("scope3_verified_activity_v1", reportable=True),
                _m("category3_a_wtt_fuels", reportable=True),
                _m("fuel_combustion", reportable=True),
                _m("purchased_electricity", reportable=True),
                _m("purchased_heat_steam", reportable=True),
                _m("refrigerant_leakage", reportable=True),
                _m("documented_allocation", reportable=True),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "industrial_operations",
            "Industrial operations",
            "Equipment, meters, production, materials, fuel, electricity, and workbook import. This register does not calculate emissions.",
            "deferred",
            _ALL,
            ("equipment", "meters", "production", "materials", "fuel", "electricity", "import"),
            (),
            ("can_view", "can_edit_activities"),
            (),
        ),
        ModuleSpec(
            "corporate_legacy_import",
            "Legacy activity import",
            "Generic activity rows. Client totals are stored as unverified imports, not calculator results.",
            "active",
            _ALL,
            ("legacy_import",),
            (_m("activity_data", reportable=False, generic_write=True),),
            ("can_view", "can_edit_activities"),
            (),
        ),
        ModuleSpec(
            "pcaf_financed",
            "Financed emissions",
            "PCAF financed emissions for loans and investments.",
            "active",
            ("financial_services",),
            ("financed_emissions",),
            (_m("finance", reportable=True),),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "pcaf_facilitated",
            "Facilitated emissions",
            "Facilitated emissions where the organization does not hold the financing.",
            "active",
            ("financial_services",),
            ("facilitated_emissions",),
            (_m("facilitated", reportable=True),),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "pcaf_uop",
            "Use of Proceeds",
            "Use of Proceeds assessments. Reportable Save stays off until the release flag is on.",
            "active",
            ("financial_services",),
            ("use_of_proceeds",),
            (
                _m("uop-separate-lookthrough", reportable=False),
                _m("uop-integrated-lookthrough", reportable=False),
                _m("uop-issuer-reported", reportable=False),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "pcaf_securitization",
            "Securitization",
            "Structured-product and securitization assessments. Reportable Save stays off until the release flag is on.",
            "active",
            ("financial_services",),
            ("securitization",),
            (
                _m("ssp-lookthrough", reportable=False),
                _m("ssp-reported-pool", reportable=False),
            ),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "og_flaring_venting",
            "Flaring and venting",
            "Existing screen is not in the verified inventory.",
            "preview",
            ("oil_and_gas",),
            ("flaring", "venting"),
            (),
            ("can_view",),
            (),
        ),
        ModuleSpec(
            "chem_pta_process",
            "PTA process emissions",
            "Not built. A grant cannot make this reportable.",
            "planned",
            ("chemical_manufacturing",),
            ("pta_process",),
            (),
            ("can_view", "can_calculate"),
            ("corporate_stationary",),
        ),
        ModuleSpec(
            "shared_wastewater",
            "Industrial wastewater",
            "Not built.",
            "planned",
            ("chemical_manufacturing", "oil_and_gas", "agriculture"),
            ("wastewater",),
            (),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "shared_sf6",
            "SF6 leakage",
            "Not built. The refrigerant engine continues to refuse SF6.",
            "planned",
            ("chemical_manufacturing", "electronics"),
            ("sf6_leakage",),
            (),
            ("can_view", "can_calculate"),
            (),
        ),
        ModuleSpec(
            "market_based_electricity",
            "Market-based electricity",
            "Deferred. Location-based electricity is the active method.",
            "deferred",
            _ALL,
            ("market_based_electricity",),
            (),
            ("can_view",),
            ("corporate_electricity",),
        ),
        ModuleSpec(
            "purchased_cooling",
            "Purchased cooling",
            "Deferred.",
            "deferred",
            _ALL,
            ("purchased_cooling",),
            (),
            ("can_view",),
            ("corporate_heat_steam",),
        ),
        ModuleSpec(
            "pgt_taxonomy",
            "Pakistan Green Taxonomy",
            "Evidence collection for the Pakistan Green Taxonomy. Classification is not enabled.",
            "planned",
            ("financial_services",),
            (),
            (),
            ("can_view", "can_edit_activities", "can_approve"),
            (),
        ),
        ModuleSpec(
            "financing_register",
            "Financing register",
            "Organisation-owned financing facilities independent of PCAF calculations. Not reportable.",
            "planned",
            ("financial_services",),
            (),
            (),
            ("can_view", "can_edit_activities"),
            (),
        ),
    )
}

_METHODS: Dict[str, MethodSpec] = {}
for module in MODULES.values():
    for method in module.methods:
        _METHODS[method.method_id] = method


def get_module(code: str) -> Optional[ModuleSpec]:
    return MODULES.get(code)


def get_method(method_id: str) -> Optional[MethodSpec]:
    return _METHODS.get((method_id or "").strip())


_METHOD_MODULES: Dict[str, list] = {}
for module in MODULES.values():
    for method in module.methods:
        _METHOD_MODULES.setdefault(method.method_id, []).append(module.code)


def modules_for_method(method_id: str) -> list:
    return list(_METHOD_MODULES.get((method_id or "").strip(), []))


def method_listed(method_id: str, granted) -> bool:
    """Keep historical methods that are not in the registry. Hide the rest unless a module is granted."""
    codes = modules_for_method(method_id)
    if not codes:
        return True
    return any(granted(code) for code in codes)
