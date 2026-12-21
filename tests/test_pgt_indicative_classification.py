from fastapi_app.pgt.classification_service import _map_response_to_input, derive_eligibility_context
from fastapi_app.pgt.isolated_guards import classification_pilot_allowed, indicative_classification_allowed


def test_pending_evidence_keeps_saved_answer_for_indicative_only():
    response = {
        "requirement_id": "pgt2025:tsc:1",
        "state": "pending_evidence",
        "answer_type": "boolean",
        "boolean_value": True,
    }
    common = {"activity_code": "E1", "period_start": None, "period_end": None}
    assert _map_response_to_input(response, **common) == {"pending_evidence": True}
    assert _map_response_to_input(response, **common, indicative=True) == {"boolean_value": True}


def test_pending_evidence_without_an_answer_stays_insufficient():
    response = {"requirement_id": "pgt2025:tsc:1", "state": "pending_evidence", "answer_type": "boolean"}
    result = _map_response_to_input(
        response, activity_code="E1", period_start=None, period_end=None, indicative=True
    )
    assert result == {}


def test_documentary_evidence_is_deferred_but_not_eligibility_answers():
    eligibility = {
        "activity_description": "Solar generation project",
        "technology_project_type": "Photovoltaic",
        "financed_purpose": "Construction",
        "applicable_scope": "Utility scale",
        "activity_description_confirmed": True,
        "technology_matches_card": True,
        "financed_purpose_in_scope": True,
        "applicable_scope_confirmed": True,
    }
    snapshot = {"eligibility_context": eligibility}
    activity = {"activity_code": "E1"}
    verified = derive_eligibility_context(snapshot, activity)
    indicative = derive_eligibility_context(snapshot, activity, indicative=True)
    assert not any(verified.get(key) is True for key in eligibility if key.endswith("confirmed") or key.endswith("in_scope") or key.endswith("matches_card"))
    assert all(indicative.get(key) is True for key in (
        "activity_description_confirmed", "technology_matches_card",
        "financed_purpose_in_scope", "applicable_scope_confirmed",
    ))


def test_missing_eligibility_information_is_not_forced_positive():
    context = derive_eligibility_context({"eligibility_context": {}}, {"activity_code": "E1"}, indicative=True)
    assert context == {"evidence_verification_pending": True}


def test_production_indicative_flag_does_not_enable_formal_local_pilot(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    monkeypatch.delenv("PGT_ISOLATED_ENVIRONMENT", raising=False)
    monkeypatch.setenv("PGT_INDICATIVE_CLASSIFICATION_ENABLED", "1")
    assert indicative_classification_allowed() is True
    assert classification_pilot_allowed() is False
    monkeypatch.setenv("PGT_INDICATIVE_CLASSIFICATION_ENABLED", "0")
    assert indicative_classification_allowed() is False
