"""Typed workspace contracts. No calculation inputs."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class MethodCapability(BaseModel):
    method_id: str
    reportable: bool
    generic_write: bool


class ModuleCapability(BaseModel):
    code: str
    name: str
    description: str
    status: str
    industries: List[str]
    activities: List[str]
    methods: List[MethodCapability]
    permissions: List[str]
    dependencies: List[str]
    entitled: bool
    callable: bool
    reporting_eligible: bool
    grant_present: bool


class IndustryOut(BaseModel):
    industry_code: str
    is_primary: bool


class WorkspaceCapabilities(BaseModel):
    organization_id: uuid.UUID
    access_mode: str
    customer_type: Optional[str] = None
    countries: List[Any] = Field(default_factory=list)
    configuration: Dict[str, Any] = Field(default_factory=dict)
    industries: List[IndustryOut]
    modules: List[ModuleCapability]


class OrganizationProfileWrite(BaseModel):
    customer_type: str
    countries: List[str] = Field(default_factory=list)
    configuration: Dict[str, Any] = Field(default_factory=dict)


class OrganizationProfileOut(BaseModel):
    organization_id: uuid.UUID
    customer_type: Optional[str] = None
    access_mode: str
    countries: List[Any] = Field(default_factory=list)
    configuration: Dict[str, Any] = Field(default_factory=dict)
    industries: List[IndustryOut]


class IndustryAssignment(BaseModel):
    industry_code: str
    is_primary: bool = False


class IndustryReplace(BaseModel):
    industries: List[IndustryAssignment]


class FacilityCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    country_code: Optional[str] = Field(default=None, max_length=8)
    status: str = "active"


class FacilityUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    country_code: Optional[str] = None
    status: Optional[str] = None


class AccessModeWrite(BaseModel):
    access_mode: str
    customer_type: Optional[str] = None
    review_note: str = Field(min_length=8, max_length=500)
    actor: Optional[str] = None


class ModuleGrantWrite(BaseModel):
    enabled: bool = True
    review_note: str = Field(min_length=8, max_length=500)
    actor: Optional[str] = None


class ModuleGrantOut(BaseModel):
    organization_id: uuid.UUID
    module_code: str
    enabled: bool
    review_note: str


class MethodAvailability(BaseModel):
    module_code: str
    method_id: str
    reportable: bool
    generic_write: bool
    available: bool


class RecommendationItem(BaseModel):
    module_code: str
    name: str
    status: str
    recommended: bool
    uncertain: bool
    authorized: bool
    callable: bool
    reporting_eligible: bool
    availability_label: str
    reason: str
    methods: List[MethodCapability]


class WorkspaceRecommendation(BaseModel):
    recommended: List[RecommendationItem]
    authorized: List[RecommendationItem]
    available_methods: List[MethodAvailability]
    reportable_methods: List[MethodAvailability]
    unsupported: List[RecommendationItem]


class QuestionOption(BaseModel):
    value: str
    label: str


class QuestionOut(BaseModel):
    code: str
    prompt: str
    kind: str
    options: List[QuestionOption] = Field(default_factory=list)


class OnboardingSectionOut(BaseModel):
    code: str
    title: str
    complete: bool
    questions: List[QuestionOut]


class OnboardingWrite(BaseModel):
    answers: Dict[str, Any]
    confirm_legal_name: bool = False


class OnboardingOut(BaseModel):
    status: str
    resume_section: Optional[str] = None
    answers: Dict[str, Any]
    sections: List[OnboardingSectionOut]
    recommendations: WorkspaceRecommendation


class IndustryCatalogOut(BaseModel):
    code: str
    label: str


class FacilityOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    country_code: Optional[str] = None
    status: str

    model_config = {"from_attributes": True}
