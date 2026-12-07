"""Onboarding and industry catalog routes. Grants stay on the platform admin API."""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ...auth_org import OrgContext
from ...db import get_db
from ...routers.deps import require_org_context
from ..access.authorization import require_action
from ..schemas import IndustryCatalogOut, OnboardingOut, OnboardingWrite
from .service import catalog, read_onboarding, save_onboarding

router = APIRouter(tags=["onboarding"])


def _admin(ctx: OrgContext) -> None:
    if (ctx.role or "").lower() not in ("admin", "owner"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization admin required",
        )


@router.get("/industries", response_model=List[IndustryCatalogOut])
def list_industries(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[dict]:
    require_action(db, ctx, "view")
    return catalog(db)


@router.get("/organization/onboarding", response_model=OnboardingOut)
def get_onboarding(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> dict:
    require_action(db, ctx, "view")
    return read_onboarding(db, ctx.organization_id)


@router.put("/organization/onboarding", response_model=OnboardingOut)
def put_onboarding(
    body: OnboardingWrite,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> dict:
    _admin(ctx)
    return save_onboarding(db, ctx, body.answers, body.confirm_legal_name)
