"""Shared /api/v1 dependencies."""

from __future__ import annotations

import json
import os
import secrets
import uuid
from typing import Any, Dict, Optional

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from ..auth_deps import get_current_user
from ..auth_models import User, UserOrganization
from ..auth_org import OrgContext, get_current_org_context
from ..db import bind_request_context, get_db
from ..platform.tenancy.models import PlatformAdministrator

ADMIN_ROLES = frozenset({"admin", "owner"})


def require_org_context(
    ctx: OrgContext = Depends(get_current_org_context),
) -> OrgContext:
    if ctx.organization_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No organization context; join or create an organization first",
        )
    return ctx


def _registered_platform_admin(db: Session, user_id: uuid.UUID) -> bool:
    """True when this user is registered. The table is not readable by the runtime role."""
    try:
        row = (
            db.query(PlatformAdministrator)
            .filter(PlatformAdministrator.user_id == user_id)
            .first()
        )
        return row is not None
    except (ProgrammingError, DBAPIError):
        db.rollback()
    bind_request_context(db, user_id=user_id)
    try:
        registered = db.execute(text("SELECT app.current_user_is_platform_admin()")).scalar()
    except (ProgrammingError, DBAPIError):
        db.rollback()
        return False
    return bool(registered)


def require_platform_admin(
    authorization: Optional[str] = Header(default=None),
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
    db: Session = Depends(get_db),
) -> User:
    """
    Platform administration requires the server admin key and a signed-in user
    who is registered in app.platform_administrators. A caller-supplied name is
    not an administrator identity.
    """
    expected = (
        os.environ.get("ADMIN_API_KEY") or os.environ.get("ADMIN_PASSWORD") or ""
    ).strip()
    provided = (x_admin_key or "").strip()
    if not expected or not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing admin key",
        )
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Platform administrator sign-in is required",
        )
    user = get_current_user(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=token.strip()),
        db,
    )
    if not _registered_platform_admin(db, user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform administrator is not registered",
        )
    bind_request_context(db, user_id=user.id, admin_proof=expected)
    return user


def get_membership(
    db: Session,
    user_id: uuid.UUID,
    organization_id: uuid.UUID,
) -> Optional[UserOrganization]:
    return (
        db.query(UserOrganization)
        .filter(
            UserOrganization.user_id == user_id,
            UserOrganization.organization_id == organization_id,
        )
        .first()
    )


def _membership_permissions(
    db: Session, user_id: uuid.UUID, organization_id: uuid.UUID
) -> Dict[str, Any]:
    raw = db.execute(
        text(
            """
            SELECT permissions FROM public.user_organizations
            WHERE user_id = :user_id AND organization_id = :organization_id
            LIMIT 1
            """
        ),
        {"user_id": str(user_id), "organization_id": str(organization_id)},
    ).scalar()
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return dict(raw)


def require_org_member(
    organization_id: uuid.UUID,
    ctx: OrgContext = Depends(get_current_org_context),
    db: Session = Depends(get_db),
) -> UserOrganization:
    membership = get_membership(db, ctx.user.id, organization_id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this organization",
        )
    return membership


def require_org_admin(
    organization_id: uuid.UUID,
    ctx: OrgContext = Depends(get_current_org_context),
    db: Session = Depends(get_db),
) -> UserOrganization:
    membership = require_org_member(organization_id, ctx, db)
    if (membership.role or "").lower() not in ADMIN_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin or owner role required",
        )
    return membership


def require_can_invite(
    organization_id: uuid.UUID,
    ctx: OrgContext = Depends(get_current_org_context),
    db: Session = Depends(get_db),
) -> UserOrganization:
    """Admin/owner role, or permissions.can_manage_organizations / can_invite_users."""
    membership = require_org_member(organization_id, ctx, db)
    if (membership.role or "").lower() in ADMIN_ROLES:
        return membership
    perms = _membership_permissions(db, ctx.user.id, organization_id)
    if perms.get("can_manage_organizations") or perms.get("can_invite_users"):
        return membership
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin role or invite permission required",
    )
