"""Question text, branching, and saved-answer checks. No grants."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ..modules.registry import CUSTOMER_TYPES

TRI_STATE = ("yes", "no", "unknown", "not_applicable")
SITE_CHOICES = ("organization", "by_site", "unknown", "not_applicable")
CONSOLIDATION_CHOICES = ("whole_company", "share", "unknown", "not_applicable")
OBJECTIVES = ("inventory", "stakeholder_report", "financed_emissions", "other")
AUDIENCES = ("management", "lender", "regulator", "customer")
DATA_SOURCES = (
    "fuel_bills",
    "vehicle_records",
    "electricity_bills",
    "steam_invoices",
    "refrigerant_records",
    "production_quantities",
    "unknown",
    "not_applicable",
)

FIXED_CODES = (
    "customer_type",
    "legal_name",
    "countries",
    "primary_industry",
    "secondary_industries",
    "other_industry_label",
    "site_count",
    "facilities",
    "objectives",
    "other_objective",
    "reporting_year",
    "consolidation",
    "audiences",
    "data_on_hand",
)


def _industries(answers: Dict[str, Any]) -> List[str]:
    codes: List[str] = []
    primary = answers.get("primary_industry")
    if isinstance(primary, str) and primary:
        codes.append(primary)
    secondary = answers.get("secondary_industries") or []
    if isinstance(secondary, list):
        codes.extend(code for code in secondary if isinstance(code, str) and code)
    return codes


def _has(answers: Dict[str, Any], code: str) -> bool:
    return code in _industries(answers)


def _finance(answers: Dict[str, Any]) -> bool:
    if answers.get("customer_type") in ("financial_institution", "mixed"):
        return True
    objectives = answers.get("objectives") or []
    return isinstance(objectives, list) and "financed_emissions" in objectives


ActivityRule = Tuple[str, str, Tuple[str, ...], Callable[[Dict[str, Any]], bool]]

ACTIVITIES: Tuple[ActivityRule, ...] = (
    (
        "burn_fuel",
        "We burn fuel in boilers, heaters, furnaces, or generators.",
        ("corporate_stationary",),
        lambda _answers: True,
    ),
    (
        "vehicles",
        "We use cars, trucks, or other vehicles and equipment.",
        ("corporate_mobile",),
        lambda _answers: True,
    ),
    (
        "buy_electricity",
        "We buy electricity.",
        ("corporate_electricity",),
        lambda _answers: True,
    ),
    (
        "buy_heat",
        "We buy steam or heat from another organization.",
        ("corporate_heat_steam",),
        lambda _answers: True,
    ),
    (
        "refrigerant",
        "Our cooling equipment loses refrigerant.",
        ("corporate_refrigerants",),
        lambda _answers: True,
    ),
    (
        "value_chain",
        "We want the wider value chain, such as travel, waste, or purchased goods.",
        ("corporate_scope3",),
        lambda _answers: True,
    ),
    (
        "lend",
        "We lend, invest, or hold a portfolio.",
        ("pcaf_financed",),
        _finance,
    ),
    (
        "facilitate",
        "We facilitate deals without holding the loan.",
        ("pcaf_facilitated",),
        _finance,
    ),
    (
        "use_of_proceeds",
        "We assess use of proceeds.",
        ("pcaf_uop",),
        _finance,
    ),
    (
        "securitization",
        "We assess securitizations.",
        ("pcaf_securitization",),
        _finance,
    ),
    (
        "flare",
        "We flare or vent gas.",
        ("og_flaring_venting",),
        lambda answers: _has(answers, "oil_and_gas"),
    ),
    (
        "pta",
        "We produce PTA or a similar chemical.",
        ("chem_pta_process",),
        lambda answers: _has(answers, "chemical_manufacturing"),
    ),
    (
        "wastewater",
        "We treat wastewater on site.",
        ("shared_wastewater",),
        lambda answers: _has(answers, "chemical_manufacturing")
        or _has(answers, "oil_and_gas")
        or _has(answers, "agriculture"),
    ),
    (
        "sf6",
        "We have electrical equipment that contains SF6.",
        ("shared_sf6",),
        lambda answers: _has(answers, "chemical_manufacturing") or _has(answers, "electronics"),
    ),
    (
        "farming",
        "We farm, use fertilizer, or keep livestock.",
        ("ag_fertilizer", "ag_soil", "ag_livestock"),
        lambda answers: _has(answers, "agriculture"),
    ),
)

ACTIVITY_CODES = {rule[0]: rule for rule in ACTIVITIES}
KNOWN_CODES = set(FIXED_CODES) | set(ACTIVITY_CODES)


def visible_activities(answers: Dict[str, Any]) -> List[ActivityRule]:
    return [rule for rule in ACTIVITIES if rule[3](answers)]


def _present(answers: Dict[str, Any], code: str) -> bool:
    return code in answers and answers.get(code) not in (None, "")


def _section_complete(code: str, answers: Dict[str, Any]) -> bool:
    if code == "organization":
        return (
            answers.get("customer_type") in CUSTOMER_TYPES
            and _present(answers, "legal_name")
            and isinstance(answers.get("countries"), list)
            and len(answers.get("countries") or []) > 0
        )
    if code == "industry":
        if not _present(answers, "primary_industry"):
            return False
        if "secondary_industries" not in answers:
            return False
        industries = _industries(answers)
        if "other" in industries and not _present(answers, "other_industry_label"):
            return False
        return True
    if code == "sites":
        choice = answers.get("site_count")
        if choice not in SITE_CHOICES:
            return False
        if choice == "by_site":
            facilities = answers.get("facilities") or []
            return isinstance(facilities, list) and any(
                isinstance(item, dict) and str(item.get("name") or "").strip()
                for item in facilities
            )
        return True
    if code == "objectives":
        chosen = answers.get("objectives")
        if not isinstance(chosen, list) or not chosen:
            return False
        if "other" in chosen and not _present(answers, "other_objective"):
            return False
        return True
    if code == "activities":
        return all(_present(answers, rule[0]) for rule in visible_activities(answers))
    if code == "reporting":
        year = answers.get("reporting_year")
        audiences = answers.get("audiences")
        return (
            isinstance(year, int)
            and answers.get("consolidation") in CONSOLIDATION_CHOICES
            and isinstance(audiences, list)
            and len(audiences) > 0
        )
    if code == "data":
        return isinstance(answers.get("data_on_hand"), list)
    return False


SECTIONS: Tuple[Tuple[str, str], ...] = (
    ("organization", "Your organization"),
    ("industry", "Industry"),
    ("sites", "Sites"),
    ("objectives", "What you need this year"),
    ("activities", "What happens at the organization"),
    ("reporting", "Reporting"),
    ("data", "Information you already have"),
)


def section_state(answers: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {"code": code, "title": title, "complete": _section_complete(code, answers)}
        for code, title in SECTIONS
    ]


def onboarding_status(answers: Dict[str, Any]) -> str:
    if not answers:
        return "not_started"
    sections = section_state(answers)
    if all(section["complete"] for section in sections):
        return "complete"
    return "in_progress"


def questions_for(section: str, answers: Dict[str, Any]) -> List[Dict[str, Any]]:
    if section == "organization":
        return [
            {
                "code": "customer_type",
                "prompt": "Which best describes your organization?",
                "kind": "single",
                "options": [
                    {"value": "corporate_operator", "label": "We measure our own operations."},
                    {"value": "financial_institution", "label": "We finance or invest in other organizations."},
                    {"value": "mixed", "label": "We do both."},
                ],
            },
            {
                "code": "legal_name",
                "prompt": "What is the legal name we should put on reports?",
                "kind": "text",
                "options": [],
            },
            {
                "code": "countries",
                "prompt": "In which countries do you operate sites or employ people? Use two-letter codes such as PK, GB, or US.",
                "kind": "countries",
                "options": [],
            },
        ]
    if section == "industry":
        return [
            {
                "code": "primary_industry",
                "prompt": "What is the main industry we should use for your workspace?",
                "kind": "industry",
                "options": [],
            },
            {
                "code": "secondary_industries",
                "prompt": "Do you also operate in another industry?",
                "kind": "industries",
                "options": [],
            },
            {
                "code": "other_industry_label",
                "prompt": "What should we call that other industry?",
                "kind": "text",
                "options": [],
            },
        ]
    if section == "sites":
        return [
            {
                "code": "site_count",
                "prompt": "Do you want results for the whole organization, or also by site?",
                "kind": "single",
                "options": [
                    {"value": "organization", "label": "The whole organization is enough."},
                    {"value": "by_site", "label": "We also want results by site."},
                    {"value": "unknown", "label": "We are not sure yet."},
                    {"value": "not_applicable", "label": "Not applicable."},
                ],
            },
            {
                "code": "facilities",
                "prompt": "What should we call each site, and in which country is it?",
                "kind": "facilities",
                "options": [],
            },
        ]
    if section == "objectives":
        return [
            {
                "code": "objectives",
                "prompt": "What do you need this year?",
                "kind": "multi",
                "options": [
                    {"value": "inventory", "label": "A first inventory."},
                    {"value": "stakeholder_report", "label": "A report for customers or lenders."},
                    {"value": "financed_emissions", "label": "Financed emissions for a portfolio."},
                    {"value": "other", "label": "Something else."},
                ],
            },
            {
                "code": "other_objective",
                "prompt": "What else do you need?",
                "kind": "text",
                "options": [],
            },
        ]
    if section == "activities":
        return [
            {
                "code": rule[0],
                "prompt": rule[1],
                "kind": "tri",
                "options": [
                    {"value": "yes", "label": "Yes"},
                    {"value": "no", "label": "No"},
                    {"value": "unknown", "label": "Not sure"},
                    {"value": "not_applicable", "label": "Not applicable"},
                ],
            }
            for rule in visible_activities(answers)
        ]
    if section == "reporting":
        return [
            {
                "code": "reporting_year",
                "prompt": "Which calendar year should the first inventory cover?",
                "kind": "year",
                "options": [],
            },
            {
                "code": "consolidation",
                "prompt": "Do you report the whole company, or a share of joint operations?",
                "kind": "single",
                "options": [
                    {"value": "whole_company", "label": "The whole company."},
                    {"value": "share", "label": "A share of joint operations."},
                    {"value": "unknown", "label": "Not sure."},
                    {"value": "not_applicable", "label": "Not applicable."},
                ],
            },
            {
                "code": "audiences",
                "prompt": "Who will read the report?",
                "kind": "multi",
                "options": [
                    {"value": "management", "label": "Internal management"},
                    {"value": "lender", "label": "A lender or investor"},
                    {"value": "regulator", "label": "A regulator"},
                    {"value": "customer", "label": "A customer"},
                ],
            },
        ]
    if section == "data":
        return [
            {
                "code": "data_on_hand",
                "prompt": "Which of these can you already provide?",
                "kind": "multi",
                "options": [
                    {"value": "fuel_bills", "label": "Fuel bills"},
                    {"value": "vehicle_records", "label": "Vehicle fuel or distance"},
                    {"value": "electricity_bills", "label": "Electricity bills"},
                    {"value": "steam_invoices", "label": "Steam invoices"},
                    {"value": "refrigerant_records", "label": "Refrigerant service records"},
                    {"value": "production_quantities", "label": "Production quantities"},
                    {"value": "unknown", "label": "Not sure"},
                    {"value": "not_applicable", "label": "Not applicable"},
                ],
            }
        ]
    return []


def resume_section(answers: Dict[str, Any]) -> Optional[str]:
    for section in section_state(answers):
        if not section["complete"]:
            return section["code"]
    return None


def _string_list(value: Any, allowed: Sequence[str], label: str) -> List[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{label} must be a list")
    unknown = [item for item in value if item not in allowed]
    if unknown:
        raise ValueError(f"Unknown {label}")
    if len(value) != len(set(value)):
        raise ValueError(f"Duplicate {label}")
    return list(value)


def validate_answer(code: str, value: Any, known_industries: Sequence[str]) -> Any:
    if code not in KNOWN_CODES:
        raise ValueError("Unknown question")
    if code == "customer_type":
        if value not in CUSTOMER_TYPES:
            raise ValueError("Unknown organization type")
        return value
    if code in ("legal_name", "other_industry_label", "other_objective"):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
            raise ValueError("Enter a short answer")
        return value.strip()
    if code == "countries":
        if not isinstance(value, list):
            raise ValueError("Countries must be a list")
        cleaned = []
        for item in value:
            if not isinstance(item, str) or len(item.strip()) != 2 or not item.isalpha():
                raise ValueError("Use a two-letter country code")
            cleaned.append(item.strip().upper())
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("Duplicate country")
        return cleaned
    if code == "primary_industry":
        if value not in known_industries:
            raise ValueError("Unknown industry")
        return value
    if code == "secondary_industries":
        return _string_list(value, known_industries, "industry")
    if code == "site_count":
        if value not in SITE_CHOICES:
            raise ValueError("Unknown site choice")
        return value
    if code == "facilities":
        if not isinstance(value, list):
            raise ValueError("Sites must be a list")
        cleaned = []
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("Each site needs a name")
            name = str(item.get("name") or "").strip()
            if not name or len(name) > 200:
                raise ValueError("Each site needs a name")
            country = item.get("country_code")
            if country not in (None, ""):
                if not isinstance(country, str) or len(country.strip()) != 2:
                    raise ValueError("Use a two-letter country code")
                country = country.strip().upper()
            else:
                country = None
            cleaned.append({"name": name, "country_code": country})
        return cleaned
    if code == "objectives":
        return _string_list(value, OBJECTIVES, "objective")
    if code == "reporting_year":
        if isinstance(value, bool) or not isinstance(value, int) or value < 1990 or value > 2100:
            raise ValueError("Choose a reporting year")
        return value
    if code == "consolidation":
        if value not in CONSOLIDATION_CHOICES:
            raise ValueError("Unknown reporting boundary")
        return value
    if code == "audiences":
        chosen = _string_list(value, AUDIENCES, "audience")
        if not chosen:
            raise ValueError("Choose who will read the report")
        return chosen
    if code == "data_on_hand":
        return _string_list(value, DATA_SOURCES, "data source")
    if code in ACTIVITY_CODES:
        if value not in TRI_STATE:
            raise ValueError("Choose yes, no, unknown, or not applicable")
        return value
    raise ValueError("Unknown question")


def validate_answers(answers: Dict[str, Any], known_industries: Sequence[str]) -> Dict[str, Any]:
    if not isinstance(answers, dict) or not answers:
        raise ValueError("Save at least one answer")
    if "access_mode" in answers or "enabled" in answers:
        raise ValueError("Onboarding cannot change access")
    cleaned: Dict[str, Any] = {}
    for code, value in answers.items():
        cleaned[code] = validate_answer(code, value, known_industries)
    primary = cleaned.get("primary_industry")
    secondary = cleaned.get("secondary_industries") or []
    if primary and primary in secondary:
        raise ValueError("The main industry is already selected")
    return cleaned
