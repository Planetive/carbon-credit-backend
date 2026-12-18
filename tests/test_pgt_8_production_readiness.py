"""PGT.8 production-readiness unit checks (isolated; no cloud provisioning)."""

from __future__ import annotations

import io
import uuid
from types import SimpleNamespace

import pytest

from fastapi_app.pgt import document_storage as evidence
from fastapi_app.pgt.exports import _excel_safe_text, _money_cell, build_portfolio_xlsx
from fastapi_app.pgt.classification_service import classification_enabled


def test_excel_formula_injection_neutralised():
    assert _excel_safe_text("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert _excel_safe_text("+1+1") == "'+1+1"
    assert _excel_safe_text("-1+1") == "'-1+1"
    assert _excel_safe_text("@SUM(A1)") == "'@SUM(A1)"
    assert _excel_safe_text("normal label") == "normal label"
    assert _excel_safe_text(12) == 12


def test_excel_high_precision_and_formula_safe_export():
    value, force_text = _money_cell("987654321012345678.91")
    assert force_text is True
    assert value == "987654321012345678.91"
    payload = build_portfolio_xlsx(
        {
            "label": "Local Pilot — Not Reportable",
            "reportable": False,
            "official": False,
            "generated_at": "2026-01-01T00:00:00Z",
            "reporting_boundary": "test",
            "disclaimer": "Local Pilot — Not Reportable",
            "filters": {
                "reporting_year": 2025,
                "currency": "PKR",
                "amount_basis": "outstanding_financing",
                "exclude_synthetic_test_fixtures": True,
            },
            "financing": {
                "total": "987654321012345678.91",
                "assessed": "0.00",
                "unassessed": "987654321012345678.91",
                "coverage_ratio": "0.0000",
            },
            "classification_local_pilot": {"approved_green": "0.00", "approved_amber": "0.00"},
            "financing_reconciliation": {"exclusive_facility_roles": {}, "exclusive_sum": "0.00", "balanced": True},
            "sector_breakdown": [],
            "activity_breakdown": [{"activity_code": "=1+1", "amount": "100.00"}],
            "outstanding_assessments_and_evidence": [],
            "assessment_identifiers": [],
            "data_quality_limitations": {"limitations": ["=HYPERLINK(\"http://evil\")"]},
            "methodology_and_boundary": {"sources_reviewed": [], "boundary": "test"},
        }
    )
    assert payload[:2] == b"PK"
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(payload), data_only=False)
    assert "Activities" in wb.sheetnames
    values = [cell.value for row in wb["Activities"].iter_rows(min_row=5, max_col=2) for cell in row if cell.value]
    assert "'=1+1" in values
    assert any(cell.number_format == "@" for row in wb["Summary"].iter_rows() for cell in row)


def test_s3_storage_selected_when_bucket_configured(monkeypatch):
    monkeypatch.setenv("PGT_EVIDENCE_S3_BUCKET", "private-pgt-evidence")
    monkeypatch.setenv("PGT_EVIDENCE_S3_REGION", "eu-west-1")
    monkeypatch.setenv("PGT_EVIDENCE_S3_SSE", "AES256")
    monkeypatch.delenv("PGT_EVIDENCE_LOCAL_ROOT", raising=False)

    class _FakeClient:
        def __init__(self):
            self.objects = {}

        def upload_fileobj(self, source, bucket, key, ExtraArgs=None):
            self.objects[(bucket, key)] = source.read()
            assert ExtraArgs and ExtraArgs.get("ServerSideEncryption") == "AES256"

        def download_fileobj(self, bucket, key, destination):
            destination.write(self.objects[(bucket, key)])

        def delete_object(self, Bucket, Key):
            self.objects.pop((Bucket, Key), None)

    fake = _FakeClient()

    def _from_env():
        return evidence._S3EvidenceStorage(
            client=fake,
            bucket="private-pgt-evidence",
            prefix="pgt-evidence",
            sse="AES256",
            kms_key_id=None,
        )

    monkeypatch.setattr(evidence._S3EvidenceStorage, "from_env", classmethod(lambda cls: _from_env()))
    storage = evidence.get_storage()
    key = uuid.uuid4()
    storage.put(key, io.BytesIO(b"%PDF-1.4 test"))
    with storage.open(key) as handle:
        assert handle.read().startswith(b"%PDF")
    storage.remove(key)


def test_s3_and_local_mutually_exclusive(monkeypatch):
    monkeypatch.setenv("PGT_EVIDENCE_S3_BUCKET", "bucket")
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", "C:/tmp/evidence")
    with pytest.raises(evidence.EvidenceStorageError, match="not both"):
        evidence.get_storage()


def test_classification_flag_defaults_off(monkeypatch):
    monkeypatch.delenv("PGT_CLASSIFICATION_ENABLED", raising=False)
    assert classification_enabled() is False
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    assert classification_enabled() is True


def test_storage_protocol_includes_s3_adapter():
    assert hasattr(evidence, "EvidenceStorage")
    assert hasattr(evidence, "_S3EvidenceStorage")
    assert "S3-compatible" in evidence.__doc__ or "S3" in evidence.__doc__
