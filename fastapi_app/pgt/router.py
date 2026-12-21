"""Evidence-collection routes for pgt_taxonomy.

Local-pilot classification endpoints are available when PGT_CLASSIFICATION_ENABLED=1.
Outcomes are never reportable or official.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from ..auth_org import OrgContext
from ..db import get_db
from ..portfolio_models import Organization
from ..routers.deps import require_org_context
from ..platform.access.authorization import require_module_access
from . import MODULE_CODE
from . import classification_service, documents, exports, financing, portfolio, reporting, service

router = APIRouter(prefix="/pgt-taxonomy", tags=["pgt-taxonomy"])


def _demo_analytics_allowed(ctx: OrgContext, db: Session) -> bool:
    """Demo-inclusive analytics are limited to active internal Planetive memberships."""
    domain = (ctx.user.email or "").strip().lower().rpartition("@")[2]
    if not ctx.role or domain not in {"planetive.org", "planetive.com"}:
        return False
    return db.query(Organization).filter_by(id=ctx.organization_id, is_active=True).first() is not None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssessmentCreate(StrictModel):
    counterparty_id: uuid.UUID
    financing_instance_id: str = Field(min_length=1, max_length=128)
    reporting_year: int
    period_start: date
    period_end: date
    methodology_version: str
    currency: str = Field(min_length=3, max_length=3)
    amount_basis: str
    financing_snapshot_id: Optional[uuid.UUID] = None


class FinancingPositionUpdate(StrictModel):
    expected_lock_version: int = Field(ge=1)
    financing_snapshot_id: Optional[uuid.UUID]


class ActivityInput(StrictModel):
    activity_code: Optional[str] = None
    entry_route: str
    line_role: str
    allocation_share: Optional[Decimal] = None
    allocation_amount: Optional[Decimal] = None
    objectives: List[str] = Field(default_factory=list)


class ActivitiesCreate(StrictModel):
    expected_lock_version: int
    activities: List[ActivityInput] = Field(min_length=1)


class ResponseWrite(StrictModel):
    expected_lock_version: int
    requirement_id: str = Field(min_length=1)
    answer_type: str
    state: str
    numeric_value: Optional[Decimal] = None
    unit: Optional[str] = None
    boolean_value: Optional[bool] = None
    text_value: Optional[str] = None
    selection_value: Optional[str] = None
    document_ref: Optional[str] = None


class MssFileCreate(StrictModel):
    counterparty_id: uuid.UUID
    methodology_version: str


class MssResponseWrite(StrictModel):
    requirement_id: str = Field(min_length=1)
    answer_type: str
    state: str
    numeric_value: Optional[Decimal] = None
    unit: Optional[str] = None
    boolean_value: Optional[bool] = None
    text_value: Optional[str] = None
    selection_value: Optional[str] = None
    document_ref: Optional[str] = None


class EvidenceCreate(StrictModel):
    counterparty_id: uuid.UUID
    requirement_id: str = Field(min_length=1)
    storage_ref: str
    valid_from: datetime
    valid_until: Optional[datetime] = None
    assessment_activity_id: Optional[uuid.UUID] = None
    mss_file_id: Optional[uuid.UUID] = None
    expected_lock_version: Optional[int] = None


class ApprovalCreate(StrictModel):
    expected_lock_version: int
    decision: str


class ClassificationEvaluate(StrictModel):
    expected_lock_version: Optional[int] = Field(default=None, ge=1)


class ClassificationSubmit(StrictModel):
    expected_lock_version: Optional[int] = Field(default=None, ge=1)


class ActivityEligibilityWrite(StrictModel):
    expected_lock_version: int = Field(ge=1)
    activity_description: str = ""
    technology_project_type: str = ""
    financed_purpose: str = ""
    applicable_scope: str = ""
    activity_description_confirmed: bool = False
    technology_matches_card: bool = False
    financed_purpose_in_scope: bool = False
    applicable_scope_confirmed: bool = False
    evidence_document_ids: List[str] = Field(default_factory=list)
    reviewer_confirmed: bool = False
    reviewer_note: Optional[str] = None


class ActivityMeasurementWrite(StrictModel):
    expected_lock_version: int = Field(ge=1)
    requirement_id: str = Field(min_length=1)
    measured_value: Optional[Decimal] = None
    unit: Optional[str] = None
    metric: Optional[str] = None
    measurement_boundary: Optional[str] = None
    reporting_period_start: Optional[date] = None
    reporting_period_end: Optional[date] = None
    reporting_period_matched: bool = False
    context_confirmed: bool = False
    uses_pcaf_attributed_emissions: bool = False
    evidence_document_ids: List[str] = Field(default_factory=list)
    reviewer_confirmed: bool = False
    reviewer_note: Optional[str] = None


class ClassificationDecide(StrictModel):
    decision: Literal["approved_local_pilot", "returned_for_revision"]
    decision_rationale: str = Field(min_length=1)
    expected_lock_version: Optional[int] = Field(default=None, ge=1)
    evidence_references: List[Any] = Field(default_factory=list)
    # Client-supplied outcomes are ignored by the service.
    proposed_outcome: Optional[str] = None
    reviewed: Optional[bool] = None


def _view(ctx: OrgContext = Depends(require_org_context), db: Session = Depends(get_db)) -> OrgContext:
    require_module_access(db, ctx, MODULE_CODE, action="view")
    return ctx


def _edit(ctx: OrgContext = Depends(require_org_context), db: Session = Depends(get_db)) -> OrgContext:
    require_module_access(db, ctx, MODULE_CODE, action="edit")
    return ctx


def _approve(ctx: OrgContext = Depends(require_org_context), db: Session = Depends(get_db)) -> OrgContext:
    require_module_access(db, ctx, MODULE_CODE, action="approve")
    return ctx


@router.get("/catalogue")
def get_catalogue(_ctx: OrgContext = Depends(_view)):
    return service.catalogue_summary()


@router.get("/catalogue/activities/{activity_code}")
def get_catalogue_activity(activity_code: str, _ctx: OrgContext = Depends(_view)):
    return service.catalogue_activity_reference(activity_code)


@router.get("/mss-requirements")
def get_mss_requirements(_ctx: OrgContext = Depends(_view)):
    return service.mss_requirements()


@router.get("/activities")
def find_activities(
    sector: Optional[str] = None,
    code: Optional[str] = None,
    title: Optional[str] = None,
    _ctx: OrgContext = Depends(_view),
):
    return service.search(sector, code, title)


@router.get("/financing-options")
def read_financing_options(
    counterparty_id: Optional[uuid.UUID] = None,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Trusted facility and PCAF identities for the assessment picker. No amounts are selected."""
    from ..financing_register.service import financing_options_for_pgt

    return financing_options_for_pgt(db, ctx.organization_id, counterparty_id=counterparty_id)


@router.get("/assessments")
def read_assessments(
    counterparty_id: Optional[uuid.UUID] = None,
    sector: Optional[str] = None,
    reporting_year: Optional[int] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    status_name: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_assessments(
        db,
        ctx.organization_id,
        counterparty_id=counterparty_id,
        sector=sector,
        reporting_year=reporting_year,
        period_start=period_start,
        period_end=period_end,
        status_name=status_name,
        limit=limit,
        offset=offset,
    )


@router.get("/portfolio/overview")
def read_portfolio_overview(
    reporting_year: int = Query(...),
    currency: str = Query(min_length=3, max_length=3),
    amount_basis: str = Query(default="outstanding_financing"),
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    exclude_synthetic_walkthrough: bool = Query(default=True),
    exclude_extreme_amounts: bool = Query(default=True),
    classification_view: Literal["indicative", "verified"] = Query(default="verified"),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Local-pilot portfolio analytics. Never reportable or official."""
    if classification_view == "indicative":
        classification_service.require_indicative_classification_enabled()
    allowed = _demo_analytics_allowed(ctx, db)
    if not (exclude_synthetic_walkthrough and exclude_extreme_amounts) and not allowed:
        raise HTTPException(status_code=403, detail="Demo analytics require an active internal membership")
    overview = portfolio.portfolio_overview(
        db,
        ctx.organization_id,
        reporting_year=reporting_year,
        currency=currency.upper(),
        amount_basis=amount_basis,
        period_start=period_start,
        period_end=period_end,
        exclude_synthetic_walkthrough=exclude_synthetic_walkthrough,
        exclude_extreme_amounts=exclude_extreme_amounts,
        classification_view=classification_view,
    )

    return {**overview, "demo_data_available": allowed}


@router.get("/portfolio/report")
def read_portfolio_report(
    reporting_year: int = Query(...),
    currency: str = Query(min_length=3, max_length=3),
    amount_basis: str = Query(default="outstanding_financing"),
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    exclude_synthetic_walkthrough: bool = Query(default=True),
    exclude_extreme_amounts: bool = Query(default=True),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Local-pilot portfolio report payload. Never reportable or official."""
    if not (exclude_synthetic_walkthrough and exclude_extreme_amounts):
        raise HTTPException(status_code=422, detail="Portfolio reports exclude demo records")
    return reporting.portfolio_report(
        db,
        ctx.organization_id,
        reporting_year=reporting_year,
        currency=currency.upper(),
        amount_basis=amount_basis,
        period_start=period_start,
        period_end=period_end,
        exclude_synthetic_walkthrough=exclude_synthetic_walkthrough,
        exclude_extreme_amounts=exclude_extreme_amounts,
    )


@router.get("/portfolio/report/export")
def export_portfolio_report(
    format: Literal["pdf", "xlsx"] = Query(default="pdf"),
    reporting_year: int = Query(...),
    currency: str = Query(min_length=3, max_length=3),
    amount_basis: str = Query(default="outstanding_financing"),
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    exclude_synthetic_walkthrough: bool = Query(default=True),
    exclude_extreme_amounts: bool = Query(default=True),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Export portfolio report as PDF or Excel."""
    if not (exclude_synthetic_walkthrough and exclude_extreme_amounts):
        raise HTTPException(status_code=422, detail="Portfolio reports exclude demo records")
    report = reporting.portfolio_report(
        db,
        ctx.organization_id,
        reporting_year=reporting_year,
        currency=currency.upper(),
        amount_basis=amount_basis,
        period_start=period_start,
        period_end=period_end,
        exclude_synthetic_walkthrough=exclude_synthetic_walkthrough,
        exclude_extreme_amounts=exclude_extreme_amounts,
    )
    if format == "xlsx":
        payload = exports.build_portfolio_xlsx(report)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"pgt-portfolio-{reporting_year}-{currency.upper()}.xlsx"
    else:
        payload = exports.build_portfolio_pdf(report)
        media = "application/pdf"
        filename = f"pgt-portfolio-{reporting_year}-{currency.upper()}.pdf"
    return Response(
        content=payload,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/assessments/{assessment_id}/report")
def read_assessment_report(
    assessment_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Individual assessment report payload."""
    return reporting.assessment_report(db, ctx.organization_id, assessment_id)


@router.get("/assessments/{assessment_id}/report/export")
def export_assessment_report(
    assessment_id: uuid.UUID,
    format: Literal["pdf", "xlsx"] = Query(default="pdf"),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Export individual assessment report as PDF or Excel."""
    report = reporting.assessment_report(db, ctx.organization_id, assessment_id)
    if format == "xlsx":
        payload = exports.build_assessment_xlsx(report)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"pgt-assessment-{assessment_id}.xlsx"
    else:
        payload = exports.build_assessment_pdf(report)
        media = "application/pdf"
        filename = f"pgt-assessment-{assessment_id}.pdf"
    return Response(
        content=payload,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/financing-positions")
def read_financing_positions(
    counterparty_id: uuid.UUID,
    financing_instance_id: str = Query(min_length=1, max_length=128),
    reporting_year: int = Query(ge=1990, le=2200),
    period_start: date = Query(),
    period_end: date = Query(),
    currency: str = Query(pattern=r"^[A-Z]{3}$"),
    amount_basis: str = Query(),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return financing.options(
        db, ctx.organization_id, counterparty_id, financing_instance_id,
        reporting_year, period_start, period_end, currency, amount_basis,
    )


@router.post("/assessments", status_code=201)
def post_assessment(
    body: AssessmentCreate,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.create_assessment(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        body.model_dump(),
        idempotency_key,
    )


@router.get("/assessments/{assessment_id}/revisions")
def read_revisions(
    assessment_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_revisions(db, ctx.organization_id, assessment_id)


@router.get("/assessments/{assessment_id}")
def read_assessment(
    assessment_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.get_assessment(db, ctx.organization_id, assessment_id)


@router.patch("/assessments/{assessment_id}/financing-position")
def patch_financing_position(
    assessment_id: uuid.UUID,
    body: FinancingPositionUpdate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.update_financing_position(
        db, ctx.organization_id, ctx.user.id if ctx.user else None, assessment_id, body.model_dump(),
    )


@router.get("/assessments/{assessment_id}/financing-position/history")
def read_financing_position_history(
    assessment_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_financing_position_history(db, ctx.organization_id, assessment_id)


@router.post("/assessments/{assessment_id}/activities")
def post_activities(
    assessment_id: uuid.UUID,
    body: ActivitiesCreate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.add_activities(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        assessment_id,
        body.model_dump(),
    )


@router.get("/assessments/{assessment_id}/activities/{activity_id}/requirements")
def read_requirements(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.requirement_tree(db, ctx.organization_id, assessment_id, activity_id)


@router.put("/assessments/{assessment_id}/activities/{activity_id}/responses")
def put_response(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: ResponseWrite,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.save_response(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        assessment_id,
        activity_id,
        body.model_dump(),
    )


@router.get("/assessments/{assessment_id}/activities/{activity_id}/responses")
def read_responses(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_responses(db, ctx.organization_id, assessment_id, activity_id)


@router.get("/assessments/{assessment_id}/progress")
def read_progress(
    assessment_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.progress(db, ctx.organization_id, assessment_id)


@router.post("/mss-files", status_code=201)
def post_mss_file(
    body: MssFileCreate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.ensure_mss_file(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        body.counterparty_id,
        body.methodology_version,
    )


@router.put("/mss-files/{mss_file_id}/responses")
def put_mss_response(
    mss_file_id: uuid.UUID,
    body: MssResponseWrite,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.save_mss_response(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        mss_file_id,
        body.model_dump(),
    )


@router.get("/mss-files/{mss_file_id}/responses")
def read_mss_responses(
    mss_file_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_mss_responses(db, ctx.organization_id, mss_file_id)


@router.post("/evidence", status_code=201)
def post_evidence(
    body: EvidenceCreate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.add_evidence(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        body.model_dump(),
    )


@router.get("/evidence")
def read_evidence(
    assessment_activity_id: Optional[uuid.UUID] = Query(default=None),
    mss_file_id: Optional[uuid.UUID] = Query(default=None),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_evidence(
        db,
        ctx.organization_id,
        assessment_activity_id=assessment_activity_id,
        mss_file_id=mss_file_id,
    )


@router.api_route("/revisions/{revision_id}", methods=["PUT", "PATCH", "DELETE"])
def reject_revision_mutation(revision_id: uuid.UUID, request: Request, _ctx: OrgContext = Depends(_edit)):
    del revision_id
    service.reject_history_write("delete" if request.method == "DELETE" else "update")


@router.api_route("/audit-events/{event_id}", methods=["PUT", "PATCH", "DELETE"])
def reject_audit_mutation(event_id: uuid.UUID, request: Request, _ctx: OrgContext = Depends(_edit)):
    del event_id
    service.reject_history_write("delete" if request.method == "DELETE" else "update")


@router.api_route("/approvals/{approval_id}", methods=["PUT", "PATCH", "DELETE"])
def reject_approval_mutation(approval_id: uuid.UUID, request: Request, _ctx: OrgContext = Depends(_edit)):
    del approval_id
    service.reject_history_write("delete" if request.method == "DELETE" else "update")


@router.post("/assessments/{assessment_id}/revisions/{revision_id}/approvals", status_code=201)
def post_approval(
    assessment_id: uuid.UUID,
    revision_id: uuid.UUID,
    body: ApprovalCreate,
    ctx: OrgContext = Depends(_approve),
    db: Session = Depends(get_db),
):
    return service.record_approval(
        db,
        ctx.organization_id,
        ctx.user.id if ctx.user else None,
        assessment_id,
        revision_id,
        body.model_dump(),
    )


class DocumentUpload(StrictModel):
    counterparty_id: uuid.UUID
    category: str = Field(min_length=1, max_length=100)
    issue_date: date | None = None
    expiry_date: date | None = None
    period_start: date | None = None
    period_end: date | None = None
    supersedes_id: uuid.UUID | None = None


class DocumentReview(StrictModel):
    decision: Literal["reviewed", "rejected"]
    note: str | None = Field(default=None, max_length=1000)


class DocumentLinkCreate(StrictModel):
    document_id: uuid.UUID
    assessment_activity_id: uuid.UUID | None = None
    mss_file_id: uuid.UUID | None = None
    requirement_id: str = Field(min_length=1, max_length=512)
    expected_lock_version: int = Field(ge=1)


def _document_actor(ctx: OrgContext) -> uuid.UUID:
    if ctx.user is None:
        raise HTTPException(403, "An authenticated member is required")
    return ctx.user.id


class _UploadTooLarge(MultiPartException):
    pass


async def _limited_upload(request: Request, limit: int):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _UploadTooLarge("Evidence upload exceeds the allowed size")
        yield chunk


@router.get("/documents")
def read_documents(counterparty_id: uuid.UUID, ctx: OrgContext = Depends(_view), db: Session = Depends(get_db)):
    actor = ctx.user.id if ctx.user is not None else None
    return documents.list_documents(db, ctx.organization_id, counterparty_id, actor=actor)


@router.post("/documents", status_code=201)
async def post_document(
    request: Request,
    response: Response,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    # Parse after authentication. Bound multipart overhead as well as payload;
    # the storage validator checks the exact file limit and validates content.
    actor = _document_actor(ctx)
    limit = documents.file_limit() + 64 * 1024
    length = request.headers.get("content-length")
    if length is not None and (not length.isascii() or not length.isdecimal() or len(length) > 16):
        raise HTTPException(400, "Invalid upload length")
    if length is not None and int(length) > limit:
        raise HTTPException(413, "Evidence upload exceeds the allowed size")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "Choose a file using multipart upload")
    try:
        form = await MultiPartParser(
            request.headers, _limited_upload(request, limit), max_files=1, max_fields=7,
        ).parse()
    except _UploadTooLarge as exc:
        raise HTTPException(413, "Evidence upload exceeds the allowed size") from exc
    except (MultiPartException, ValueError) as exc:
        raise HTTPException(422, "Invalid evidence upload form") from exc
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile) or len(form.multi_items()) != len(form):
            raise HTTPException(422, "Choose exactly one file and supply each field once")
        try:
            fields = DocumentUpload.model_validate({key: value for key, value in form.items() if key != "file"})
        except ValidationError as exc:
            raise HTTPException(422, "Enter a borrower, category and valid optional dates") from exc
        item, created = await run_in_threadpool(
            documents.upload, db, ctx.organization_id, actor, file.file, file.filename or "", fields.model_dump(),
        )
        if not created:
            response.status_code = 200
        return item
    finally:
        await form.close()


@router.get("/documents/{document_id}/download")
def download_document(document_id: uuid.UUID, ctx: OrgContext = Depends(_view), db: Session = Depends(get_db)):
    actor = _document_actor(ctx)
    metadata, spool = documents.download(db, ctx.organization_id, document_id, actor=actor)
    filename = quote(metadata["original_filename"], safe="")
    return StreamingResponse(
        iter(lambda: spool.read(128 * 1024), b""),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Content-Length": str(metadata["size_bytes"]),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
        background=BackgroundTask(spool.close),
    )


@router.get("/documents/{document_id}/history")
def read_document_history(document_id: uuid.UUID, ctx: OrgContext = Depends(_view), db: Session = Depends(get_db)):
    return documents.document_history(db, ctx.organization_id, document_id)


@router.post("/documents/{document_id}/scan")
def scan_document(document_id: uuid.UUID, ctx: OrgContext = Depends(_edit), db: Session = Depends(get_db)):
    return documents.retry_scan(db, ctx.organization_id, _document_actor(ctx), document_id)


@router.post("/documents/{document_id}/review")
def review_document(
    document_id: uuid.UUID, body: DocumentReview,
    ctx: OrgContext = Depends(_approve), db: Session = Depends(get_db),
):
    return documents.review(db, ctx.organization_id, _document_actor(ctx), document_id, body.model_dump())


@router.get("/assessments/{assessment_id}/document-links")
def read_document_links(assessment_id: uuid.UUID, ctx: OrgContext = Depends(_view), db: Session = Depends(get_db)):
    return documents.list_links(db, ctx.organization_id, assessment_id)


@router.post("/assessments/{assessment_id}/document-links", status_code=201)
def post_document_link(
    assessment_id: uuid.UUID, body: DocumentLinkCreate,
    ctx: OrgContext = Depends(_edit), db: Session = Depends(get_db),
):
    return documents.link(db, ctx.organization_id, _document_actor(ctx), assessment_id, body.model_dump())


@router.delete("/assessments/{assessment_id}/document-links/{link_id}")
def delete_document_link(
    assessment_id: uuid.UUID, link_id: uuid.UUID, expected_lock_version: int = Query(ge=1),
    ctx: OrgContext = Depends(_edit), db: Session = Depends(get_db),
):
    return documents.unlink(db, ctx.organization_id, _document_actor(ctx), assessment_id, link_id, expected_lock_version)


# --- Local-pilot classification (PGT.5C; gated by PGT_CLASSIFICATION_ENABLED) ---


@router.get("/assessments/{assessment_id}/activities/{activity_id}/eligibility")
def get_activity_eligibility(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return classification_service.get_eligibility(db, ctx.organization_id, assessment_id, activity_id)


@router.put("/assessments/{assessment_id}/activities/{activity_id}/eligibility")
def put_activity_eligibility(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: ActivityEligibilityWrite,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    can_approve = True
    try:
        require_module_access(db, ctx, MODULE_CODE, action="approve")
    except HTTPException:
        can_approve = False
    return classification_service.save_eligibility(
        db,
        ctx.organization_id,
        ctx.user.id,
        assessment_id,
        activity_id,
        body.model_dump(),
        actor_can_approve=can_approve,
    )


@router.get("/assessments/{assessment_id}/activities/{activity_id}/measurement")
def get_activity_measurement(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    requirement_id: str = Query(min_length=1),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return classification_service.get_measurement(
        db, ctx.organization_id, assessment_id, activity_id, requirement_id
    )


@router.put("/assessments/{assessment_id}/activities/{activity_id}/measurement")
def put_activity_measurement(
    assessment_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: ActivityMeasurementWrite,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    can_approve = True
    try:
        require_module_access(db, ctx, MODULE_CODE, action="approve")
    except HTTPException:
        can_approve = False
    return classification_service.save_measurement(
        db,
        ctx.organization_id,
        ctx.user.id,
        assessment_id,
        activity_id,
        body.model_dump(),
        actor_can_approve=can_approve,
    )


@router.post(
    "/assessments/{assessment_id}/revisions/{revision_id}/activities/{activity_id}/classification/evaluate",
    status_code=201,
)
def post_classification_evaluate(
    assessment_id: uuid.UUID,
    revision_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: ClassificationEvaluate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return classification_service.evaluate_revision(
        db,
        ctx.organization_id,
        ctx.user.id,
        assessment_id,
        revision_id,
        activity_id,
        expected_lock_version=body.expected_lock_version,
    )


@router.post(
    "/assessments/{assessment_id}/revisions/{revision_id}/activities/{activity_id}/classification/indicative",
    status_code=201,
)
def post_classification_indicative(
    assessment_id: uuid.UUID,
    revision_id: uuid.UUID,
    activity_id: uuid.UUID,
    body: ClassificationEvaluate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return classification_service.evaluate_indicative_revision(
        db, ctx.organization_id, ctx.user.id, assessment_id, revision_id, activity_id,
        expected_lock_version=body.expected_lock_version,
    )


@router.get("/assessments/{assessment_id}/classification/indicative")
def get_classification_indicative_history(
    assessment_id: uuid.UUID,
    activity_id: Optional[uuid.UUID] = Query(default=None),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return classification_service.get_indicative_history(
        db, ctx.organization_id, assessment_id, activity_id=activity_id
    )


@router.get("/assessments/{assessment_id}/classification/proposals/{proposal_id}")
def get_classification_proposal(
    assessment_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return classification_service.get_proposal(db, ctx.organization_id, assessment_id, proposal_id)


@router.get("/assessments/{assessment_id}/classification/history")
def get_classification_history(
    assessment_id: uuid.UUID,
    activity_id: Optional[uuid.UUID] = Query(default=None),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return classification_service.list_history(
        db, ctx.organization_id, assessment_id, activity_id=activity_id
    )


@router.post("/assessments/{assessment_id}/classification/proposals/{proposal_id}/submit")
def post_classification_submit(
    assessment_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: ClassificationSubmit,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return classification_service.submit_for_review(
        db,
        ctx.organization_id,
        ctx.user.id,
        assessment_id,
        proposal_id,
        expected_lock_version=body.expected_lock_version,
    )


@router.post("/assessments/{assessment_id}/classification/proposals/{proposal_id}/decide")
def post_classification_decide(
    assessment_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: ClassificationDecide,
    ctx: OrgContext = Depends(_approve),
    db: Session = Depends(get_db),
):
    return classification_service.decide_proposal(
        db,
        ctx.organization_id,
        ctx.user.id,
        assessment_id,
        proposal_id,
        body.model_dump(),
    )
