"""Private PGT evidence document metadata and assessment-scoped links."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Integer, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class PgtDocument(Base):
    __tablename__ = "pgt_document"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    original_filename: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(Text)
    storage_key: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    category: Mapped[str] = mapped_column(Text)
    issue_date: Mapped[date | None] = mapped_column(Date)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    scan_status: Mapped[str] = mapped_column(Text, server_default=text("'unscanned'"))
    review_status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class PgtDocumentLink(Base):
    __tablename__ = "pgt_document_link"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    assessment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    assessment_activity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    mss_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # 0038 derives the internal methodology FK key from the assessment on insert.
    requirement_id: Mapped[str] = mapped_column(Text)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    linked_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    unlinked_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    unlinked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
