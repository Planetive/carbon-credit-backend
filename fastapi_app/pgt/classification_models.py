"""SQLAlchemy models for PGT.5C local-pilot classification (never reportable/official)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import Boolean, Date, DateTime, ForeignKeyConstraint, Numeric, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class PgtClassificationProposal(Base):
    __tablename__ = "pgt_classification_proposal"
    __table_args__ = (
        UniqueConstraint("id", "organization_id"),
        ForeignKeyConstraint(
            ["assessment_id", "organization_id"],
            ["pgt_assessment.id", "pgt_assessment.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["assessment_activity_id", "organization_id"],
            ["pgt_assessment_activity.id", "pgt_assessment_activity.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["revision_id", "organization_id"],
            ["pgt_revision.id", "pgt_revision.organization_id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    assessment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assessment_activity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    activity_code: Mapped[str] = mapped_column(Text, nullable=False)
    revision_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    methodology_version: Mapped[str] = mapped_column(Text, nullable=False)
    package_version: Mapped[str] = mapped_column(Text, nullable=False)
    engine_version: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_version: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_outcome: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="draft_proposal")
    snapshot: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False)
    evidence_refs: Mapped[Any] = mapped_column(JSONB, nullable=False, default=list)
    prepared_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    submitted_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    lock_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    content_hash: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    reportable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    official: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PgtIndicativeClassification(Base):
    """Unverified questionnaire result. Never submitted, approved, or reportable."""

    __tablename__ = "pgt_classification_indicative"
    __table_args__ = (
        UniqueConstraint("id", "organization_id"),
        ForeignKeyConstraint(
            ["assessment_id", "organization_id"],
            ["pgt_assessment.id", "pgt_assessment.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["assessment_activity_id", "organization_id"],
            ["pgt_assessment_activity.id", "pgt_assessment_activity.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["revision_id", "organization_id"],
            ["pgt_revision.id", "pgt_revision.organization_id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    assessment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assessment_activity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    revision_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    activity_code: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_outcome: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False)
    prepared_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    reportable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    official: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    @property
    def status(self) -> str:
        return "evidence_verification_pending"


class PgtClassificationApproval(Base):
    __tablename__ = "pgt_classification_approval"
    __table_args__ = (
        UniqueConstraint("id", "organization_id"),
        UniqueConstraint("proposal_id"),
        ForeignKeyConstraint(
            ["proposal_id", "organization_id"],
            ["pgt_classification_proposal.id", "pgt_classification_proposal.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["revision_id", "organization_id"],
            ["pgt_revision.id", "pgt_revision.organization_id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    proposal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    revision_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    prepared_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    approved_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    decision_rationale: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_references: Mapped[Any] = mapped_column(JSONB, nullable=False)
    methodology_version: Mapped[str] = mapped_column(Text, nullable=False)
    engine_version: Mapped[str] = mapped_column(Text, nullable=False)
    package_version: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    reportable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    official: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PgtActivityEligibility(Base):
    """Explicit eligibility inputs for local-pilot classification (PGT.5C.1)."""

    __tablename__ = "pgt_activity_eligibility"
    __table_args__ = (
        UniqueConstraint("assessment_activity_id", "organization_id"),
        ForeignKeyConstraint(
            ["assessment_id", "organization_id"],
            ["pgt_assessment.id", "pgt_assessment.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["assessment_activity_id", "organization_id"],
            ["pgt_assessment_activity.id", "pgt_assessment_activity.organization_id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    assessment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assessment_activity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    activity_description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    technology_project_type: Mapped[str] = mapped_column(Text, nullable=False, default="")
    financed_purpose: Mapped[str] = mapped_column(Text, nullable=False, default="")
    applicable_scope: Mapped[str] = mapped_column(Text, nullable=False, default="")
    activity_description_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    technology_matches_card: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    financed_purpose_in_scope: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    applicable_scope_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    evidence_document_ids: Mapped[List[Any]] = mapped_column(JSONB, nullable=False, default=list)
    reviewer_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reviewer_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PgtActivityMeasurement(Base):
    """Quantitative measurement context for local-pilot pilots (e.g. E4). Period alone is insufficient."""

    __tablename__ = "pgt_activity_measurement"
    __table_args__ = (
        UniqueConstraint("assessment_activity_id", "requirement_id", "organization_id"),
        ForeignKeyConstraint(
            ["assessment_id", "organization_id"],
            ["pgt_assessment.id", "pgt_assessment.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["assessment_activity_id", "organization_id"],
            ["pgt_assessment_activity.id", "pgt_assessment_activity.organization_id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    assessment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assessment_activity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    requirement_id: Mapped[str] = mapped_column(Text, nullable=False)
    measured_value: Mapped[Optional[Decimal]] = mapped_column(Numeric(24, 8), nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metric: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    measurement_boundary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reporting_period_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    reporting_period_end: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    reporting_period_matched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    context_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    uses_pcaf_attributed_emissions: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    evidence_document_ids: Mapped[List[Any]] = mapped_column(JSONB, nullable=False, default=list)
    reviewer_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reviewer_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
