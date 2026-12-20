"""Explicit confirmation that a legacy exposure and a registered facility are the same financing."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKeyConstraint, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class ExposureFacilityReconciliation(Base):
    __tablename__ = "exposure_facility_reconciliation"
    __table_args__ = (
        UniqueConstraint("organization_id", "exposure_id"),
        ForeignKeyConstraint(
            ["financing_facility_id", "organization_id"],
            ["financing_facility.id", "financing_facility.organization_id"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    exposure_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    financing_facility_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    confirmed_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
