"""Phase E scientific registry. Engines keep their formulas and their AR5 results."""

from __future__ import annotations

from decimal import Decimal

import pytest

from fastapi_app.factor_library import LibraryFactor, MatchQuery
from fastapi_app.ghg_calc.mobile_combustion import GWP_SETS as MOBILE_GWP
from fastapi_app.ghg_calc.scope2_heat_steam import GWP_CH4, GWP_CO2, GWP_N2O
from fastapi_app.ghg_calc.stationary_combustion import GWP_SETS as STATIONARY_GWP
from fastapi_app.ghg_calc.stationary_combustion import calculate_stationary_combustion
from fastapi_app.science import (
    OPEN_REQUIREMENTS,
    ScientificRejection,
    boundary_conflict,
    boundary_review,
    convert,
    from_stationary_result,
    fuel_energy,
    methodology_for_new_save,
    partition_official,
    preview_molar_mass,
    property_for_reportable,
    refuse_edition_change,
    reject_unapproved,
    require_gwp,
    select_approved_factor,
)
from fastapi_app.science.gwp import AR5_GASES, approved_editions
from tests.test_stationary_combustion import SHEETS


def _factor(**overrides) -> LibraryFactor:
    values = dict(
        id="synthetic",
        publication_id="synthetic-publication",
        dataset_code="synthetic_dataset",
        dataset_version="0",
        category="grid",
        library_class="physical",
        geography="zz",
        country_code="ZZ",
        sector_or_activity="grid",
        activity_key="grid",
        factor_value=1,
        unit="kg co2e / kwh",
        numerator_unit="kg co2e",
        denominator_unit="kwh",
        applicable_year=2024,
        publication_year=2024,
        gas="CO2e",
        source_organization="synthetic",
        source_document="not a published factor",
        source_url="",
        provenance="synthetic",
        license_name="",
        permitted_use="",
        currency_code="",
        price_year=None,
        status="approved",
    )
    values.update(overrides)
    return LibraryFactor(**values)


def test_ar5_is_the_only_selectable_library_and_matches_the_engines():
    assert require_gwp("ar5")["CH4"] == Decimal("28")
    assert require_gwp("AR5")["N2O"] == Decimal("265")
    assert require_gwp("AR5")["CO2"] == Decimal("1")
    assert "AR6" not in approved_editions()
    assert STATIONARY_GWP["AR5"]["CH4"] == AR5_GASES["CH4"]
    assert MOBILE_GWP["AR5"]["N2O"] == AR5_GASES["N2O"]
    assert (GWP_CO2, GWP_CH4, GWP_N2O) == (Decimal("1"), Decimal("28"), Decimal("265"))


def test_ar6_has_no_values_and_cannot_replace_a_stored_ar5_result():
    with pytest.raises(ScientificRejection, match="AR6 is not approved"):
        require_gwp("AR6")
    stored = {"gwp_version": "AR5", "total_kg_co2e": "5311.45"}
    assert refuse_edition_change(stored, "AR5") is stored
    with pytest.raises(ScientificRejection, match="pinned to AR5"):
        refuse_edition_change(stored, "AR6")
    assert stored == {"gwp_version": "AR5", "total_kg_co2e": "5311.45"}


def test_natural_gas_golden_result_is_unchanged_and_reproducible():
    result = calculate_stationary_combustion(
        fuel="Natural Gas",
        quantity=100,
        unit="mmBtu",
        sheets=SHEETS,
        gwp_version="AR5",
    )
    assert result["total_kg_co2e"] == "5311.45"
    record = from_stationary_result(result)
    assert record["methodology_version"] == "epa_stationary_biogenic_v1"
    assert record["gwp_version"] == "AR5"
    assert record["factor_reference"] == "fuel_epa_2"
    assert record["factor_value"] == "53.06"
    assert record["input_quantity"] == "100"
    assert record["input_unit"] == "mmBtu"

    refused = calculate_stationary_combustion(
        fuel="Natural Gas",
        quantity=100,
        unit="mmBtu",
        sheets=SHEETS,
        gwp_version="AR6",
    )
    assert refused["success"] is False
    assert refused["total_kg_co2e"] is None


def test_incompatible_units_and_missing_heating_values_are_rejected():
    converted, factor = convert(Decimal("2"), "gallon", "L")
    assert factor == Decimal("3.78541")
    assert converted == Decimal("7.57082")
    with pytest.raises(ScientificRejection, match="Incompatible units"):
        convert(Decimal("1"), "kg", "mmBtu")
    with pytest.raises(ScientificRejection, match="Unsupported unit"):
        convert(Decimal("1"), "widget", "kg")
    with pytest.raises(ScientificRejection, match="approved heating value"):
        fuel_energy(Decimal("1"), "gallon", None, None)
    assert fuel_energy(Decimal("2"), "short ton", Decimal("25.09"), "mmBtu per short ton") == Decimal("50.18")


def test_preview_properties_and_missing_carbon_fractions_are_not_reportable():
    assert preview_molar_mass("CH4") == Decimal("16.04")
    with pytest.raises(ScientificRejection, match="no approved property"):
        property_for_reportable("CH4")
    with pytest.raises(ScientificRejection, match="no approved property"):
        property_for_reportable("natural_gas")


def test_unapproved_factors_and_unsupported_methods_are_rejected():
    with pytest.raises(ScientificRejection, match="not approved"):
        reject_unapproved("draft")
    query = MatchQuery("physical", "ZZ", "grid", 2024, "kg co2e / kwh")
    chosen = select_approved_factor(query, [_factor()])
    assert chosen.dataset_code == "synthetic_dataset"
    with pytest.raises(ScientificRejection, match="No verified factor"):
        select_approved_factor(query, [_factor(status="draft", geography="pakistan", country_code="PK")])
    with pytest.raises(ScientificRejection, match="No verified factor"):
        select_approved_factor(
            MatchQuery("physical", "PK", "grid", 2024, "kg co2e / kwh"),
            [_factor()],
        )
    with pytest.raises(ScientificRejection, match="Multiple approved"):
        select_approved_factor(query, [_factor(id="a"), _factor(id="b")])
    assert methodology_for_new_save("epa_stationary_biogenic_v1").gwp_edition == "AR5"
    with pytest.raises(ScientificRejection, match="not selectable"):
        methodology_for_new_save("activity_data")
    with pytest.raises(ScientificRejection, match="Unsupported methodology"):
        methodology_for_new_save("noventra_pta_v1")


def test_official_totals_keep_deferred_and_duplicate_quantities_out():
    allowed, refused = partition_official(
        [
            "epa_stationary",
            "location_based",
            "activity_data",
            "uop-separate-lookthrough",
            "ssp-lookthrough",
            "market_based",
            "purchased_cooling",
        ]
    )
    assert allowed == ["epa_stationary", "location_based"]
    assert "activity_data" in refused
    assert "uop-separate-lookthrough" in refused
    assert "market_based" in refused
    assert boundary_conflict(
        [
            {"activity": "purchased_electricity", "source_identity": "meter-1", "quantity": "10"},
            {"activity": "market_based_electricity", "source_identity": "meter-1", "quantity": "99"},
        ]
    )
    assert boundary_conflict(
        [
            {"activity": "purchased_electricity", "source_identity": "meter-1", "quantity": "10"},
            {"activity": "market_based_electricity", "source_identity": "meter-2", "quantity": "10"},
        ]
    ) is None
    assert boundary_conflict(
        [
            {"activity": "stationary_combustion", "source_identity": "boiler-1"},
            {"activity": "category3_a_wtt_fuels", "source_identity": "boiler-1"},
        ]
    ) is None
    same_quantity = [
        {"activity": "stationary_combustion", "source_identity": "boiler-1", "quantity": "10"},
        {"activity": "stationary_combustion", "source_identity": "boiler-2", "quantity": "10"},
    ]
    assert boundary_conflict(same_quantity) is None
    assert boundary_review(same_quantity) == []
    missing_identity = [
        {"activity": "stationary_combustion", "source_identity": "", "quantity": "100"},
        {"activity": "purchased_heat_steam", "source_identity": "", "quantity": "100"},
    ]
    assert boundary_conflict(missing_identity) is None
    review = boundary_review(missing_identity)
    assert len(review) == 1
    assert "Neither activity was deleted." in review[0]
    assert "held out of the official total" in review[0]
    repeat = boundary_review(
        [
            {"activity": "stationary_combustion", "source_identity": "boiler-1", "quantity": "10"},
            {"activity": "stationary_combustion", "source_identity": "boiler-1", "quantity": "25"},
        ]
    )
    assert any("submitted again" in note for note in repeat)
    from fastapi_app.uop_reportable import UOP_REPORTABLE_SAVE_ENABLED
    from fastapi_app.ssp_reportable import SSP_REPORTABLE_SAVE_ENABLED

    assert UOP_REPORTABLE_SAVE_ENABLED is False
    assert SSP_REPORTABLE_SAVE_ENABLED is False


def test_open_requirements_name_the_missing_registers_without_values():
    codes = {item.code for item in OPEN_REQUIREMENTS}
    assert {
        "pakistan_grid_electricity",
        "ar6_gwp",
        "pta_process",
        "industrial_wastewater",
        "pakistan_fuel_composition",
        "carbon_mass_fractions",
    } <= codes
    assert all(not hasattr(item, "value") for item in OPEN_REQUIREMENTS)
