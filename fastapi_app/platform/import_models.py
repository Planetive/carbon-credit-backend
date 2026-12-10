"""Workbook import provenance. Migration 0032."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, LargeBinary, Numeric, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from ..db import Base


class IndustrialImportFile(Base):
    __tablename__ = "industrial_import_files"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    content_sha256 = Column(Text, nullable=False)
    original_filename = Column(Text, nullable=False)
    byte_size = Column(Integer, nullable=False)
    content = Column(LargeBinary, nullable=False)
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialImportMapping(Base):
    __tablename__ = "industrial_import_mappings"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    name = Column(Text, nullable=False)
    version = Column(Integer, nullable=False)
    record_type = Column(Text, nullable=False)
    definition = Column(JSONB, nullable=False)
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialImportBatch(Base):
    __tablename__ = "industrial_import_batches"
    __table_args__ = (
        ForeignKeyConstraint(["facility_id", "organization_id"], ["facilities.id", "facilities.organization_id"]),
        ForeignKeyConstraint(["file_id", "organization_id"], ["industrial_import_files.id", "industrial_import_files.organization_id"]),
        ForeignKeyConstraint(["mapping_id", "organization_id"], ["industrial_import_mappings.id", "industrial_import_mappings.organization_id"]),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    facility_id = Column(UUID(as_uuid=True), nullable=False)
    file_id = Column(UUID(as_uuid=True), nullable=False)
    mapping_id = Column(UUID(as_uuid=True), nullable=False)
    status = Column(Text, nullable=False, server_default=text("'committed'"))
    created_count = Column(Integer, nullable=False)
    skipped_count = Column(Integer, nullable=False)
    revision_count = Column(Integer, nullable=False)
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialSourceValue(Base):
    __tablename__ = "industrial_source_values"
    __table_args__ = (
        ForeignKeyConstraint(["facility_id", "organization_id"], ["facilities.id", "facilities.organization_id"]),
        ForeignKeyConstraint(["file_id", "organization_id"], ["industrial_import_files.id", "industrial_import_files.organization_id"]),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    facility_id = Column(UUID(as_uuid=True), nullable=False)
    mapping_name = Column(Text, nullable=False)
    mapping_version = Column(Integer, nullable=False)
    record_type = Column(Text, nullable=False)
    sheet_name = Column(Text, nullable=False)
    cell_ref = Column(Text, nullable=False)
    row_key = Column(Text, nullable=False)
    row_number = Column(Integer, nullable=False)
    field_key = Column(Text, nullable=False)
    original_text = Column(Text)
    formula_text = Column(Text)
    cached_text = Column(Text)
    parsed_state = Column(Text, nullable=False)
    parsed_quantity = Column(Numeric)
    parsed_unit = Column(Text)
    file_id = Column(UUID(as_uuid=True), nullable=False)
    record_kind = Column(Text)
    record_id = Column(UUID(as_uuid=True))
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialImportRevision(Base):
    __tablename__ = "industrial_import_revisions"
    __table_args__ = (
        ForeignKeyConstraint(["source_value_id", "organization_id"], ["industrial_source_values.id", "industrial_source_values.organization_id"]),
        ForeignKeyConstraint(["file_id", "organization_id"], ["industrial_import_files.id", "industrial_import_files.organization_id"]),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    source_value_id = Column(UUID(as_uuid=True), nullable=False)
    file_id = Column(UUID(as_uuid=True), nullable=False)
    previous_text = Column(Text)
    proposed_text = Column(Text)
    previous_state = Column(Text, nullable=False)
    proposed_state = Column(Text, nullable=False)
    previous_quantity = Column(Numeric)
    proposed_quantity = Column(Numeric)
    previous_unit = Column(Text)
    proposed_unit = Column(Text)
    effect = Column(Text, nullable=False, default="replace", server_default=text("'replace'"))
    status = Column(Text, nullable=False)
    reason = Column(Text)
    created_by = Column(UUID(as_uuid=True))
    reviewer_id = Column(UUID(as_uuid=True))
    reviewed_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
