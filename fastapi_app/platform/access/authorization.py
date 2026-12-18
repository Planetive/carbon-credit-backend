"""Membership, grant, and action checks. Legacy mode preserves current customers."""

from __future__ import annotations

import os
import uuid
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException, status
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from ...auth_models import UserOrganization
from ...auth_org import OrgContext
from ...org_permissions import get_default_permissions
from ..modules.registry import ModuleSpec, get_method, get_module
from ..tenancy.models import Facility, OrganizationModuleGrant, OrganizationProfile

WRITE_ACTIONS = frozenset({"calculate", "edit", "approve", "export"})
_ACTION_KEYS = {
    "view": "can_view",
    "calculate": "can_calculate",
    "edit": "can_edit_activities",
    "approve": "can_approve",
    "export": "can_export",
}


def _permissions_for(db: Session, ctx: OrgContext) -> Optional[Dict[str, Any]]:
    if ctx.user is None or ctx.organization_id is None:
        return None
    row = (
        db.query(UserOrganization)
        .filter(
            UserOrganization.user_id == ctx.user.id,
            UserOrganization.organization_id == ctx.organization_id,
        )
        .first()
    )
    if row is None or not row.permissions:
        return None
    return row.permissions


def _undefined_table(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    text = str(orig or exc).lower()
    return "does not exist" in text or type(orig).__name__ == "UndefinedTable"


def _read_first(db: Session, query):
    if hasattr(db, "begin_nested"):
        with db.begin_nested():
            return query.first()
    return query.first()


def _action_permissions(db: Session, ctx: OrgContext) -> Optional[Dict[str, Any]]:
    if (ctx.role or "").lower() in ("admin", "owner"):
        return None
    return _permissions_for(db, ctx)


def require_action(db: Session, ctx: OrgContext, action: str) -> None:
    if not role_allows(ctx.role, _action_permissions(db, ctx), action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This membership cannot perform that action",
        )


def role_allows(role: Optional[str], permissions: Optional[Dict[str, Any]], action: str) -> bool:
    normalized = (role or "").lower()
    if normalized in ("admin", "owner"):
        return True
    key = _ACTION_KEYS.get(action, action)
    if permissions and key in permissions:
        return bool(permissions[key])
    defaults = get_default_permissions(normalized)
    return bool(defaults.get(key, False))


def access_mode_for(db: Session, organization_id: uuid.UUID) -> str:
    if not hasattr(db, "query"):
        return "legacy"
    info = getattr(db, "info", None)
    if isinstance(info, dict) and info.get("_access_org") == organization_id:
        return str(info.get("_access_mode") or "legacy")
    try:
        profile = _read_first(
            db,
            db.query(OrganizationProfile).filter(
                OrganizationProfile.organization_id == organization_id
            ),
        )
    except ProgrammingError as exc:
        if not _undefined_table(exc):
            raise
        profile = None
    if profile is None:
        mode = "legacy"
    else:
        mode = (profile.access_mode or "legacy").lower()
        mode = mode if mode in ("legacy", "enforced") else "legacy"
    if isinstance(info, dict):
        info["_access_org"] = organization_id
        info["_access_mode"] = mode
    return mode


def _grant_enabled(db: Session, organization_id: uuid.UUID, module_code: str) -> bool:
    if not hasattr(db, "query"):
        return False
    try:
        row = _read_first(
            db,
            db.query(OrganizationModuleGrant).filter(
                OrganizationModuleGrant.organization_id == organization_id,
                OrganizationModuleGrant.module_code == module_code,
                OrganizationModuleGrant.enabled == True,  # noqa: E712
            ),
        )
    except ProgrammingError as exc:
        if not _undefined_table(exc):
            raise
        return False
    return row is not None


def pgt_explicitly_entitled(db: Session, organization_id: uuid.UUID) -> bool:
    """Same conditions as the PGT route check. Other planned modules stay unentitled."""
    if os.environ.get("PGT_TAXONOMY_ENABLED") != "1":
        return False
    if access_mode_for(db, organization_id) != "enforced":
        return False
    return _grant_enabled(db, organization_id, "pgt_taxonomy")


def financing_register_explicitly_entitled(db: Session, organization_id: uuid.UUID) -> bool:
    """Explicit grant only. Module stays planned and non-reportable; module_is_granted stays false."""
    if os.environ.get("FINANCING_REGISTER_ENABLED") != "1":
        return False
    if access_mode_for(db, organization_id) != "enforced":
        return False
    return _grant_enabled(db, organization_id, "financing_register")


def module_is_granted(
    db: Session,
    organization_id: uuid.UUID,
    module: ModuleSpec,
    *,
    preview_calculation: bool = False,
) -> bool:
    if module.status in ("planned", "deferred"):
        return False
    if module.status == "preview":
        if not preview_calculation:
            return False
        if access_mode_for(db, organization_id) == "legacy":
            return True
        return _grant_enabled(db, organization_id, module.code)
    if module.status != "active":
        return False
    if access_mode_for(db, organization_id) == "legacy":
        return True
    return _grant_enabled(db, organization_id, module.code)


def _require_pgt_taxonomy_access(
    db: Session,
    ctx: OrgContext,
    module: ModuleSpec,
    action: str,
) -> ModuleSpec:
    """Explicit grant only. Legacy mode is never a grant, and the module stays off unless enabled."""
    if os.environ.get("PGT_TAXONOMY_ENABLED") != "1":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Module pgt_taxonomy is not available",
        )
    if access_mode_for(db, ctx.organization_id) != "enforced":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is not entitled to pgt_taxonomy",
        )
    if not role_allows(ctx.role, _action_permissions(db, ctx), action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This membership cannot perform that action",
        )
    if not _grant_enabled(db, ctx.organization_id, module.code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is not entitled to pgt_taxonomy",
        )
    return module


def require_financing_register_access(
    db: Session,
    ctx: OrgContext,
    *,
    action: str = "view",
) -> ModuleSpec:
    """The register is available only in enforced mode with the feature flag.

    Write requires a register grant; read also allows PGT or PCAF financed.
    """
    module = get_module("financing_register")
    if module is None or os.environ.get("FINANCING_REGISTER_ENABLED") != "1":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Module financing_register is not available",
        )
    if access_mode_for(db, ctx.organization_id) != "enforced":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is not entitled to financing_register",
        )
    require_action(db, ctx, action)
    if financing_register_explicitly_entitled(db, ctx.organization_id):
        return module
    if action == "view" and (
        financing_register_can_read_pgt_links(db, ctx) or financing_register_can_read_pcaf_links(db, ctx)
    ):
        return module
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Organization is not entitled to financing_register",
    )


def financing_register_can_read_pcaf_links(db: Session, ctx: OrgContext) -> bool:
    pcaf = get_module("pcaf_financed")
    return pcaf is not None and module_is_granted(db, ctx.organization_id, pcaf)


def financing_register_can_read_pgt_links(db: Session, ctx: OrgContext) -> bool:
    return pgt_explicitly_entitled(db, ctx.organization_id)


def require_financing_identity_access(db: Session, ctx: OrgContext) -> None:
    """Reusing a PCAF key must not probe identities unavailable to the caller."""
    require_action(db, ctx, "view")
    if not (
        financing_register_can_read_pcaf_links(db, ctx) or financing_register_can_read_pgt_links(db, ctx)
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Financing identity access is required")


def can_access_financing_register(db: Session, ctx: OrgContext, action: str) -> bool:
    try:
        require_financing_register_access(db, ctx, action=action)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_403_FORBIDDEN:
            raise
        return False
    return True


def require_module_access(
    db: Session,
    ctx: OrgContext,
    module_code: str,
    *,
    action: str = "view",
) -> ModuleSpec:
    module = get_module(module_code)
    if module is not None and module.code == "pgt_taxonomy":
        return _require_pgt_taxonomy_access(db, ctx, module, action)
    if module is not None and module.code == "financing_register":
        return require_financing_register_access(db, ctx, action=action)
    if module is None or module.status in ("planned", "deferred"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Module {module_code} is not available",
        )
    if module.status not in ("active", "preview"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Module {module_code} is not available",
        )
    if not role_allows(ctx.role, _action_permissions(db, ctx), action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This membership cannot perform that action",
        )
    if not module_is_granted(
        db,
        ctx.organization_id,
        module,
        preview_calculation=module.status == "preview",
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Organization is not entitled to {module_code}",
        )
    return module


def require_any_module_access(
    db: Session,
    ctx: OrgContext,
    module_codes: Iterable[str],
    *,
    action: str = "view",
) -> None:
    if not role_allows(ctx.role, _action_permissions(db, ctx), action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This membership cannot perform that action",
        )
    codes = list(module_codes)
    for code in codes:
        module = get_module(code)
        if module is not None and module_is_granted(db, ctx.organization_id, module):
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Organization is not entitled to this calculator",
    )


def assert_generic_method(method: str, client_emissions_present: bool) -> None:
    spec = get_method(method)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unregistered calculation method: {method}",
        )
    if not spec.generic_write:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This method is saved only by its calculation service",
        )
    if client_emissions_present and spec.reportable:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Client-supplied emissions are not a verified calculator result",
        )


def facility_for_org(db: Session, organization_id: uuid.UUID, facility_id: uuid.UUID) -> Facility:
    row = (
        db.query(Facility)
        .filter(Facility.id == facility_id, Facility.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Facility not found in current organization",
        )
    return row
