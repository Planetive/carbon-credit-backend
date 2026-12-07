"""Scope 3 Categories 10 & 11 — processing and use of sold products."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from fastapi_app.factor_models import FactorDataset, FactorRow
from fastapi_app.ghg_calc.scope3_sold_products import (
    CATEGORY_10,
    CATEGORY_11,
    calculate_verified_sold_products,
    find_existing_sold_products_linkage,
    linkage_client_entry_id,
    screen_sold_products_eligibility,
)
from fastapi_app.ghg_calc.scope3_verified_calc import ACCOUNTING_VERSION
from fastapi_app.ghg_models import EmissionActivity

DATASET_ID = uuid.UUID("a4786746-5b46-5466-b878-acc5c9ab1e99")
ROW_ID = uuid.UUID("04727531-a0f2-5e7d-add7-f66aa70bfc3d")
ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class FakeQuery:
    def __init__(self, session, models):
        self.session = session
        self.models = models
        self.model = models[0] if models else None

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def offset(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def all(self):
        if self.model is EmissionActivity:
            return list(self.session.activities)
        if len(self.models) >= 2:
            return list(self.session.pairs)
        if self.model is FactorDataset:
            return list(getattr(self.session, "datasets", []) or [])
        if self.model is FactorRow:
            return list(getattr(self.session, "rows", []) or [])
        return list(self.session.pairs)


class FakeSession:
    def __init__(self, pairs=None, activities=None):
        self.pairs = pairs or []
        self.activities = activities or []

    def query(self, *models):
        return FakeQuery(self, models)


def _dataset(**overrides):
    values = dict(
        id=DATASET_ID,
        code="desnz_ghg_conversion_factors_2026",
        publisher="Department for Energy Security and Net Zero (DESNZ)",
        title="Greenhouse gas reporting: conversion factors 2026",
        version_label="2026",
        is_active=True,
        source_notes="test",
    )
    values.update(overrides)
    return FactorDataset(**values)


def _elec_row(**attr_overrides):
    attributes = {
        "verification": "verified",
        "method": "location_based",
        "boundary": "electricity_generated",
        "source_document": "DESNZ 2026 electricity generated",
        "publication_year": "2026",
        "reporting_year": "2026",
        "country": "United Kingdom",
        "grid_region": "national",
        "gas_coverage": "CO2, CH4, and N2O, reported as kg CO2e",
    }
    attributes.update(attr_overrides)
    return FactorRow(
        id=ROW_ID,
        dataset_id=DATASET_ID,
        category="purchased_electricity",
        label="UK electricity generated",
        attributes=attributes,
        unit="kg CO2e/kWh",
        kg_co2e=Decimal("0.13096"),
    )


def test_intermediate_vs_final_classification():
    ok10 = screen_sold_products_eligibility(
        category=CATEGORY_10,
        product_classification="intermediate",
        processing_activity="Heating, melting, smelting",
    )
    assert ok10["eligible"] is True

    final_on_10 = screen_sold_products_eligibility(
        category=CATEGORY_10,
        product_classification="final",
        processing_activity="Heating, melting, smelting",
    )
    assert final_on_10["outcome"] == "classification_mismatch"

    ok11_final = screen_sold_products_eligibility(
        category=CATEGORY_11,
        product_classification="final",
        use_phase_type="indirect",
    )
    assert ok11_final["eligible"] is True

    # Intermediate + indirect use is not Cat 11 (processing stays Cat 10).
    intermediate_indirect = screen_sold_products_eligibility(
        category=CATEGORY_11,
        product_classification="intermediate",
        use_phase_type="indirect",
    )
    assert intermediate_indirect["outcome"] == "classification_mismatch"


def test_intermediate_fuels_allowed_on_cat11_direct_use():
    fuel = screen_sold_products_eligibility(
        category=CATEGORY_11,
        product_classification="intermediate",
        use_phase_type="direct",
    )
    assert fuel["eligible"] is True
    assert fuel["use_phase_type"] == "direct"
    assert fuel["product_classification"] == "intermediate"

    calc = calculate_verified_sold_products(
        FakeSession(),
        category=CATEGORY_11,
        method="documented_use_phase",
        period="2026-01",
        product_classification="intermediate",
        product_name="Sold diesel feedstock",
        product_id="FUEL-INT-1",
        country="United Kingdom",
        quantity_sold=100,
        quantity_unit="gallons",
        use_phase_type="direct",
        documented_emissions_kg=500,
        source_document="Fuel combustion inventory for sold volume",
    )
    assert calc["ok"] is True
    assert calc["inputs"]["product_classification"] == "intermediate"
    assert calc["screening"]["use_phase_type"] == "direct"


def test_final_energy_consuming_products_on_cat11_indirect():
    ok = screen_sold_products_eligibility(
        category=CATEGORY_11,
        product_classification="final",
        use_phase_type="indirect",
    )
    assert ok["eligible"] is True

    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_sold_products(
        db,
        category=CATEGORY_11,
        method="electricity_use_lifetime",
        period="2026-06",
        product_classification="final",
        product_name="EV charger appliance",
        product_id="EV-1",
        country="United Kingdom",
        quantity_sold=2,
        use_phase_type="indirect",
        lifetime_years=10,
        annual_energy_quantity=50,
        grid_region="national",
    )
    assert result["ok"] is True
    assert result["accounting"]["lifetime_emissions_attributed_to_sale_period"] is True


def test_unsupported_product_scenarios_blocked():
    # Final product cannot use Cat 10 processing path.
    assert (
        screen_sold_products_eligibility(
            category=CATEGORY_10,
            product_classification="final",
            processing_activity="Heating, melting, smelting",
        )["outcome"]
        == "classification_mismatch"
    )
    # Intermediate without processing activity blocked on Cat 10.
    assert (
        screen_sold_products_eligibility(
            category=CATEGORY_10,
            product_classification="intermediate",
            processing_activity="",
        )["outcome"]
        == "needs_review"
    )
    # Intermediate + indirect blocked on Cat 11.
    assert (
        screen_sold_products_eligibility(
            category=CATEGORY_11,
            product_classification="intermediate",
            use_phase_type="indirect",
        )["outcome"]
        == "classification_mismatch"
    )


def test_processing_activity_required_and_not_assumed():
    missing = screen_sold_products_eligibility(
        category=CATEGORY_10,
        product_classification="intermediate",
        processing_activity="",
    )
    assert missing["eligible"] is False
    assert "processing_activity" in (missing.get("error") or "")


def test_double_count_guards():
    s12 = screen_sold_products_eligibility(
        category=CATEGORY_11,
        product_classification="final",
        use_phase_type="direct",
        already_in_scope_1_or_2="yes",
    )
    assert s12["outcome"] == "scope_1_or_2"

    other = screen_sold_products_eligibility(
        category=CATEGORY_10,
        product_classification="intermediate",
        processing_activity="Machining / cutting / shaping",
        already_in_other_scope3="yes",
    )
    assert other["outcome"] == "double_count"


def test_lifetime_electricity_use_attributed_to_sale_period():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_sold_products(
        db,
        category=CATEGORY_11,
        method="electricity_use_lifetime",
        period="2026-06",
        product_classification="final",
        product_name="Laptop",
        product_id="LAP-1",
        country="United Kingdom",
        quantity_sold=10,
        quantity_unit="units",
        use_phase_type="indirect",
        lifetime_years=5,
        annual_energy_quantity=100,  # kWh/unit/year
        grid_region="national",
    )
    assert result["ok"] is True
    # 10 units * 100 kWh/yr * 5 yr * 0.13096 = 654.8 kg
    assert abs(float(result["emissions_kg"]) - 654.8) < 1e-6
    assert result["accounting"]["lifetime_emissions_attributed_to_sale_period"] is True
    assert "lifetime" in (result["unit"] or "").lower() or "kWh" in result["unit"]


def test_pakistan_electricity_missing_factor():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_sold_products(
        db,
        category=CATEGORY_10,
        method="processing_electricity",
        period="2026-06",
        product_classification="intermediate",
        product_name="Steel billet",
        product_id="STL-1",
        country="Pakistan",
        quantity_sold=1,
        processing_activity="Heating, melting, smelting",
        energy_quantity=1000,
        energy_unit="kWh",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor" or "factor" in (result.get("error") or "").lower()


def test_average_data_blocked():
    result = calculate_verified_sold_products(
        FakeSession(),
        category=CATEGORY_10,
        method="average_data",
        period="2026-01",
        product_classification="intermediate",
        product_name="Resin",
        product_id="RES-1",
        country="United Kingdom",
        quantity_sold=1,
        processing_activity="Mixing / blending (mechanical)",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_documented_use_phase_and_kg_to_t_conversion():
    result = calculate_verified_sold_products(
        FakeSession(),
        category=CATEGORY_11,
        method="documented_use_phase",
        period="2026-01",
        product_classification="final",
        product_name="Appliance",
        product_id="APP-1",
        country="United Kingdom",
        quantity_sold=1,
        use_phase_type="indirect",
        documented_emissions_kg=2500,
        source_document="OEM lifetime LCA sheet",
    )
    assert result["ok"] is True
    assert abs(float(result["emissions_kg"]) - 2500.0) < 1e-9
    assert abs(float(result["total_t_co2e"]) - 2.5) < 1e-9


def test_fuel_method_missing_sheets():
    result = calculate_verified_sold_products(
        FakeSession(),
        category=CATEGORY_11,
        method="fuel_combustion_use",
        period="2026-01",
        product_classification="final",
        product_name="Diesel sold",
        product_id="DSL-1",
        country="United States",
        quantity_sold=100,
        quantity_unit="gallons",
        use_phase_type="direct",
        fuel="Diesel Fuel",
        energy_quantity=100,
        energy_unit="gallon",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"


def test_duplicate_linkage_and_category_keys_separate():
    existing = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=ORG_ID,
        scope=3,
        category=CATEGORY_10,
        legacy_source=ACCOUNTING_VERSION,
        raw={
            "inputs": {
                "product_id": "STL-1",
                "method": "processing_electricity",
                "period": "2026-01",
            }
        },
    )
    found = find_existing_sold_products_linkage(
        FakeSession(activities=[existing]),
        organization_id=ORG_ID,
        category=CATEGORY_10,
        product_id="STL-1",
        method="processing_electricity",
        period="2026-01",
    )
    assert found is existing
    assert CATEGORY_10 != CATEGORY_11
    assert linkage_client_entry_id(
        category=CATEGORY_10, product_id="A", method="processing_fuel", period="2026-01"
    ) != linkage_client_entry_id(
        category=CATEGORY_11, product_id="A", method="fuel_combustion_use", period="2026-01"
    )


def test_processing_electricity_uk_factor():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_sold_products(
        db,
        category=CATEGORY_10,
        method="processing_electricity",
        period="2026-06",
        product_classification="intermediate",
        product_name="Polymer",
        product_id="POL-1",
        country="United Kingdom",
        quantity_sold=5,
        processing_activity="Material forming (molding, extrusion)",
        energy_quantity=1000,
        energy_unit="kWh",
        grid_region="national",
    )
    assert result["ok"] is True
    assert abs(float(result["emissions_kg"]) - 130.96) < 1e-6
    assert result["factor"]["reporting_year"] == 2026


def test_cat11_fuel_uses_end_use_combustion_not_wtt(monkeypatch):
    """Cat 11 sold-fuel method must resolve EPA stationary combustion, never WTT."""
    from fastapi_app.ghg_calc import scope3_sold_products as mod
    from tests.test_stationary_combustion import SHEETS

    monkeypatch.setattr(mod, "_stationary_factor_sheets", lambda _db: SHEETS)
    result = calculate_verified_sold_products(
        FakeSession(),
        category=CATEGORY_11,
        method="fuel_combustion_use",
        period="2026-06",
        product_classification="intermediate",
        product_name="Fuel oil sold",
        product_id="FO-1",
        country="United States",
        quantity_sold=10,
        use_phase_type="direct",
        fuel="Distillate Fuel Oil No. 2",
        fuel_category="Petroleum Products",
        energy_quantity=10,
        energy_unit="gallon",
    )
    assert result["ok"] is True
    assert float(result["emissions_kg"]) > 0
    assert result["factor"]["boundary"] == "sold_product_fuel_combustion"
    assert result["factor"]["emissions_boundary"] == "end_use_combustion"
    assert result["factor"]["excludes_wtt"] is True
    assert "well-to-tank" in (result["factor"]["source_document"] or "").lower()
    assert "wtt" not in (result["factor"]["boundary"] or "").lower()
    assert abs(float(result["total_t_co2e"]) - float(result["emissions_kg"]) / 1000.0) < 1e-9


def test_cat11_lifetime_electricity_attributed_to_sale_period():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_sold_products(
        db,
        category=CATEGORY_11,
        method="electricity_use_lifetime",
        period="2026-06",
        product_classification="final",
        product_name="Appliance",
        product_id="APP-LIFE",
        country="United Kingdom",
        quantity_sold=2,
        use_phase_type="indirect",
        lifetime_years=5,
        annual_energy_quantity=100,
    )
    assert result["ok"] is True
    # 2 units × 100 kWh/yr × 5 yr × 0.13096 kg/kWh
    assert abs(float(result["emissions_kg"]) - 130.96) < 1e-6
    assert result["accounting"]["lifetime_emissions_attributed_to_sale_period"] is True
