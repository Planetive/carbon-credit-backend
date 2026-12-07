"""Scope 3 Categories 8 & 13 — eligibility, proration, methods, duplicates."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from fastapi_app.factor_models import FactorDataset, FactorRow
from fastapi_app.ghg_calc.scope3_leased_assets import (
    calculate_verified_leased_asset,
    find_existing_leased_linkage,
    lease_month_fraction,
    linkage_client_entry_id,
)
from fastapi_app.ghg_calc.scope3_leased_eligibility import (
    CATEGORY_13,
    CATEGORY_8,
    screen_leased_asset_eligibility,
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


def _eligible_base(**overrides):
    values = dict(
        category=CATEGORY_8,
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        lease_type="operating",
    )
    values.update(overrides)
    return values


def test_lessee_maps_to_category_8_lessor_to_13():
    ok8 = screen_leased_asset_eligibility(**_eligible_base())
    assert ok8["eligible"] is True
    assert ok8["category"] == CATEGORY_8

    ok13 = screen_leased_asset_eligibility(
        **_eligible_base(category=CATEGORY_13, reporting_role="lessor")
    )
    assert ok13["eligible"] is True
    assert ok13["category"] == CATEGORY_13

    mismatch = screen_leased_asset_eligibility(
        **_eligible_base(category=CATEGORY_8, reporting_role="lessor")
    )
    assert mismatch["eligible"] is False
    assert mismatch["outcome"] == "role_mismatch"


def test_operational_financial_control_with_company_control_is_scope_1_or_2():
    for approach in ("operational_control", "financial_control"):
        result = screen_leased_asset_eligibility(
            **_eligible_base(
                consolidation_approach=approach,
                asset_control_holder="reporting_company",
            )
        )
        assert result["eligible"] is False
        assert result["outcome"] == "scope_1_or_2"


def test_equity_share_needs_clear_other_party_control():
    unclear = screen_leased_asset_eligibility(
        **_eligible_base(
            consolidation_approach="equity_share",
            asset_control_holder="shared_or_unclear",
        )
    )
    assert unclear["eligible"] is False
    assert unclear["outcome"] == "needs_review"

    ok = screen_leased_asset_eligibility(
        **_eligible_base(
            consolidation_approach="equity_share",
            asset_control_holder="other_party",
        )
    )
    assert ok["eligible"] is True


def test_already_in_scope_1_or_2_excludes_and_unknown_blocks():
    yes = screen_leased_asset_eligibility(**_eligible_base(already_in_scope_1_or_2="yes"))
    assert yes["outcome"] == "scope_1_or_2"
    assert yes["save_allowed"] is False

    unknown = screen_leased_asset_eligibility(
        **_eligible_base(already_in_scope_1_or_2="unknown")
    )
    assert unknown["outcome"] == "needs_review"
    assert unknown["save_allowed"] is False


def test_lease_type_alone_does_not_decide_eligibility():
    for lease in ("operating", "finance", "capital", None):
        result = screen_leased_asset_eligibility(**_eligible_base(lease_type=lease))
        assert result["eligible"] is True
        assert "Lease type alone" in (result.get("note") or "")


def test_partial_year_lease_proration():
    # February 2026 has 28 days; lease covers 14 days.
    result = lease_month_fraction(
        period="2026-02",
        lease_start="2026-02-01",
        lease_end="2026-02-14",
    )
    assert result["ok"] is True
    assert result["days_active"] == 14
    assert result["days_in_month"] == 28
    assert result["fraction"] == Decimal("0.5")

    none = lease_month_fraction(
        period="2026-03",
        lease_start="2026-01-01",
        lease_end="2026-01-31",
    )
    assert none["fraction"] == Decimal("0")


def test_documented_allocation_monthly_actual_does_not_re_prorate():
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="documented_allocation",
        period="2026-02",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-1",
        country="United Kingdom",
        lease_start="2026-02-01",
        lease_end="2026-02-14",
        activity_data_basis="actual_consumption",
        source_period="2026-02",
        documented_emissions_kg=1000,
        allocation_percent=50,
        source_document="Lessor verified statement Feb 2026",
        emissions=999999,
        emission_factor=0.5,
    )
    assert result["ok"] is True
    assert result["save_allowed"] is True
    # Monthly documented total × allocation only — no second lease-day cut.
    assert abs(float(result["emissions_kg"]) - 500.0) < 1e-9
    assert result["accounting"]["lease_proration_applied"] is False
    assert result["inputs"]["scope1_2_emissions_excluded"] is True
    assert result["factor"]["publisher"] == "counterparty_documented"


def test_documented_allocation_rejects_double_proration_of_monthly_source():
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="documented_allocation",
        period="2026-02",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-1B",
        country="United Kingdom",
        lease_start="2026-02-01",
        lease_end="2026-02-14",
        activity_data_basis="longer_period_total",
        source_period="2026-02",
        documented_emissions_kg=1000,
        allocation_percent=50,
        source_document="Lessor verified statement Feb 2026",
    )
    assert result["ok"] is False
    assert result["status"] == "double_proration"


def test_documented_allocation_annual_scales_to_lease_active_days():
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="documented_allocation",
        period="2026-02",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-1C",
        country="United Kingdom",
        lease_start="2026-02-01",
        lease_end="2026-02-14",
        activity_data_basis="longer_period_total",
        source_period="2026",
        documented_emissions_kg=3650,
        allocation_percent=100,
        source_document="Annual lessor inventory 2026",
    )
    assert result["ok"] is True
    # 3650 * 14/365 = 140 kg
    assert abs(float(result["emissions_kg"]) - 140.0) < 1e-9
    assert result["accounting"]["lease_proration_applied"] is True


def test_actual_consumption_not_prorated_by_partial_lease_month():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_leased_asset(
        db,
        category=CATEGORY_8,
        method="purchased_electricity",
        period="2026-02",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-METER",
        country="United Kingdom",
        lease_start="2026-02-01",
        lease_end="2026-02-14",
        activity_data_basis="actual_consumption",
        quantity=1000,
        unit="kWh",
        grid_region="national",
    )
    assert result["ok"] is True
    assert abs(float(result["emissions_kg"]) - 130.96) < 1e-6
    assert result["accounting"]["lease_proration_applied"] is False
    assert float(result["inputs"]["quantity_scale"]) == 1.0


def test_longer_period_electricity_is_lease_prorated():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_leased_asset(
        db,
        category=CATEGORY_8,
        method="purchased_electricity",
        period="2026-02",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-ANNUAL-ELEC",
        country="United Kingdom",
        lease_start="2026-02-01",
        lease_end="2026-02-14",
        activity_data_basis="longer_period_total",
        quantity=1000,
        unit="kWh",
        grid_region="national",
    )
    assert result["ok"] is True
    assert abs(float(result["emissions_kg"]) - 65.48) < 1e-6
    assert result["accounting"]["lease_proration_applied"] is True


def test_ambiguous_lessee_control_holder_alias_rejected():
    result = screen_leased_asset_eligibility(
        **_eligible_base(asset_control_holder="lessee")
    )
    assert result["eligible"] is False
    assert result["outcome"] == "needs_review"


def test_average_data_blocked_as_missing_factor():
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_13,
        method="average_data",
        period="2026-01",
        reporting_role="lessor",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-2",
        country="United Kingdom",
    )
    assert result["ok"] is False
    assert result["status"] == "missing_factor"
    assert result["save_allowed"] is False


def test_ineligible_screening_blocks_verified_calc():
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="documented_allocation",
        period="2026-01",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="reporting_company",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-3",
        country="United Kingdom",
        activity_data_basis="actual_consumption",
        source_period="2026-01",
        documented_emissions_kg=100,
        allocation_percent=100,
        source_document="doc",
    )
    assert result["ok"] is False
    assert result["status"] == "scope_1_or_2"
    assert result["save_allowed"] is False


def test_already_in_scope12_blocks_same_activity_in_scope3():
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_13,
        method="documented_allocation",
        period="2026-01",
        reporting_role="lessor",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="yes",
        asset_type="building",
        asset_id="LEASE-DUP",
        country="United Kingdom",
        activity_data_basis="actual_consumption",
        source_period="2026-01",
        documented_emissions_kg=100,
        allocation_percent=100,
        source_document="tenant statement",
    )
    assert result["ok"] is False
    assert result["status"] == "scope_1_or_2"
    assert result["save_allowed"] is False


def test_purchased_electricity_uses_uk_factor_geography_and_year():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_leased_asset(
        db,
        category=CATEGORY_8,
        method="purchased_electricity",
        period="2026-06",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-ELEC",
        country="United Kingdom",
        activity_data_basis="actual_consumption",
        quantity=1000,
        unit="kWh",
        grid_region="national",
    )
    assert result["ok"] is True
    assert abs(float(result["emissions_kg"]) - 130.96) < 1e-6
    assert result["factor"]["factor_row_id"] == str(ROW_ID)
    assert result["factor"]["reporting_year"] == 2026
    assert result["factor"]["boundary"] == "electricity_generated"


def test_pakistan_electricity_missing_factor():
    db = FakeSession(pairs=[(_elec_row(), _dataset())])
    result = calculate_verified_leased_asset(
        db,
        category=CATEGORY_8,
        method="purchased_electricity",
        period="2026-06",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="LEASE-PK",
        country="Pakistan",
        activity_data_basis="actual_consumption",
        quantity=1000,
        unit="kWh",
    )
    assert result["ok"] is False
    assert result["status"] in {"missing_factor", "unsupported_country", "error"} or "factor" in (
        result.get("error") or ""
    ).lower()


def test_duplicate_activity_linkage_detection():
    existing = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=ORG_ID,
        scope=3,
        category=CATEGORY_8,
        legacy_source=ACCOUNTING_VERSION,
        raw={
            "inputs": {
                "asset_id": "LEASE-1",
                "method": "documented_allocation",
                "period": "2026-01",
            }
        },
    )
    db = FakeSession(activities=[existing])
    found = find_existing_leased_linkage(
        db,
        organization_id=ORG_ID,
        category=CATEGORY_8,
        asset_id="LEASE-1",
        method="documented_allocation",
        period="2026-01",
    )
    assert found is existing
    assert linkage_client_entry_id(
        category=CATEGORY_8,
        asset_id="LEASE-1",
        method="documented_allocation",
        period="2026-01",
    ).startswith("cat8-13-link:")


def test_uk_epa_assessment_categories_remain_separate_keys():
    # Category keys stay distinct so UK and EPA assessments cannot collapse Cat 8/13.
    assert CATEGORY_8 != CATEGORY_13
    assert CATEGORY_8 == "upstream_leased_assets"
    assert CATEGORY_13 == "downstream_leased_assets"


def test_leased_fuel_uses_end_use_combustion_not_wtt(monkeypatch):
    from fastapi_app.ghg_calc import scope3_leased_assets as mod
    from tests.test_stationary_combustion import SHEETS

    monkeypatch.setattr(mod, "_stationary_factor_sheets", lambda _db: SHEETS)
    result = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="fuel_combustion",
        period="2026-06",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="equipment",
        asset_id="FUEL-OK",
        country="United States",
        activity_data_basis="actual_consumption",
        fuel="Natural Gas",
        fuel_category="Natural Gas",
        quantity=10,
        unit="mmBtu",
    )
    assert result["ok"] is True
    assert float(result["emissions_kg"]) > 0
    assert result["factor"]["boundary"] == "leased_asset_fuel_combustion"
    assert result["factor"]["emissions_boundary"] == "end_use_combustion"
    assert result["factor"]["excludes_wtt"] is True
    assert "wtt" not in (result["factor"]["boundary"] or "").lower()


def test_fuel_and_refrigerant_missing_sheets_block_save():
    empty = FakeSession()
    fuel = calculate_verified_leased_asset(
        empty,
        category=CATEGORY_8,
        method="fuel_combustion",
        period="2026-01",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="equipment",
        asset_id="FUEL-1",
        country="United States",
        activity_data_basis="actual_consumption",
        fuel="Natural Gas",
        quantity=10,
        unit="mmBtu",
    )
    assert fuel["ok"] is False
    assert fuel["status"] == "missing_factor"

    refrig = calculate_verified_leased_asset(
        empty,
        category=CATEGORY_13,
        method="refrigerant_leakage",
        period="2026-01",
        reporting_role="lessor",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="infrastructure",
        asset_id="REF-1",
        country="United States",
        activity_data_basis="actual_consumption",
        refrigerant_gas="R-410A",
        leakage_kg=1,
    )
    assert refrig["ok"] is False
    assert refrig["status"] == "missing_factor"


def test_different_asset_types_share_engine_with_distinct_ids():
    first = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="documented_allocation",
        period="2026-01",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="vehicle",
        asset_id="VAN-1",
        country="United Kingdom",
        activity_data_basis="actual_consumption",
        source_period="2026-01",
        documented_emissions_kg=200,
        allocation_percent=100,
        source_document="Fleet lessor statement",
    )
    second = calculate_verified_leased_asset(
        FakeSession(),
        category=CATEGORY_8,
        method="documented_allocation",
        period="2026-01",
        reporting_role="lessee",
        consolidation_approach="operational_control",
        asset_control_holder="other_party",
        already_in_scope_1_or_2="no",
        asset_type="building",
        asset_id="BLDG-1",
        country="United Kingdom",
        activity_data_basis="actual_consumption",
        source_period="2026-01",
        documented_emissions_kg=400,
        allocation_percent=100,
        source_document="Property lessor statement",
    )
    assert first["ok"] and second["ok"]
    assert first["inputs"]["asset_type"] == "vehicle"
    assert second["inputs"]["asset_type"] == "building"
    assert float(first["emissions_kg"]) == 200.0
    assert float(second["emissions_kg"]) == 400.0
    assert linkage_client_entry_id(
        category=CATEGORY_8, asset_id="VAN-1", method="documented_allocation", period="2026-01"
    ) != linkage_client_entry_id(
        category=CATEGORY_8, asset_id="BLDG-1", method="documented_allocation", period="2026-01"
    )
