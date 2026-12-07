"""Save onboarding answers and project the workspace. Does not grant modules."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from ...auth_org import OrgContext
from ...portfolio_models import Organization
from ..access.authorization import access_mode_for
from ..access.capabilities import workspace_capabilities
from ..modules.registry import INDUSTRY_CODES
from ..tenancy.models import (
    Facility,
    IndustryCatalog,
    OnboardingResponse,
    OrganizationIndustry,
    OrganizationProfile,
)
from .questionnaire import (
    onboarding_status,
    questions_for,
    resume_section,
    section_state,
    validate_answers,
)
from .recommend import build_recommendation

INDUSTRY_LABELS = {
    "financial_services": "Financial services",
    "oil_and_gas": "Oil and gas",
    "chemical_manufacturing": "Chemical manufacturing",
    "agriculture": "Agriculture",
    "technology": "Technology",
    "electronics": "Electronics",
    "other": "Other",
}


def catalog(db: Session) -> List[Dict[str, str]]:
    try:
        rows = db.query(IndustryCatalog).all()
    except ProgrammingError as exc:
        db.rollback()
        if "does not exist" not in str(exc).lower():
            raise
        rows = []
    active = [row for row in rows if row.active]
    if not active:
        return [{"code": code, "label": INDUSTRY_LABELS.get(code, code)} for code in INDUSTRY_CODES]
    return [
        {"code": row.code, "label": row.label}
        for row in sorted(active, key=lambda row: row.label)
    ]


def _known_industries(db: Session) -> List[str]:
    return [row["code"] for row in catalog(db)]


def _answers(db: Session, organization_id: uuid.UUID) -> Dict[str, Any]:
    rows = (
        db.query(OnboardingResponse)
        .filter(OnboardingResponse.organization_id == organization_id)
        .all()
    )
    return {row.question_code: row.answer for row in rows}


def _payload(db: Session, organization_id: uuid.UUID, answers: Dict[str, Any]) -> Dict[str, Any]:
    capabilities = workspace_capabilities(db, organization_id)
    sections = []
    for section in section_state(answers):
        sections.append(
            {
                **section,
                "questions": questions_for(section["code"], answers),
            }
        )
    return {
        "status": onboarding_status(answers),
        "resume_section": resume_section(answers),
        "answers": answers,
        "sections": sections,
        "recommendations": build_recommendation(answers, capabilities.modules),
    }


def read_onboarding(db: Session, organization_id: uuid.UUID) -> Dict[str, Any]:
    return _payload(db, organization_id, _answers(db, organization_id))


def _profile(db: Session, organization_id: uuid.UUID) -> OrganizationProfile:
    profile = (
        db.query(OrganizationProfile)
        .filter(OrganizationProfile.organization_id == organization_id)
        .first()
    )
    if profile is None:
        profile = OrganizationProfile(
            organization_id=organization_id,
            customer_type="corporate_operator",
            access_mode=access_mode_for(db, organization_id),
            countries=[],
            configuration={},
        )
        db.add(profile)
    return profile


def _apply_derived(
    db: Session,
    ctx: OrgContext,
    answers: Dict[str, Any],
    confirm_legal_name: bool,
) -> None:
    profile = _profile(db, ctx.organization_id)
    if answers.get("customer_type"):
        profile.customer_type = answers["customer_type"]
    if isinstance(answers.get("countries"), list):
        profile.countries = list(answers["countries"])
    configuration = dict(profile.configuration or {})
    configuration["onboarding"] = {
        "status": onboarding_status(answers),
        "site_reporting": answers.get("site_count"),
        "objectives": answers.get("objectives") or [],
        "reporting_year": answers.get("reporting_year"),
        "consolidation": answers.get("consolidation"),
        "audiences": answers.get("audiences") or [],
        "data_on_hand": answers.get("data_on_hand") or [],
        "other_industry_label": answers.get("other_industry_label"),
    }
    profile.configuration = configuration
    profile.access_mode = profile.access_mode or access_mode_for(db, ctx.organization_id)
    db.add(profile)

    if "primary_industry" in answers or "secondary_industries" in answers:
        primary = answers.get("primary_industry")
        secondary = answers.get("secondary_industries") or []
        if not isinstance(secondary, list):
            secondary = []
        existing = (
            db.query(OrganizationIndustry)
            .filter(OrganizationIndustry.organization_id == ctx.organization_id)
            .all()
        )
        for row in existing:
            db.delete(row)
        db.flush()
        if isinstance(primary, str) and primary:
            db.add(
                OrganizationIndustry(
                    organization_id=ctx.organization_id,
                    industry_code=primary,
                    is_primary=True,
                )
            )
        for code in secondary:
            if code != primary:
                db.add(
                    OrganizationIndustry(
                        organization_id=ctx.organization_id,
                        industry_code=code,
                        is_primary=False,
                    )
                )

    facilities = answers.get("facilities")
    if isinstance(facilities, list):
        current = (
            db.query(Facility)
            .filter(Facility.organization_id == ctx.organization_id)
            .all()
        )
        by_name = {row.name: row for row in current}
        for item in facilities:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            country = item.get("country_code")
            row = by_name.get(name)
            if row is None:
                db.add(
                    Facility(
                        organization_id=ctx.organization_id,
                        name=name,
                        country_code=country,
                        status="active",
                    )
                )
            elif country and row.country_code != country:
                row.country_code = country
                db.add(row)

    legal_name = answers.get("legal_name")
    if confirm_legal_name and isinstance(legal_name, str) and legal_name.strip():
        organization = db.query(Organization).filter(Organization.id == ctx.organization_id).first()
        if organization is not None:
            organization.name = legal_name.strip()
            db.add(organization)


def save_onboarding(
    db: Session,
    ctx: OrgContext,
    incoming: Dict[str, Any],
    confirm_legal_name: bool,
) -> Dict[str, Any]:
    try:
        cleaned = validate_answers(incoming, _known_industries(db))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    current = _answers(db, ctx.organization_id)
    merged = dict(current)
    merged.update(cleaned)
    now = datetime.now(timezone.utc)
    for code, value in cleaned.items():
        row = (
            db.query(OnboardingResponse)
            .filter(
                OnboardingResponse.organization_id == ctx.organization_id,
                OnboardingResponse.question_code == code,
            )
            .first()
        )
        if row is None:
            row = OnboardingResponse(
                organization_id=ctx.organization_id,
                question_code=code,
                answer=value,
                answered_by=None if ctx.user is None else ctx.user.id,
                updated_at=now,
            )
        else:
            row.answer = value
            row.answered_by = None if ctx.user is None else ctx.user.id
            row.updated_at = now
        db.add(row)
    _apply_derived(db, ctx, merged, confirm_legal_name)
    db.commit()
    return _payload(db, ctx.organization_id, merged)
