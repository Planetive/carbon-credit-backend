from fastapi_app.platform.modules.registry import method_listed, modules_for_method


def test_stationary_rows_stay_hidden_without_a_corporate_grant():
    assert "corporate_stationary" in modules_for_method("epa_stationary")
    assert method_listed("epa_stationary", lambda code: code == "pcaf_financed") is False


def test_stationary_rows_stay_visible_with_the_stationary_grant():
    assert method_listed("epa_stationary", lambda code: code == "corporate_stationary") is True


def test_unregistered_historical_methods_stay_listed():
    assert modules_for_method("historical_sheet_row") == []
    assert method_listed("historical_sheet_row", lambda _code: False) is True
