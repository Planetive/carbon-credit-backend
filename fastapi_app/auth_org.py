"""
Organization context for authenticated users.

Inactive memberships are ignored.
Preference order:
  1) profiles.current_organization_id when that membership is active
  2) earliest active admin/owner membership
  3) earliest other active membership
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Optional, Tuple

from datetime import datetime, timezone

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from .auth_deps import get_current_user
from .auth_models import Profile, User, UserOrganization
from .db import bind_request_context, get_db
from .platform.access.membership import membership_is_active


@dataclass(frozen=True)
class OrgContext:
    user: User
    organization_id: Optional[uuid.UUID]
    role: Optional[str]


def resolve_org_for_user(
    db: Session, user_id: uuid.UUID
) -> Tuple[Optional[uuid.UUID], Optional[str]]:
    """
    Resolve (organization_id, role) for a user.
    Returns (None, None) when the user has no active membership.
    """
    # Load only columns that exist on live EC2 profiles (avoid SELECT *)
    preferred_org_id = (
        db.query(Profile.current_organization_id)
        .filter(Profile.user_id == user_id)
        .scalar()
    )
    memberships = (
        db.query(UserOrganization)
        .filter(UserOrganization.user_id == user_id)
        .all()
    )
    active = [row for row in memberships if membership_is_active(row.status)]

    if preferred_org_id is not None:
        preferred = next(
            (row for row in active if row.organization_id == preferred_org_id),
            None,
        )
        if preferred is not None:
            return preferred.organization_id, preferred.role

    if not active:
        return None, None

    def _rank(row: UserOrganization):
        role = (row.role or "").lower()
        admin_first = 0 if role in ("admin", "owner") else 1
        created = row.created_at or datetime.max.replace(tzinfo=timezone.utc)
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return (admin_first, created)

    chosen = sorted(active, key=_rank)[0]
    return chosen.organization_id, chosen.role


def get_current_org_context(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrgContext:
    bind_request_context(db, user_id=current_user.id)
    organization_id, role = resolve_org_for_user(db, current_user.id)
    if organization_id is not None:
        bind_request_context(
            db, user_id=current_user.id, organization_id=organization_id
        )
    return OrgContext(
        user=current_user,
        organization_id=organization_id,
        role=role,
    )


def require_org_context(
    ctx: OrgContext = Depends(get_current_org_context),
) -> OrgContext:
    """Require an authenticated user with organization membership."""
    if ctx.organization_id is None:
        raise HTTPException(
            status_code=403,
            detail="Organization membership is required",
        )
    return ctx
