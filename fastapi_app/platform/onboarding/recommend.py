"""Map saved answers to suggestions. This module never reads or writes grants."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from ..modules.registry import MODULES
from .questionnaire import ACTIVITY_CODES, visible_activities

OUTSIDE_REGISTRY = {
    "ag_fertilizer": ("Fertilizer", "planned"),
    "ag_soil": ("Agricultural soils", "planned"),
    "ag_livestock": ("Livestock", "planned"),
}

INTEREST = {"yes", "unknown"}


def _spec(code: str):
    if code in MODULES:
        module = MODULES[code]
        return module.name, module.status, list(module.methods)
    name, status = OUTSIDE_REGISTRY.get(code, (code, "planned"))
    return name, status, []


def _label(status: str, recommended: bool, authorized: bool) -> str:
    if status != "active":
        return "Not available yet" if status != "deferred" else "Unavailable"
    if authorized:
        return "Authorized"
    if recommended:
        return "Suggested"
    return "Unavailable"


def _item(
    code: str,
    *,
    recommended: bool,
    uncertain: bool,
    reason: str,
    capabilities: Dict[str, Any],
) -> Dict[str, Any]:
    name, status, methods = _spec(code)
    capability = capabilities.get(code)
    authorized = bool(capability and capability.entitled)
    callable_now = bool(capability and capability.callable and status == "active")
    reporting = bool(capability and capability.reporting_eligible)
    method_rows = []
    for method in methods:
        method_rows.append(
            {
                "method_id": method.method_id,
                "reportable": bool(method.reportable),
                "generic_write": bool(method.generic_write),
                "available": callable_now,
            }
        )
    return {
        "module_code": code,
        "name": name,
        "status": status,
        "recommended": recommended,
        "uncertain": uncertain,
        "authorized": authorized,
        "callable": callable_now,
        "reporting_eligible": reporting,
        "availability_label": _label(status, recommended, authorized),
        "reason": reason,
        "methods": method_rows,
    }


def build_recommendation(answers: Dict[str, Any], modules: Iterable[Any]) -> Dict[str, Any]:
    capabilities = {module.code: module for module in modules}
    recommended_codes: Dict[str, Dict[str, Any]] = {}
    for code, prompt, module_codes, _visible in visible_activities(answers):
        answer = answers.get(code)
        if answer not in INTEREST:
            continue
        uncertain = answer == "unknown"
        for module_code in module_codes:
            current = recommended_codes.get(module_code)
            if current and not current["uncertain"]:
                continue
            recommended_codes[module_code] = {
                "uncertain": uncertain if current is None else current["uncertain"] and uncertain,
                "reason": prompt,
            }

    recommended = [
        _item(
            code,
            recommended=True,
            uncertain=bool(meta["uncertain"]),
            reason=meta["reason"],
            capabilities=capabilities,
        )
        for code, meta in recommended_codes.items()
    ]
    authorized = [
        _item(
            module.code,
            recommended=module.code in recommended_codes,
            uncertain=bool(recommended_codes.get(module.code, {}).get("uncertain")),
            reason="Enabled for this organization.",
            capabilities=capabilities,
        )
        for module in modules
        if module.entitled
    ]
    available_methods = []
    reportable_methods = []
    for item in authorized:
        for method in item["methods"]:
            if method["available"]:
                available_methods.append(
                    {"module_code": item["module_code"], **method}
                )
            if method["available"] and method["reportable"] and item["reporting_eligible"]:
                reportable_methods.append(
                    {"module_code": item["module_code"], **method}
                )
    unsupported = [
        item
        for item in recommended
        if item["status"] != "active"
    ]
    for module in modules:
        if module.status in ("planned", "preview", "deferred") and module.code not in recommended_codes:
            if module.status == "deferred" or any(
                industry in getattr(module, "industries", ())
                for industry in _selected(answers)
            ):
                unsupported.append(
                    _item(
                        module.code,
                        recommended=False,
                        uncertain=False,
                        reason=module.description,
                        capabilities=capabilities,
                    )
                )
    if "agriculture" in _selected(answers):
        for code in ("ag_fertilizer", "ag_soil", "ag_livestock"):
            if code in recommended_codes:
                continue
            unsupported.append(
                _item(
                    code,
                    recommended=False,
                    uncertain=False,
                    reason="Not built.",
                    capabilities=capabilities,
                )
            )
    return {
        "recommended": recommended,
        "authorized": authorized,
        "available_methods": available_methods,
        "reportable_methods": reportable_methods,
        "unsupported": unsupported,
    }


def _selected(answers: Dict[str, Any]) -> List[str]:
    codes = []
    primary = answers.get("primary_industry")
    if isinstance(primary, str):
        codes.append(primary)
    secondary = answers.get("secondary_industries") or []
    if isinstance(secondary, list):
        codes.extend(code for code in secondary if isinstance(code, str))
    return codes


def activity_modules(code: str) -> tuple:
    rule = ACTIVITY_CODES.get(code)
    if rule is None:
        return ()
    return rule[2]
