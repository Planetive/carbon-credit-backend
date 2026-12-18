"""Workspace capability projection. Entitlement does not change reportable flags."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from ..modules.registry import MODULES
from ..schemas import IndustryOut, MethodCapability, ModuleCapability, WorkspaceCapabilities
from ..tenancy.models import OrganizationIndustry, OrganizationModuleGrant, OrganizationProfile
from .authorization import (
    access_mode_for,
    financing_register_explicitly_entitled,
    module_is_granted,
    pgt_explicitly_entitled,
)


def workspace_capabilities(db: Session, organization_id: uuid.UUID) -> WorkspaceCapabilities:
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
    grants = (
        db.query(OrganizationModuleGrant)
        .filter(OrganizationModuleGrant.organization_id == organization_id)
        .all()
    )
    granted = {row.module_code: bool(row.enabled) for row in grants}
    modules = []
    for spec in sorted(MODULES.values(), key=lambda item: item.code):
        if spec.code == "pgt_taxonomy":
            entitled = pgt_explicitly_entitled(db, organization_id)
            callable_now = False
            reporting_eligible = False
        elif spec.code == "financing_register":
            entitled = financing_register_explicitly_entitled(db, organization_id)
            callable_now = False
            reporting_eligible = False
        else:
            entitled = module_is_granted(db, organization_id, spec)
            callable_now = entitled
            reporting_eligible = bool(entitled and spec.reporting_eligible)
        modules.append(
            ModuleCapability(
                code=spec.code,
                name=spec.name,
                description=spec.description,
                status=spec.status,
                industries=list(spec.industries),
                activities=list(spec.activities),
                methods=[
                    MethodCapability(
                        method_id=method.method_id,
                        reportable=method.reportable,
                        generic_write=method.generic_write,
                    )
                    for method in spec.methods
                ],
                permissions=list(spec.permissions),
                dependencies=list(spec.dependencies),
                entitled=entitled,
                callable=callable_now,
                reporting_eligible=reporting_eligible,
                grant_present=bool(granted.get(spec.code)),
            )
        )
    return WorkspaceCapabilities(
        organization_id=organization_id,
        access_mode=access_mode_for(db, organization_id),
        customer_type=None if profile is None else profile.customer_type,
        countries=[] if profile is None else list(profile.countries or []),
        configuration={} if profile is None else dict(profile.configuration or {}),
        industries=[
            IndustryOut(industry_code=row.industry_code, is_primary=bool(row.is_primary))
            for row in sorted(industries, key=lambda row: row.industry_code)
        ],
        modules=modules,
    )
