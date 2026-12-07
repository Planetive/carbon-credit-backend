"""Category 3 Activity A — DESNZ 2026 WTT fuels."""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi_app.factor_models import FactorDataset, FactorRow
from fastapi_app.ghg_calc.scope3_category3 import calculate_category3_fuel_energy
from fastapi_app.ghg_calc.scope3_category3_activity_a import (
    map_fuel_and_unit,
    normalize_activity_unit,
    normalize_desnz_fuel,
    supported_activity_a_catalog,
)
from fastapi_app.ghg_models import EmissionActivity

DATASET_ID = uuid.UUID("a4786746-5b46-5466-b878-acc5c9ab1e99")
ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class FakeQuery:
    def __init__(self, session, model):
        self.session = session
        self.model = model

    def join(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def first(self):
        if self.model is EmissionActivity:
            return self.session.scope1_activity
        return None

    def all(self):
        return list(self.session.pairs)


class FakeSession:
    def __init__(self, pairs, scope1_activity=None):
        self.pairs = pairs
        self.scope1_activity = scope1_activity

    def query(self, *models):
        return FakeQuery(self, models[0])


def _dataset():
    return FactorDataset(
        id=DATASET_ID,
        code="desnz_ghg_conversion_factors_2026",
        publisher="Department for Energy Security and Net Zero (DESNZ)",
        title="Greenhouse gas reporting: conversion factors 2026",
        version_label="2026",
        is_active=True,
    )


def _wtt_row(*, fuel: str, uom: str, kg: str, flat_id: str, level2: str = "Liquid fuels"):
    return FactorRow(
        id=uuid.uuid4(),
        dataset_id=DATASET_ID,
        category="fuel_energy_wtt_fuels",
        label=f"WTT- fuels, {level2}, {fuel}",
        attributes={
            "verification": "verified",
            "method": "average_data",
            "boundary": "wtt_fuels",
            "scope3_activity": "A",
            "source_document": f"DESNZ 2026 {flat_id}",
            "publication_year": "2026",
            "reporting_year": "2026",
            "country": "United Kingdom",
            "flat_file_id": flat_id,
            "fuel_or_energy": fuel,
            "desnz_level3": fuel,
            "activity_uom": uom,
            "not_for_scope1_combustion": True,
        },
        unit=f"kg CO2e/{uom}",
        kg_co2e=Decimal(kg),
    )


def _session(rows=None):
    default = [
        _wtt_row(
            fuel="Natural gas",
            uom="kWh (Gross CV)",
            kg="0.03021",
            flat_id="11_100_1004_6_1",
            level2="Gaseous fuels",
        ),
        _wtt_row(
            fuel="Natural gas",
            uom="kWh (Net CV)",
            kg="0.03347",
            flat_id="11_100_1004_7_1",
            level2="Gaseous fuels",
        ),
        _wtt_row(
            fuel="Natural gas",
            uom="cubic metres",
            kg="0.3366",
            flat_id="11_100_1004_1_1",
            level2="Gaseous fuels",
        ),
        _wtt_row(
            fuel="LPG",
            uom="litres",
            kg="0.18551",
            flat_id="11_100_1003_8_1",
            level2="Gaseous fuels",
        ),
        _wtt_row(
            fuel="Diesel (average biofuel blend)",
            uom="litres",
            kg="0.61101",
            flat_id="11_101_1011_8_1",
        ),
        _wtt_row(
            fuel="Diesel (100% mineral diesel)",
            uom="litres",
            kg="0.62409",
            flat_id="11_101_1012_8_1",
        ),
        _wtt_row(
            fuel="CNG",
            uom="litres",
            kg="0.09289",
            flat_id="11_100_1001_8_1",
            level2="Gaseous fuels",
        ),
    ]
    ds = _dataset()
    return FakeSession([(r, ds) for r in (rows if rows is not None else default)])


def test_exact_desnz_fuel_and_gross_cv():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="Natural gas",
        quantity=1000,
        unit="kWh (Gross CV)",
        period="2026-03",
        country="United Kingdom",
    )
    assert result["ok"] is True
    assert result["factor"]["flat_file_id"] == "11_100_1004_6_1"
    assert abs(result["emissions_kg"] - 30.21) < 1e-9
    assert abs(float(result["total_t_co2e"]) - 0.03021) < 1e-9
    assert result["accounting"]["excludes_scope1_combustion"] is True


def test_plain_kwh_rejected_no_cv_inference():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="Natural gas",
        quantity=10,
        unit="kWh",
        period="2026-03",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "calorific_value_required"


def test_ambiguous_diesel_fuel_rejected():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="Diesel Fuel",
        quantity=10,
        unit="litres",
        period="2026-03",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "ambiguous_fuel"


def test_explicit_diesel_average_accepted():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="Diesel (average biofuel blend)",
        quantity=100,
        unit="litres",
        period="2026-03",
        country="United Kingdom",
    )
    assert result["ok"] is True
    assert abs(result["emissions_kg"] - 61.101) < 1e-9


def test_lpg_alias_and_litres():
    mapped = map_fuel_and_unit(fuel_type="Liquefied Petroleum Gases (LPG)", unit="liters")
    assert mapped["ok"] is True
    assert mapped["desnz_fuel"] == "LPG"
    assert mapped["activity_uom"] == "litres"
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="LPG",
        quantity=10,
        unit="litres",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is True
    assert abs(result["emissions_kg"] - 1.8551) < 1e-9


def test_mmbtu_and_gallon_unsupported():
    for unit in ("mmBtu", "gallon", "scf"):
        result = calculate_category3_fuel_energy(
            _session(),
            activity="A",
            fuel_type="Natural gas" if unit != "gallon" else "LPG",
            quantity=1,
            unit=unit,
            period="2026-01",
            country="United Kingdom",
        )
        assert result["ok"] is False
        assert result["status"] == "unsupported_unit"


def test_missing_factor_when_011_not_installed():
    result = calculate_category3_fuel_energy(
        _session([]),
        activity="A",
        fuel_type="Natural gas",
        quantity=1,
        unit="kWh (Gross CV)",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_wrong_reporting_year():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="LPG",
        quantity=1,
        unit="litres",
        period="2025-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_non_uk_rejected():
    result = calculate_category3_fuel_energy(
        _session(),
        activity="A",
        fuel_type="LPG",
        quantity=1,
        unit="litres",
        period="2026-01",
        country="United States",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_linked_scope1_derives_compatible_fuel():
    scope1 = EmissionActivity(
        id=uuid.uuid4(),
        assessment_id=uuid.uuid4(),
        organization_id=ORG_ID,
        user_id=uuid.uuid4(),
        scope=1,
        category="stationary_combustion",
        method="epa_stationary",
        quantity=Decimal("25"),
        unit="litres",
        emissions_tco2e=Decimal("9"),
        raw={
            "activity_meta": {"period": "2026-05"},
            "inputs": {"fuel": "LPG", "quantity": 25, "unit": "litres"},
        },
    )
    session = FakeSession(
        [(r, _dataset()) for r in _session().pairs],
        scope1_activity=scope1,
    )
    # Rebuild pairs properly
    rows = [
        _wtt_row(
            fuel="LPG",
            uom="litres",
            kg="0.18551",
            flat_id="11_100_1003_8_1",
            level2="Gaseous fuels",
        )
    ]
    session = FakeSession([(r, _dataset()) for r in rows], scope1_activity=scope1)
    result = calculate_category3_fuel_energy(
        session,
        activity="A",
        linked_scope1_activity_id=str(scope1.id),
        organization_id=ORG_ID,
        assessment_id=scope1.assessment_id,
    )
    assert result["ok"] is True
    assert result["period"] == "2026-05"
    assert abs(result["emissions_kg"] - 4.63775) < 1e-9
    assert result["linked_scope1"]["emissions_tco2e_ignored"] is True


def test_linked_scope1_epa_mmbtu_rejected():
    scope1 = EmissionActivity(
        id=uuid.uuid4(),
        assessment_id=uuid.uuid4(),
        organization_id=ORG_ID,
        user_id=uuid.uuid4(),
        scope=1,
        category="stationary_combustion",
        method="epa_stationary",
        quantity=Decimal("10"),
        unit="mmBtu",
        raw={
            "activity_meta": {"period": "2026-05"},
            "inputs": {"fuel": "Natural Gas", "quantity": 10, "unit": "mmBtu"},
        },
    )
    session = FakeSession([(r, _dataset()) for r in []], scope1_activity=scope1)
    # need at least empty pairs
    session = FakeSession([], scope1_activity=scope1)
    result = calculate_category3_fuel_energy(
        session,
        activity="A",
        linked_scope1_activity_id=str(scope1.id),
        organization_id=ORG_ID,
        assessment_id=scope1.assessment_id,
    )
    assert result["ok"] is False
    assert result["status"] == "unsupported_unit"


def test_linked_scope1_ambiguous_diesel_rejected():
    scope1 = EmissionActivity(
        id=uuid.uuid4(),
        assessment_id=uuid.uuid4(),
        organization_id=ORG_ID,
        user_id=uuid.uuid4(),
        scope=1,
        category="mobile_combustion",
        method="epa_mobile",
        quantity=Decimal("10"),
        unit="litres",
        raw={
            "activity_meta": {"period": "2026-05"},
            "inputs": {
                "fuel": "Diesel Fuel",
                "fuel_quantity": 10,
                "fuel_unit": "litres",
            },
        },
    )
    session = FakeSession([], scope1_activity=scope1)
    result = calculate_category3_fuel_energy(
        session,
        activity="A",
        linked_scope1_activity_id=str(scope1.id),
        organization_id=ORG_ID,
        assessment_id=scope1.assessment_id,
    )
    assert result["ok"] is False
    assert result["status"] == "ambiguous_fuel"


def test_combustion_factor_category_not_used():
    combustion = FactorRow(
        id=uuid.uuid4(),
        dataset_id=DATASET_ID,
        category="stationary_combustion",
        label="Natural gas combustion",
        attributes={
            "verification": "verified",
            "boundary": "combustion",
            "reporting_year": "2026",
            "country": "United Kingdom",
            "fuel_or_energy": "Natural gas",
            "activity_uom": "kWh (Gross CV)",
        },
        unit="kg CO2e/kWh (Gross CV)",
        kg_co2e=Decimal("0.18231"),
    )
    result = calculate_category3_fuel_energy(
        FakeSession([(combustion, _dataset())]),
        activity="A",
        fuel_type="Natural gas",
        quantity=1,
        unit="kWh (Gross CV)",
        period="2026-01",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_catalog_lists_supported_and_ambiguous():
    catalog = supported_activity_a_catalog()
    assert "Natural gas" in catalog["desnz_fuels"]
    assert "diesel fuel" in catalog["ambiguous_rejected"]
    assert "kWh (Gross CV)" in catalog["supported_units"]
    assert normalize_desnz_fuel("Diesel Fuel")["ok"] is False
    assert normalize_activity_unit("kWh")["ok"] is False
