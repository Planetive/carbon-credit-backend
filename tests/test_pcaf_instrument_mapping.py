from fastapi_app.pcaf_instrument_mapping import (
    formula_uses_equity_holding,
    instrument_supports_formula,
)


def test_debt_instruments_map_only_to_valid_asset_classes():
    assert instrument_supports_formula("project_finance", "project-finance")
    assert instrument_supports_formula("mortgage", "mortgage")
    assert instrument_supports_formula("vehicle_finance", "motor-vehicle-loan")
    assert instrument_supports_formula("term_loan", "business-loan")
    assert not instrument_supports_formula("mortgage", "business-loan")
    assert not instrument_supports_formula("other", "business-loan")


def test_corporate_finance_formula_keys_bind_debt_and_equity_separately():
    assert formula_uses_equity_holding("1a-listed-equity")
    assert formula_uses_equity_holding("1b-unlisted-equity")
    assert instrument_supports_formula("term_loan", "1b-unlisted-equity")
    assert instrument_supports_formula("revolving_credit", "1a-listed-equity")
    assert instrument_supports_formula("bond", "1b-unlisted-equity")
    assert instrument_supports_formula("equity_investment", "1a-listed-equity")
    assert instrument_supports_formula("equity_investment", "1b-unlisted-equity")
    assert not instrument_supports_formula("equity_investment", "business-loan")
    assert not instrument_supports_formula("equity_investment", "1b-project-finance")
    assert not instrument_supports_formula("term_loan", "1b-project-finance")
    assert not instrument_supports_formula("mortgage", "1b-unlisted-equity")
