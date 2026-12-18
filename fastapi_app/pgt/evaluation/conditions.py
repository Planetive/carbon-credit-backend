"""Explicit typed condition evaluation. Free-text is never treated as executable logic."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence


ALLOWED_CONDITION_TYPES = frozenset(
    {
        "metric_equals",
        "unit_equals",
        "boundary_equals",
        "activity_code_equals",
        "context_confirmed",
        "reporting_period_matched",
        "excludes_pcaf_attributed",
        "boolean_equals",
        "applicability_flag",
        "pathway_selected",
    }
)


def validate_typed_condition(condition: Mapping[str, Any]) -> None:
    if not isinstance(condition, Mapping):
        raise ValueError("typed condition must be an object")
    ctype = condition.get("type")
    if ctype not in ALLOWED_CONDITION_TYPES:
        raise ValueError(f"unsupported typed condition type: {ctype}")


def evaluate_typed_condition(condition: Mapping[str, Any], context: Mapping[str, Any]) -> str:
    """Return 'met', 'not_met', or 'insufficient_information'."""
    validate_typed_condition(condition)
    ctype = condition["type"]

    if ctype == "metric_equals":
        provided = context.get("metric")
        if provided is None:
            return "insufficient_information"
        return "met" if provided == condition.get("value") else "not_met"

    if ctype == "unit_equals":
        provided = context.get("unit")
        if provided is None:
            return "insufficient_information"
        return "met" if provided == condition.get("value") else "not_met"

    if ctype == "boundary_equals":
        provided = context.get("measurement_boundary")
        if provided is None:
            return "insufficient_information"
        return "met" if provided == condition.get("value") else "not_met"

    if ctype == "activity_code_equals":
        provided = context.get("activity_code")
        if provided is None:
            return "insufficient_information"
        return "met" if provided == condition.get("value") else "not_met"

    if ctype == "context_confirmed":
        flag = context.get("context_confirmed")
        if flag is None:
            return "insufficient_information"
        return "met" if flag is True else "not_met"

    if ctype == "reporting_period_matched":
        flag = context.get("reporting_period_matched")
        if flag is None:
            return "insufficient_information"
        return "met" if flag is True else "not_met"

    if ctype == "excludes_pcaf_attributed":
        # PCAF-attributed emissions are never an acceptable substitute.
        if context.get("uses_pcaf_attributed_emissions") is True:
            return "not_met"
        if context.get("uses_pcaf_attributed_emissions") is None and condition.get("required") is True:
            return "insufficient_information"
        return "met"

    if ctype == "boolean_equals":
        key = condition.get("key") or "value"
        provided = context.get(key)
        if provided is None:
            return "insufficient_information"
        return "met" if bool(provided) is bool(condition.get("value")) else "not_met"

    if ctype == "applicability_flag":
        key = condition.get("key")
        if not key:
            return "insufficient_information"
        provided = context.get(key)
        if provided is None:
            return "insufficient_information"
        expected = condition.get("value", True)
        return "met" if provided is expected else "not_met"

    if ctype == "pathway_selected":
        provided = context.get("selected_pathway")
        if provided is None:
            return "insufficient_information"
        return "met" if provided == condition.get("value") else "not_met"

    raise ValueError(f"unhandled typed condition type: {ctype}")


def evaluate_typed_conditions(
    conditions: Optional[Sequence[Mapping[str, Any]]],
    context: Mapping[str, Any],
    *,
    logic: str = "all",
) -> str:
    """Combine typed conditions. Returns met / not_met / insufficient_information."""
    items = list(conditions or [])
    if not items:
        return "met"
    if logic not in {"all", "any"}:
        raise ValueError(f"unsupported condition logic: {logic}")

    results = [evaluate_typed_condition(item, context) for item in items]
    if logic == "all":
        if any(r == "not_met" for r in results):
            return "not_met"
        if any(r == "insufficient_information" for r in results):
            return "insufficient_information"
        return "met"

    if any(r == "met" for r in results):
        return "met"
    if all(r == "not_met" for r in results):
        return "not_met"
    return "insufficient_information"


def free_text_is_not_structured(applicability: Optional[Mapping[str, Any]]) -> bool:
    """Guard: structured=true requires non-empty typed_conditions."""
    if not applicability:
        return True
    if applicability.get("structured") is True:
        return bool(applicability.get("typed_conditions"))
    return True
