"""FastAPI dependencies. Routers depend on this module. It does not depend on routers."""

from __future__ import annotations

from typing import Iterable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ...auth_org import OrgContext
from ...db import get_db
from ...routers.deps import require_org_context
from ..modules.route_modules import module_for_calc_path
from .authorization import require_any_module_access, require_module_access


def _action(request: Request) -> str:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return "view"
    return "calculate"


def require_module(module_code: str):
    def _dependency(
        request: Request,
        ctx: OrgContext = Depends(require_org_context),
        db: Session = Depends(get_db),
    ) -> OrgContext:
        require_module_access(db, ctx, module_code, action=_action(request))
        return ctx

    return _dependency


def require_exact_calc_module():
    """One route, one module. An unknown calculator path is rejected."""

    def _dependency(
        request: Request,
        ctx: OrgContext = Depends(require_org_context),
        db: Session = Depends(get_db),
    ) -> OrgContext:
        module_code = module_for_calc_path(request.url.path)
        if module_code is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This calculation route is not registered to a module",
            )
        require_module_access(db, ctx, module_code, action=_action(request))
        return ctx

    return _dependency


def require_any_module(module_codes: Iterable[str]):
    codes = tuple(module_codes)

    def _dependency(
        request: Request,
        ctx: OrgContext = Depends(require_org_context),
        db: Session = Depends(get_db),
    ) -> OrgContext:
        require_any_module_access(db, ctx, codes, action=_action(request))
        return ctx

    return _dependency
