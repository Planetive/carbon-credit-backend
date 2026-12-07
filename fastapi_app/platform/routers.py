"""Organization profile, facilities, and workspace capabilities."""

from __future__ import annotations

import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from ..auth_models import User
from ..auth_org import OrgContext
from ..db import bind_request_context, get_db
from ..routers.deps import require_org_context, require_platform_admin
from .access.authorization import access_mode_for, facility_for_org, require_action
from .access.capabilities import workspace_capabilities
from .modules.registry import ACCESS_MODES, CUSTOMER_TYPES, INDUSTRY_CODES, get_module
from .schemas import (
    AccessModeWrite,
    FacilityCreate,
    FacilityOut,
    FacilityUpdate,
    IndustryOut,
    IndustryReplace,
    ModuleGrantOut,
    ModuleGrantWrite,
    OrganizationProfileOut,
    OrganizationProfileWrite,
    WorkspaceCapabilities,
)
from .onboarding.routes import router as onboarding_router
from .tenancy.models import (
    Facility,
    IndustryCatalog,
    OrganizationIndustry,
    OrganizationModuleGrant,
    OrganizationProfile,
    PlatformAdminEvent,
)

router = APIRouter(tags=["platform"])
router.include_router(onboarding_router)

_FACILITY_STATUSES = frozenset({"active", "inactive"})


def _catalog_codes(db: Session) -> Optional[set]:
    if not hasattr(db, "query"):
        return None
    try:
        rows = db.query(IndustryCatalog).all()
    except ProgrammingError as exc:
        if "does not exist" not in str(exc).lower():
            raise
        return None
    if not rows:
        return None
    return {row.code for row in rows if row.active}


def _require_known_industry(db: Session, code: str) -> None:
    active = _catalog_codes(db)
    allowed = active if active is not None else set(INDUSTRY_CODES)
    if code not in allowed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown industry",
        )


def _require_admin(ctx: OrgContext) -> None:
    if (ctx.role or "").lower() not in ("admin", "owner"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization admin required",
        )


def _profile_out(db: Session, organization_id: uuid.UUID) -> OrganizationProfileOut:
    profile = (
        db.query(OrganizationProfile)
        .filter(OrganizationProfile.organization_id == organization_id)
        .first()
    )
    industries = (
        db.query(OrganizationIndustry)
        .filter(OrganizationIndustry.organization_id == organization_id)
        .all()
    )
    return OrganizationProfileOut(
        organization_id=organization_id,
        customer_type=None if profile is None else profile.customer_type,
        access_mode="legacy" if profile is None else profile.access_mode,
        countries=[] if profile is None else list(profile.countries or []),
        configuration={} if profile is None else dict(profile.configuration or {}),
        industries=[
            IndustryOut(industry_code=row.industry_code, is_primary=bool(row.is_primary))
            for row in sorted(industries, key=lambda row: row.industry_code)
        ],
    )


@router.get("/modules", response_model=WorkspaceCapabilities)
def list_modules(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> WorkspaceCapabilities:
    require_action(db, ctx, "view")
    return workspace_capabilities(db, ctx.organization_id)


@router.get("/workspace/capabilities", response_model=WorkspaceCapabilities)
def get_workspace_capabilities(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> WorkspaceCapabilities:
    require_action(db, ctx, "view")
    return workspace_capabilities(db, ctx.organization_id)


@router.get("/organization/profile", response_model=OrganizationProfileOut)
def get_organization_profile(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> OrganizationProfileOut:
    require_action(db, ctx, "view")
    return _profile_out(db, ctx.organization_id)


@router.put("/organization/profile", response_model=OrganizationProfileOut)
def put_organization_profile(
    body: OrganizationProfileWrite,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> OrganizationProfileOut:
    _require_admin(ctx)
    if body.customer_type not in CUSTOMER_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown customer type",
        )
    profile = (
        db.query(OrganizationProfile)
        .filter(OrganizationProfile.organization_id == ctx.organization_id)
        .first()
    )
    if profile is None:
        profile = OrganizationProfile(
            organization_id=ctx.organization_id,
            customer_type=body.customer_type,
            access_mode=access_mode_for(db, ctx.organization_id),
            countries=list(body.countries),
            configuration=dict(body.configuration),
        )
        db.add(profile)
    else:
        profile.customer_type = body.customer_type
        profile.countries = list(body.countries)
        profile.configuration = dict(body.configuration)
        db.add(profile)
    db.commit()
    return _profile_out(db, ctx.organization_id)


@router.put("/organization/industries", response_model=OrganizationProfileOut)
def replace_industries(
    body: IndustryReplace,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> OrganizationProfileOut:
    _require_admin(ctx)
    if not body.industries:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one industry is required",
        )
    codes = [item.industry_code for item in body.industries]
    if len(codes) != len(set(codes)):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Duplicate industry",
        )
    for code in codes:
        _require_known_industry(db, code)
    if sum(1 for item in body.industries if item.is_primary) != 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Exactly one primary industry is required",
        )
    existing = (
        db.query(OrganizationIndustry)
        .filter(OrganizationIndustry.organization_id == ctx.organization_id)
        .all()
    )
    for row in existing:
        db.delete(row)
    db.flush()
    for item in body.industries:
        db.add(
            OrganizationIndustry(
                organization_id=ctx.organization_id,
                industry_code=item.industry_code,
                is_primary=item.is_primary,
            )
        )
    db.commit()
    return _profile_out(db, ctx.organization_id)


@router.get("/facilities", response_model=List[FacilityOut])
def list_facilities(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[Facility]:
    require_action(db, ctx, "view")
    return (
        db.query(Facility)
        .filter(Facility.organization_id == ctx.organization_id)
        .all()
    )


@router.post("/facilities", response_model=FacilityOut, status_code=status.HTTP_201_CREATED)
def create_facility(
    body: FacilityCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Facility:
    require_action(db, ctx, "edit")
    if body.status not in _FACILITY_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown facility status",
        )
    row = Facility(
        organization_id=ctx.organization_id,
        name=body.name.strip(),
        country_code=body.country_code,
        status=body.status,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.patch("/facilities/{facility_id}", response_model=FacilityOut)
def patch_facility(
    facility_id: uuid.UUID,
    body: FacilityUpdate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Facility:
    require_action(db, ctx, "edit")
    row = facility_for_org(db, ctx.organization_id, facility_id)
    data = body.model_dump(exclude_unset=True)
    if "status" in data and data["status"] not in _FACILITY_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown facility status",
        )
    if "name" in data and data["name"] is not None:
        data["name"] = data["name"].strip()
    for key, value in data.items():
        setattr(row, key, value)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _audit(
    db: Session,
    organization_id: uuid.UUID,
    administrator: User,
    action: str,
    review_note: str,
    detail: dict,
) -> None:
    bind_request_context(db, organization_id=organization_id, user_id=administrator.id)
    recorded = dict(detail)
    recorded["administrator_id"] = str(administrator.id)
    recorded["administrator_email"] = administrator.email
    db.add(
        PlatformAdminEvent(
            organization_id=organization_id,
            actor=str(administrator.id),
            action=action,
            review_note=review_note.strip(),
            detail=recorded,
        )
    )


def _clear_access_cache(db: Session) -> None:
    info = getattr(db, "info", None)
    if isinstance(info, dict):
        info.pop("_access_org", None)
        info.pop("_access_mode", None)


@router.put(
    "/platform/organizations/{organization_id}/access",
    response_model=OrganizationProfileOut,
)
def put_platform_access(
    organization_id: uuid.UUID,
    body: AccessModeWrite,
    administrator: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> OrganizationProfileOut:
    if body.access_mode not in ACCESS_MODES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown access mode",
        )
    if body.customer_type is not None and body.customer_type not in CUSTOMER_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown customer type",
        )
    bind_request_context(
        db, organization_id=organization_id, user_id=administrator.id
    )
    profile = (
        db.query(OrganizationProfile)
        .filter(OrganizationProfile.organization_id == organization_id)
        .first()
    )
    if profile is None:
        if body.customer_type is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="customer_type is required when opening organization access",
            )
        profile = OrganizationProfile(
            organization_id=organization_id,
            customer_type=body.customer_type,
            access_mode=body.access_mode,
            countries=[],
            configuration={"review_note": body.review_note},
        )
        db.add(profile)
    else:
        profile.access_mode = body.access_mode
        if body.customer_type is not None:
            profile.customer_type = body.customer_type
        configuration = dict(profile.configuration or {})
        configuration["review_note"] = body.review_note
        profile.configuration = configuration
        db.add(profile)
    _audit(
        db,
        organization_id,
        administrator,
        "access_mode",
        body.review_note,
        {"access_mode": body.access_mode, "customer_type": body.customer_type},
    )
    _clear_access_cache(db)
    db.commit()
    return _profile_out(db, organization_id)


@router.put(
    "/platform/organizations/{organization_id}/modules/{module_code}",
    response_model=ModuleGrantOut,
)
def put_platform_module_grant(
    organization_id: uuid.UUID,
    module_code: str,
    body: ModuleGrantWrite,
    administrator: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> ModuleGrantOut:
    bind_request_context(db, organization_id=organization_id, user_id=administrator.id)
    if get_module(module_code) is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown module",
        )
    row = (
        db.query(OrganizationModuleGrant)
        .filter(
            OrganizationModuleGrant.organization_id == organization_id,
            OrganizationModuleGrant.module_code == module_code,
        )
        .first()
    )
    if row is None:
        row = OrganizationModuleGrant(
            organization_id=organization_id,
            module_code=module_code,
            enabled=body.enabled,
            review_note=body.review_note.strip(),
        )
        db.add(row)
    else:
        row.enabled = body.enabled
        row.review_note = body.review_note.strip()
        db.add(row)
    _audit(
        db,
        organization_id,
        administrator,
        "module_grant",
        body.review_note,
        {"module_code": module_code, "enabled": bool(body.enabled)},
    )
    db.commit()
    return ModuleGrantOut(
        organization_id=organization_id,
        module_code=module_code,
        enabled=bool(row.enabled),
        review_note=row.review_note,
    )
