"""Category 3 UK Activities B and C — independent calculation tests."""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi_app.factor_models import FactorDataset, FactorRow
from fastapi_app.ghg_calc.scope3_category3 import (
    BOUNDARY_TD,
    BOUNDARY_WTT_ELEC_GEN,
    BOUNDARY_WTT_ELEC_TD,
    BOUNDARY_WTT_HEAT,
    BOUNDARY_WTT_HEAT_DIST,
    calculate_category3_complete_set,
    calculate_category3_fuel_energy,
    find_existing_category3_linkage,
    linkage_client_entry_id,
)
from fastapi_app.ghg_calc.scope3_verified_calc import ACCOUNTING_VERSION
from fastapi_app.ghg_models import EmissionActivity

DATASET_ID = uuid.UUID("a4786746-5b46-5466-b878-acc5c9ab1e99")
ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class FakeQuery:
    def __init__(self, session, model):
        self.session = session
        self.model = model

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        if self.model is EmissionActivity:
            return self.session.scope2_activity
        return None

    def all(self):
        return list(self.session.pairs)


class FakeSession:
    def __init__(self, pairs, scope2_activity=None):
        self.pairs = pairs
        self.scope2_activity = scope2_activity

    def query(self, *models):
        return FakeQuery(self, models[0])


def _dataset(**overrides):
    values = dict(
        id=DATASET_ID,
        code="desnz_ghg_conversion_factors_2026",
        publisher="Department for Energy Security and Net Zero (DESNZ)",
        title="Greenhouse gas reporting: conversion factors 2026",
        version_label="2026 full set and revised flat file v1.2",
        is_active=True,
        source_notes="test",
    )
    values.update(overrides)
    return FactorDataset(**values)


def _row(
    *,
    category: str,
    label: str,
    boundary: str,
    activity: str,
    kg: str,
    flat_id: str,
    fuel_or_energy: str,
    level3: str,
    row_id: str | None = None,
    **attr_overrides,
):
    attributes = {
        "verification": "verified",
        "method": "average_data",
        "boundary": boundary,
        "scope3_category": "3",
        "scope3_activity": activity,
        "source_document": f"DESNZ 2026 test {flat_id}",
        "publication_year": "2026",
        "reporting_year": "2026",
        "country": "United Kingdom",
        "grid_region": "national",
        "gas_coverage": "CO2, CH4, and N2O, reported as kg CO2e",
        "flat_file_id": flat_id,
        "fuel_or_energy": fuel_or_energy,
        "desnz_level3": level3,
        "not_for_scope1_combustion": True,
        "not_for_scope2_generation": True,
    }
    attributes.update(attr_overrides)
    return FactorRow(
        id=uuid.UUID(row_id) if row_id else uuid.uuid4(),
        dataset_id=DATASET_ID,
        category=category,
        label=label,
        attributes=attributes,
        unit="kg CO2e/kWh",
        kg_co2e=Decimal(kg),
    )


def _all_bc_rows():
    return [
        _row(
            category="fuel_energy_wtt_electricity",
            label="WTT- UK electricity (generation), Electricity: UK",
            boundary=BOUNDARY_WTT_ELEC_GEN,
            activity="B",
            kg="0.03682",
            flat_id="15_917_4000_5_1",
            fuel_or_energy="Electricity: UK",
            level3="Electricity: UK",
            row_id="04727531-a0f2-5e7d-add7-f66aa70bfc3d",
        ),
        _row(
            category="fuel_energy_wtt_electricity",
            label="WTT- UK electricity (T&D), Electricity: UK",
            boundary=BOUNDARY_WTT_ELEC_TD,
            activity="B",
            kg="0.00359",
            flat_id="15_918_4000_5_1",
            fuel_or_energy="Electricity: UK",
            level3="Electricity: UK",
            row_id="8b507cce-bec8-571b-b4c9-8af13833efa9",
        ),
        _row(
            category="fuel_energy_td_losses",
            label="T&D- UK electricity, Electricity: UK",
            boundary=BOUNDARY_TD,
            activity="C",
            kg="0.01299",
            flat_id="13_402_4000_5_1",
            fuel_or_energy="Electricity: UK",
            level3="Electricity: UK",
            row_id="4c0e06a1-3e95-5e2c-85dd-1ecf0bf226d6",
        ),
        _row(
            category="fuel_energy_wtt_heat",
            label="WTT- heat and steam, Onsite heat and steam",
            boundary=BOUNDARY_WTT_HEAT,
            activity="B",
            kg="0.03341",
            flat_id="16_919_4002_5_1",
            fuel_or_energy="Onsite heat and steam",
            level3="Onsite heat and steam",
        ),
        _row(
            category="fuel_energy_wtt_heat",
            label="WTT- heat and steam, District heat and steam",
            boundary=BOUNDARY_WTT_HEAT,
            activity="B",
            kg="0.03341",
            flat_id="16_919_4003_5_1",
            fuel_or_energy="District heat and steam",
            level3="District heat and steam",
        ),
        _row(
            category="fuel_energy_wtt_heat",
            label="WTT- district heat & steam distribution, 5% loss",
            boundary=BOUNDARY_WTT_HEAT_DIST,
            activity="B",
            kg="0.00176",
            flat_id="16_920_4004_5_1",
            fuel_or_energy="District heat and steam",
            level3="5% loss",
            desnz_level2="WTT- district heat & steam distribution",
        ),
        _row(
            category="fuel_energy_td_losses",
            label="Distribution - district heat & steam, 5% loss",
            boundary=BOUNDARY_TD,
            activity="C",
            kg="0.00945",
            flat_id="13_403_4004_5_1",
            fuel_or_energy="District heat and steam",
            level3="5% loss",
            desnz_level2="Distribution - district heat & steam",
        ),
    ]


def _session(rows=None):
    ds = _dataset()
    return FakeSession([(r, ds) for r in (rows if rows is not None else _all_bc_rows())])


def test_missing_factor_when_rows_not_installed():
    result = calculate_category3_fuel_energy(
        _session([]),
        activity="B",
        purchased_energy_type="electricity",
        quantity=1000,
        unit="kWh",
        period="2026-06",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"
    assert result["save_allowed"] is False


def test_activity_b_wtt_electricity_generation():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="B",
        purchased_energy_type="electricity",
        quantity=1000,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
        factor_boundary=BOUNDARY_WTT_ELEC_GEN,
    )
    assert result["ok"] is True
    assert result["factor"]["flat_file_id"] == "15_917_4000_5_1"
    assert abs(result["emissions_kg"] - 36.82) < 1e-9
    assert abs(float(result["total_t_co2e"]) - 0.03682) < 1e-9


def test_activity_b_wtt_of_td_separate_from_activity_c():
    b = calculate_category3_fuel_energy(
        _session(),
        activity="B",
        purchased_energy_type="electricity",
        quantity=1000,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
        factor_boundary=BOUNDARY_WTT_ELEC_TD,
    )
    c = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="electricity",
        quantity=1000,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
        factor_boundary=BOUNDARY_TD,
    )
    assert b["ok"] and c["ok"]
    assert b["factor"]["flat_file_id"] == "15_918_4000_5_1"
    assert c["factor"]["flat_file_id"] == "13_402_4000_5_1"
    assert abs(b["emissions_kg"] - 3.59) < 1e-9
    assert abs(c["emissions_kg"] - 12.99) < 1e-9
    # Boundaries stay distinct — not summed into one activity.
    assert b["factor_boundary"] != c["factor_boundary"]
    assert b["inputs"]["factor_boundary"] == BOUNDARY_WTT_ELEC_TD
    assert c["inputs"]["factor_boundary"] == BOUNDARY_TD


def test_activity_c_rejects_wtt_boundary():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="electricity",
        quantity=10,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
        factor_boundary=BOUNDARY_WTT_ELEC_GEN,
    )
    assert result["ok"] is False
    assert "not allowed" in result["error"]


def test_mwh_to_kwh_conversion():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="electricity",
        quantity=1,
        unit="MWh",
        period="2026-03",
        country="United Kingdom",
    )
    assert result["ok"] is True
    assert abs(result["emissions_kg"] - 12.99) < 1e-9
    assert result["unit"] == "MWh"
    assert abs(result["inputs"]["quantity_kwh"] - 1000.0) < 1e-9


def test_heat_boundaries():
    onsite = calculate_category3_fuel_energy(
        _session(),
        activity="B",
        purchased_energy_type="onsite_heat_steam",
        quantity=100,
        unit="kWh",
        period="2026-02",
        country="United Kingdom",
    )
    district_b = calculate_category3_fuel_energy(
        _session(),
        activity="B",
        purchased_energy_type="district_heat_steam",
        quantity=100,
        unit="kWh",
        period="2026-02",
        country="United Kingdom",
        factor_boundary=BOUNDARY_WTT_HEAT,
    )
    district_c = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="district_heat_steam",
        quantity=100,
        unit="kWh",
        period="2026-02",
        country="United Kingdom",
    )
    wtt_dist = calculate_category3_fuel_energy(
        _session(),
        activity="B",
        purchased_energy_type="district_heat_steam",
        quantity=100,
        unit="kWh",
        period="2026-02",
        country="United Kingdom",
        factor_boundary=BOUNDARY_WTT_HEAT_DIST,
    )
    assert onsite["ok"] and district_b["ok"] and district_c["ok"] and wtt_dist["ok"]
    assert abs(onsite["emissions_kg"] - 3.341) < 1e-9
    assert abs(district_b["emissions_kg"] - 3.341) < 1e-9
    assert abs(district_c["emissions_kg"] - 0.945) < 1e-9
    assert abs(wtt_dist["emissions_kg"] - 0.176) < 1e-9


def test_onsite_heat_has_no_activity_c():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="onsite_heat_steam",
        quantity=10,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is False


def test_non_uk_locations_refused():
    for country in ("Pakistan", "United Arab Emirates", "United States", "Dubai"):
        result = calculate_category3_fuel_energy(
            _session(),
            activity="B",
            purchased_energy_type="electricity",
            quantity=10,
            unit="kWh",
            period="2026-01",
            country=country,
        )
        assert result["ok"] is False
        assert result["status"] == "missing_factor"
        assert "must not be applied" in result["error"] or "No verified" in result["error"]


def test_wrong_reporting_year():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="electricity",
        quantity=10,
        unit="kWh",
        period="2025-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_activity_d_refused():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="D",
        purchased_energy_type="electricity",
        quantity=10,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert "not implemented" in result["error"]


def test_scope2_generation_row_not_used():
    gen = _row(
        category="purchased_electricity",
        label="Electricity generated",
        boundary="electricity_generated",
        activity="B",
        kg="0.13096",
        flat_id="7_400_4000_5_1",
        fuel_or_energy="Electricity: UK",
        level3="Electricity: UK",
    )
    # Only Scope 2 row present → missing Cat 3 factor
    result = calculate_category3_fuel_energy(
        _session([gen]),
        activity="B",
        purchased_energy_type="electricity",
        quantity=10,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_duplicate_factor_rows_ambiguous():
    row = _all_bc_rows()[0]
    dup = _row(
        category=row.category,
        label=row.label,
        boundary=BOUNDARY_WTT_ELEC_GEN,
        activity="B",
        kg="0.03682",
        flat_id="15_917_4000_5_1",
        fuel_or_energy="Electricity: UK",
        level3="Electricity: UK",
    )
    result = calculate_category3_fuel_energy(
        _session([row, dup]),
        activity="B",
        purchased_energy_type="electricity",
        quantity=10,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
        factor_boundary=BOUNDARY_WTT_ELEC_GEN,
    )
    assert result["ok"] is False
    assert result["status"] == "ambiguous_factor"


def test_client_emissions_ignored():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="C",
        purchased_energy_type="electricity",
        quantity=1000,
        unit="kWh",
        period="2026-01",
        country="United Kingdom",
        client_emissions=999999,
        client_factor=1.0,
    )
    assert result["ok"] is True
    assert abs(result["emissions_kg"] - 12.99) < 1e-9


def _scope2_electricity(**overrides):
    assessment_id = overrides.pop("assessment_id", uuid.uuid4())
    values = dict(
        id=uuid.uuid4(),
        assessment_id=assessment_id,
        organization_id=ORG_ID,
        user_id=uuid.uuid4(),
        scope=2,
        category="purchased_electricity",
        method="location_based",
        quantity=Decimal("500"),
        unit="kWh",
        emissions_tco2e=Decimal("999"),
        raw={
            "activity_meta": {
                "period": "2026-04",
                "country": "United Kingdom",
                "grid_region": "national",
            },
            "inputs": {"country": "United Kingdom", "period": "2026-04"},
        },
    )
    values.update(overrides)
    return EmissionActivity(**values)


def test_linked_scope2_derives_quantity_period_country_not_emissions():
    scope2 = _scope2_electricity()
    session = FakeSession(
        [(r, _dataset()) for r in _all_bc_rows()],
        scope2_activity=scope2,
    )
    # Intentionally omit quantity/period/country — must derive from Scope 2.
    result = calculate_category3_fuel_energy(
        session,
        activity="C",
        linked_scope2_activity_id=str(scope2.id),
        organization_id=ORG_ID,
        assessment_id=scope2.assessment_id,
    )
    assert result["ok"] is True
    assert result["period"] == "2026-04"
    assert result["inputs"]["quantity"] == 500.0
    assert result["inputs"]["country"] == "United Kingdom"
    assert abs(result["emissions_kg"] - 6.495) < 1e-9
    assert result["linked_scope2"]["emissions_tco2e_ignored"] is True
    assert result["inputs"]["scope2_emissions_excluded"] is True


def test_linked_scope2_rejects_inconsistent_period_and_org():
    scope2 = _scope2_electricity()
    session = FakeSession(
        [(r, _dataset()) for r in _all_bc_rows()],
        scope2_activity=scope2,
    )
    bad_period = calculate_category3_fuel_energy(
        session,
        activity="C",
        period="2026-01",
        linked_scope2_activity_id=str(scope2.id),
        organization_id=ORG_ID,
        assessment_id=scope2.assessment_id,
    )
    assert bad_period["ok"] is False
    assert "does not match linked Scope 2 period" in bad_period["error"]

    other_org = calculate_category3_fuel_energy(
        session,
        activity="C",
        linked_scope2_activity_id=str(scope2.id),
        organization_id=uuid.UUID("99999999-9999-9999-9999-999999999999"),
        assessment_id=scope2.assessment_id,
    )
    assert other_org["ok"] is False
    assert "different organization" in other_org["error"]

    other_assessment = calculate_category3_fuel_energy(
        session,
        activity="C",
        linked_scope2_activity_id=str(scope2.id),
        organization_id=ORG_ID,
        assessment_id=uuid.uuid4(),
    )
    assert other_assessment["ok"] is False
    assert "different assessment" in other_assessment["error"]


def test_unique_linkage_key_and_finder():
    key = linkage_client_entry_id(
        linked_scope2_activity_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        factor_boundary=BOUNDARY_TD,
        period="2026-04",
    )
    assert key == (
        "cat3-link:aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa:"
        f"{BOUNDARY_TD}:2026-04"
    )
    existing = EmissionActivity(
        id=uuid.uuid4(),
        assessment_id=uuid.uuid4(),
        organization_id=ORG_ID,
        user_id=uuid.uuid4(),
        scope=3,
        category="fuel_energy_activities",
        method="category3_c_transmission_and_distribution",
        legacy_source=ACCOUNTING_VERSION,
        raw={
            "inputs": {
                "linked_scope2_activity_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "factor_boundary": BOUNDARY_TD,
                "period": "2026-04",
            }
        },
    )

    class LinkSession(FakeSession):
        def __init__(self):
            super().__init__([])
            self.activities = [existing]

        def query(self, *models):
            q = FakeQuery(self, models[0])
            return q

    session = LinkSession()
    # Monkeypatch FakeQuery.all for EmissionActivity list
    original_all = FakeQuery.all

    def all_with_activities(self):
        if self.model is EmissionActivity and hasattr(self.session, "activities"):
            return list(self.session.activities)
        return original_all(self)

    FakeQuery.all = all_with_activities
    try:
        found = find_existing_category3_linkage(
            session,
            organization_id=ORG_ID,
            linked_scope2_activity_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            factor_boundary=BOUNDARY_TD,
            period="2026-04",
        )
        assert found is existing
        assert (
            find_existing_category3_linkage(
                session,
                organization_id=ORG_ID,
                linked_scope2_activity_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                factor_boundary=BOUNDARY_WTT_ELEC_GEN,
                period="2026-04",
            )
            is None
        )
    finally:
        FakeQuery.all = original_all


def test_complete_uk_electricity_1000_kwh_components_and_total():
    result = calculate_category3_complete_set(
        _session(),
        purchased_energy_type="electricity",
        quantity=1000,
        unit="kWh",
        period="2026-06",
        country="United Kingdom",
    )
    assert result["ok"] is True
    by_boundary = {c["factor_boundary"]: c for c in result["components"]}
    assert abs(by_boundary[BOUNDARY_WTT_ELEC_GEN]["emissions_kg"] - 36.82) < 1e-9
    assert abs(by_boundary[BOUNDARY_WTT_ELEC_TD]["emissions_kg"] - 3.59) < 1e-9
    assert abs(by_boundary[BOUNDARY_TD]["emissions_kg"] - 12.99) < 1e-9
    assert by_boundary[BOUNDARY_WTT_ELEC_GEN]["ghg_protocol_activity"] == "B"
    assert by_boundary[BOUNDARY_WTT_ELEC_TD]["ghg_protocol_activity"] == "B"
    assert by_boundary[BOUNDARY_TD]["ghg_protocol_activity"] == "C"
    assert abs(result["subtotals"]["activity_b_kg"] - 40.41) < 1e-9
    assert abs(result["subtotals"]["activity_c_kg"] - 12.99) < 1e-9
    assert abs(float(result["total_kg_co2e"]) - 53.40) < 1e-9
    assert abs(float(result["total_t_co2e"]) - 0.05340) < 1e-9


def test_complete_uk_district_heat_100_kwh_components_and_total():
    result = calculate_category3_complete_set(
        _session(),
        purchased_energy_type="district_heat_steam",
        quantity=100,
        unit="kWh",
        period="2026-06",
        country="United Kingdom",
    )
    assert result["ok"] is True
    by_boundary = {c["factor_boundary"]: c for c in result["components"]}
    assert abs(by_boundary[BOUNDARY_WTT_HEAT]["emissions_kg"] - 3.341) < 1e-9
    assert abs(by_boundary[BOUNDARY_WTT_HEAT_DIST]["emissions_kg"] - 0.176) < 1e-9
    assert abs(by_boundary[BOUNDARY_TD]["emissions_kg"] - 0.945) < 1e-9
    assert abs(result["subtotals"]["activity_b_kg"] - 3.517) < 1e-9
    assert abs(result["subtotals"]["activity_c_kg"] - 0.945) < 1e-9
    assert abs(float(result["total_kg_co2e"]) - 4.462) < 1e-9
    assert abs(float(result["total_t_co2e"]) - 0.004462) < 1e-9


def test_unsupported_unit_not_estimated():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="B",
        purchased_energy_type="electricity",
        quantity=10,
        unit="mmBtu",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert "kWh or MWh" in result["error"]
