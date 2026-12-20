"""Identical PCAF inputs keep the same financed-emissions result after FI.1 binding metadata."""

import json
from pathlib import Path

from fastapi_app.calculation_engine import CalculationEngine
from fastapi_app.finance_models import CompanyType
from tests.test_pcaf_phase3a_formula_consistency import _equity_inputs

SAMPLE = json.loads(
    (Path(__file__).parent / "fixtures" / "pcaf_phase3a_parity.json").read_text(encoding="utf-8")
)["sample"]


def test_binding_metadata_does_not_change_pcaf_result():
    engine = CalculationEngine()
    inputs = _equity_inputs(SAMPLE, False)
    baseline = engine.calculate("1b-unlisted-equity", inputs, CompanyType.PRIVATE)
    annotated = engine.calculate(
        "1b-unlisted-equity",
        {
            **inputs,
            "financing_facility_id": "11111111-1111-1111-1111-111111111111",
            "financing_snapshot_id": "22222222-2222-2222-2222-222222222222",
            "financing_amount_basis": "outstanding_financing",
            "financing_currency": "PKR",
            "financing_period_start": "2025-01-01",
            "financing_period_end": "2025-12-31",
            "reporting_year": "2025",
            "financing_instance_id": "facility-loan-1",
        },
        CompanyType.PRIVATE,
    )
    assert annotated.financed_emissions == baseline.financed_emissions
    assert annotated.attribution_factor == baseline.attribution_factor
    assert annotated.data_quality_score == baseline.data_quality_score
