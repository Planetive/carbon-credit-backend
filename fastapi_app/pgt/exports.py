"""PGT.7 PDF and Excel exports — Local Pilot — Not Reportable."""

from __future__ import annotations

import io
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Tuple  # Tuple used by _money_cell

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


BRAND_GREEN = colors.Color(29 / 255, 158 / 255, 117 / 255)
BRAND_INK = colors.Color(16 / 255, 34 / 255, 28 / 255)
BRAND_MUTED = colors.Color(100 / 255, 116 / 255, 139 / 255)
HEADER_FILL = PatternFill("solid", fgColor="1D9E75")
HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri")
MONEY_FONT = Font(name="Consolas")
TITLE_FONT = Font(name="Calibri", bold=True, size=14, color="10221C")
WARN_FILL = PatternFill("solid", fgColor="FFF7ED")


def _significant_digit_count(text: str) -> int:
    digits = text.replace(".", "").replace("-", "").lstrip("0")
    return len(digits) if digits else 1


def _money_cell(value: Any) -> Tuple[Any, bool]:
    """Return (cell_value, force_text).

    Excel IEEE numeric precision is ~15 significant digits. Values beyond that
    are written as exact decimal text with text number format.
    """
    if value is None or value == "":
        return None, False
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return _excel_safe_text(str(value)), True
    text = format(amount, "f")
    if _significant_digit_count(text) > 15:
        return text, True
    return amount, False


def _excel_safe_text(value: Any) -> Any:
    """Neutralise spreadsheet formula injection on free-text cells.

    Prefixes values that would be interpreted as formulas when opened in Excel
    or compatible spreadsheet tools. Numeric money cells are handled separately.
    """
    if not isinstance(value, str) or not value:
        return value
    if value[0] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return "'" + value
    return value


def _rows_to_sheet(ws, title: str, headers: List[str], rows: Iterable[Iterable[Any]], *, money_cols: Optional[set] = None):
    money_cols = money_cols or set()
    ws["A1"] = title
    ws["A1"].font = TITLE_FONT
    ws["A2"] = "Local Pilot — Not Reportable"
    ws["A2"].font = Font(name="Calibri", bold=True, color="C2410C")
    for idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=idx, value=header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for r_idx, row in enumerate(rows, start=5):
        for c_idx, value in enumerate(row, start=1):
            force_text = False
            if c_idx in money_cols:
                value, force_text = _money_cell(value)
            else:
                value = _excel_safe_text(value)
            cell = ws.cell(row=r_idx, column=c_idx, value=value)
            if c_idx in money_cols:
                cell.font = MONEY_FONT
                if force_text or isinstance(value, str):
                    cell.number_format = "@"
                elif isinstance(value, Decimal):
                    cell.number_format = "#,##0.00"
    ws.freeze_panes = "A5"
    for col in ws.columns:
        width = min(48, max(12, max(len(str(cell.value or "")) for cell in col) + 2))
        ws.column_dimensions[col[0].column_letter].width = width


def build_assessment_xlsx(report: Dict[str, Any]) -> bytes:
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    financing = report["borrower_and_financing"]
    _rows_to_sheet(
        summary,
        "Individual assessment report — Rethink Carbon",
        ["Field", "Value"],
        [
            ("Assessment ID", financing["assessment_id"]),
            ("Counterparty ID", financing["counterparty_id"]),
            ("Financing instance", financing["financing_instance_id"]),
            ("Reporting year", financing["reporting_year"]),
            ("Currency", financing["currency"]),
            ("Amount basis", financing["amount_basis"]),
            ("Assessment workflow status", financing["status"]),
            (
                "Classification status",
                ((report.get("classification") or {}).get("summary") or {}).get("status"),
            ),
            (
                "Classification outcome",
                ((report.get("classification") or {}).get("summary") or {}).get("proposed_outcome"),
            ),
            ("Label", report["label"]),
            ("Reportable", report["reportable"]),
            ("Official", report["official"]),
            ("Methodology version", (report.get("versions") or {}).get("methodology_version")),
            ("Engine versions", ", ".join((report.get("versions") or {}).get("engine_versions") or [])),
            ("Package versions", ", ".join((report.get("versions") or {}).get("package_versions") or [])),
            ("Generated at", report.get("generated_at")),
            ("Reporting boundary", report.get("reporting_boundary")),
        ],
    )

    activities = wb.create_sheet("Activities")
    act_rows = []
    for activity in report.get("economic_activities") or []:
        act_rows.append(
            (
                activity["activity_id"],
                activity["activity_code"],
                activity.get("sector"),
                activity.get("line_role"),
                activity.get("allocation_share"),
                activity.get("allocation_amount"),
                ", ".join(activity.get("objectives") or []),
                activity.get("in_classification_allowlist"),
            )
        )
    _rows_to_sheet(
        activities,
        "Economic activities and allocations",
        [
            "Activity ID",
            "Code",
            "Sector",
            "Line role",
            "Allocation share",
            "Allocation amount",
            "Objectives",
            "In allowlist",
        ],
        act_rows,
        money_cols={6},
    )

    eligibility = wb.create_sheet("Eligibility")
    elig_rows = []
    for activity in report.get("economic_activities") or []:
        elig = activity.get("eligibility") or {}
        elig_rows.append(
            (
                activity["activity_code"],
                elig.get("activity_description"),
                elig.get("technology_project_type"),
                elig.get("financed_purpose"),
                elig.get("applicable_scope"),
                elig.get("reviewer_confirmed"),
            )
        )
    _rows_to_sheet(
        eligibility,
        "Activity eligibility",
        ["Code", "Description", "Technology", "Purpose", "Scope", "Reviewer confirmed"],
        elig_rows,
    )

    screening = wb.create_sheet("Screening_DNSH")
    screen_rows = []
    for activity in report.get("economic_activities") or []:
        for layer, items in (
            ("technical_screening", activity.get("technical_screening") or []),
            ("generic_dnsh", activity.get("generic_dnsh") or []),
            ("specific_dnsh", activity.get("specific_dnsh") or []),
        ):
            for item in items:
                screen_rows.append(
                    (
                        activity["activity_code"],
                        layer,
                        item.get("requirement_id"),
                        item.get("state"),
                        item.get("numeric_value"),
                        item.get("unit"),
                        item.get("boolean_value"),
                    )
                )
    _rows_to_sheet(
        screening,
        "Green/Amber technical screening and DNSH",
        ["Code", "Layer", "Requirement", "State", "Numeric", "Unit", "Boolean"],
        screen_rows,
        money_cols={5},
    )

    mss = wb.create_sheet("MSS")
    _rows_to_sheet(
        mss,
        "Minimum Social Safeguards",
        ["Requirement", "State", "Answer type", "Boolean", "Text"],
        [
            (
                row.get("requirement_id"),
                row.get("state"),
                row.get("answer_type"),
                row.get("boolean_value"),
                row.get("text_value"),
            )
            for row in report.get("minimum_social_safeguards") or []
        ],
    )

    measurements = wb.create_sheet("Measurements")
    meas_rows = []
    for activity in report.get("economic_activities") or []:
        for row in activity.get("measurements") or []:
            meas_rows.append(
                (
                    activity["activity_code"],
                    row.get("requirement_id"),
                    row.get("measured_value"),
                    row.get("unit"),
                    row.get("metric"),
                    row.get("measurement_boundary"),
                    row.get("reporting_period_start"),
                    row.get("reporting_period_end"),
                    row.get("reviewer_confirmed"),
                )
            )
    _rows_to_sheet(
        measurements,
        "Quantitative calculations and measurement context",
        [
            "Code",
            "Requirement",
            "Measured value",
            "Unit",
            "Metric",
            "Boundary",
            "Period start",
            "Period end",
            "Reviewer confirmed",
        ],
        meas_rows,
        money_cols={3},
    )

    history = wb.create_sheet("Classification")
    _rows_to_sheet(
        history,
        "Proposed classification and approval history — Local Pilot — Not Reportable",
        ["Proposal ID", "Activity", "Status", "Outcome", "Engine", "Package", "Reportable", "Official"],
        [
            (
                item.get("id"),
                item.get("activity_code") or item.get("assessment_activity_id"),
                item.get("status"),
                item.get("proposed_outcome"),
                item.get("engine_version"),
                item.get("package_version"),
                item.get("reportable"),
                item.get("official"),
            )
            for item in report.get("proposed_classification_and_approvals") or []
        ],
    )

    evidence = wb.create_sheet("Evidence")
    evidence_rows = [
        (
            row.get("document_id"),
            row.get("filename"),
            row.get("category"),
            row.get("requirement_id"),
            row.get("review_status"),
            row.get("scan_status"),
            row.get("validity"),
            row.get("expiry_date"),
        )
        for row in report.get("evidence_register") or []
    ]
    context_refs = report.get("context_evidence_references") or []
    if not evidence_rows and context_refs:
        evidence_rows = [
            (
                "—",
                "Classification used context evidence references; no PgtDocumentLink rows",
                "context_reference",
                "—",
                "—",
                "—",
                "—",
                "—",
            )
        ]
    elif not evidence_rows:
        evidence_rows = [("—", "No linked evidence", "—", "—", "—", "—", "—", "—")]
    _rows_to_sheet(
        evidence,
        "Evidence register (metadata only — content confidential)",
        [
            "Document ID",
            "Filename",
            "Category",
            "Requirement",
            "Review",
            "Scan",
            "Validity",
            "Expiry",
        ],
        evidence_rows,
    )
    if not (report.get("evidence_register") or []) and context_refs:
        context_sheet = wb.create_sheet("Context_Evidence")
        _rows_to_sheet(
            context_sheet,
            "Context evidence references (no PgtDocumentLink rows)",
            ["Source", "Activity", "Proposal", "Reference"],
            [
                (
                    row.get("source"),
                    row.get("activity_code"),
                    row.get("proposal_id"),
                    (
                        ", ".join(f"{k}={v}" for k, v in list(row.get("reference").items())[:6])
                        if isinstance(row.get("reference"), dict)
                        else row.get("reference")
                    ),
                )
                for row in context_refs
            ],
        )

    notes = wb.create_sheet("Methodology")
    _rows_to_sheet(
        notes,
        "Methodology notes and limitations",
        ["Note"],
        [(item,) for item in report.get("methodology_limitations") or []]
        + [(ref,) for ref in report.get("source_references") or []]
        + [(report.get("disclaimer"),)],
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_portfolio_xlsx(report: Dict[str, Any]) -> bytes:
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    financing = report.get("financing") or {}
    filters = report.get("filters") or {}
    pilot = report.get("classification_local_pilot") or {}
    _rows_to_sheet(
        summary,
        "Portfolio report — Rethink Carbon",
        ["Field", "Value"],
        [
            ("Reporting year", filters.get("reporting_year")),
            ("Currency", filters.get("currency")),
            ("Amount basis", filters.get("amount_basis")),
            ("Exclude synthetic walkthrough", filters.get("exclude_synthetic_walkthrough")),
            ("Exclude synthetic/test fixtures", filters.get("exclude_synthetic_test_fixtures", filters.get("exclude_extreme_amounts"))),
            ("Total financing", financing.get("total")),
            ("Assessed", financing.get("assessed")),
            ("Unassessed", financing.get("unassessed")),
            ("Coverage ratio (internal)", financing.get("coverage_ratio")),
            ("Approved Green (pilot)", pilot.get("approved_green")),
            ("Approved Amber (pilot)", pilot.get("approved_amber")),
            ("Label", report.get("label")),
            ("Reportable", report.get("reportable")),
            ("Official", report.get("official")),
            ("Generated at", report.get("generated_at")),
            ("Reporting boundary", report.get("reporting_boundary")),
        ],
        money_cols={2},
    )
    # Force money formatting for known amount rows; high-precision values stay text.
    for row_idx in (7, 8, 9, 11, 12):
        cell = summary.cell(row=row_idx, column=2)
        value, force_text = _money_cell(cell.value)
        cell.value = value
        cell.font = MONEY_FONT
        cell.number_format = "@" if force_text or isinstance(value, str) else "#,##0.00"

    recon = wb.create_sheet("Reconciliation")
    roles = ((report.get("financing_reconciliation") or {}).get("exclusive_facility_roles") or {})
    _rows_to_sheet(
        recon,
        "Financing reconciliation — exclusive facility roles",
        ["Role", "Amount"],
        [(key, value) for key, value in roles.items()]
        + [
            ("exclusive_sum", (report.get("financing_reconciliation") or {}).get("exclusive_sum")),
            ("balanced", (report.get("financing_reconciliation") or {}).get("balanced")),
        ],
        money_cols={2},
    )

    classification = wb.create_sheet("Classification")
    _rows_to_sheet(
        classification,
        "Local-pilot classification breakdown — Not Reportable",
        ["Bucket", "Amount"],
        [
            (key, pilot.get(key))
            for key in (
                "approved_green",
                "approved_amber",
                "package_reassessment_required",
                "not_aligned",
                "undetermined",
                "unsupported",
                "methodology_blocked",
                "pending_review",
                "unclassified",
                "stale_current",
                "evidence_blocked",
                "allocation_conflict",
                "unallocated",
                "eligible",
            )
        ],
        money_cols={2},
    )

    sectors = wb.create_sheet("Sectors")
    _rows_to_sheet(
        sectors,
        "Sector breakdown",
        ["Sector", "Amount"],
        [(row.get("sector"), row.get("amount")) for row in report.get("sector_breakdown") or []],
        money_cols={2},
    )

    activities = wb.create_sheet("Activities")
    _rows_to_sheet(
        activities,
        "Activity breakdown",
        ["Activity code", "Amount"],
        [(row.get("activity_code"), row.get("amount")) for row in report.get("activity_breakdown") or []],
        money_cols={2},
    )

    outstanding = wb.create_sheet("Outstanding")
    _rows_to_sheet(
        outstanding,
        "Outstanding assessments and evidence",
        ["Assessment ID", "Activity", "Status", "Outcome", "Reason"],
        [
            (
                row.get("assessment_id"),
                row.get("activity_code"),
                row.get("status"),
                row.get("proposed_outcome"),
                row.get("reason"),
            )
            for row in report.get("outstanding_assessments_and_evidence") or []
        ],
    )

    ids = wb.create_sheet("Assessment_IDs")
    _rows_to_sheet(
        ids,
        "Traceable assessment identifiers",
        ["Assessment ID"],
        [(item,) for item in report.get("assessment_identifiers") or []],
    )

    notes = wb.create_sheet("Methodology")
    limitations = ((report.get("data_quality_limitations") or {}).get("limitations") or [])
    sources = ((report.get("methodology_and_boundary") or {}).get("sources_reviewed") or [])
    _rows_to_sheet(
        notes,
        "Methodology notes and reporting boundary",
        ["Note"],
        [(item,) for item in limitations]
        + [(item,) for item in sources]
        + [((report.get("methodology_and_boundary") or {}).get("boundary"),)]
        + [(report.get("disclaimer"),)],
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pdf_styles():
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="BrandTitle",
            parent=styles["Heading1"],
            textColor=BRAND_INK,
            fontSize=16,
            spaceAfter=4,
        )
    )
    styles.add(
        ParagraphStyle(
            name="PilotBanner",
            parent=styles["Normal"],
            textColor=colors.Color(194 / 255, 65 / 255, 12 / 255),
            fontSize=10,
            leading=13,
            spaceAfter=8,
            fontName="Helvetica-Bold",
        )
    )
    styles.add(
        ParagraphStyle(
            name="BodyMuted",
            parent=styles["Normal"],
            textColor=BRAND_MUTED,
            fontSize=9,
            leading=12,
            spaceAfter=6,
        )
    )
    styles.add(
        ParagraphStyle(
            name="SectionHead",
            parent=styles["Heading2"],
            textColor=BRAND_INK,
            fontSize=12,
            spaceBefore=10,
            spaceAfter=4,
        )
    )
    return styles


def _table(data: List[List[Any]], col_widths: Optional[List[float]] = None) -> Table:
    table = Table(data, colWidths=col_widths, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), BRAND_GREEN),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("TEXTCOLOR", (0, 1), (-1, -1), BRAND_INK),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.Color(0.85, 0.9, 0.88)),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return table


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(BRAND_GREEN)
    canvas.setLineWidth(0.6)
    canvas.line(18 * mm, 14 * mm, A4[0] - 18 * mm, 14 * mm)
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(BRAND_MUTED)
    canvas.drawString(18 * mm, 8 * mm, "Rethink Carbon · Local Pilot — Not Reportable")
    canvas.drawRightString(A4[0] - 18 * mm, 8 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _build_pdf(story_builder) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title="PGT Local Pilot Report",
        author="Rethink Carbon",
    )
    styles = _pdf_styles()
    story = story_builder(styles)
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


def build_assessment_pdf(report: Dict[str, Any]) -> bytes:
    financing = report["borrower_and_financing"]
    classification = report.get("classification") or {}
    classification_summary = classification.get("summary") or {}
    class_status = classification_summary.get("status")
    class_outcome = classification_summary.get("proposed_outcome")
    if class_status or class_outcome:
        classification_row_value = (
            f"{class_status or '—'} · {class_outcome or '—'}"
            + (
                f" ({classification_summary.get('activity_code')})"
                if classification_summary.get("activity_code")
                else ""
            )
        )
    else:
        classification_row_value = "None"

    def build(styles):
        story = [
            Paragraph("Rethink Carbon", styles["BrandTitle"]),
            Paragraph("Individual assessment report · Local Pilot — Not Reportable", styles["PilotBanner"]),
            Paragraph(report.get("reporting_boundary") or "", styles["BodyMuted"]),
            Paragraph("Borrower and financing", styles["SectionHead"]),
            _table(
                [
                    ["Field", "Value"],
                    ["Assessment ID", financing["assessment_id"]],
                    ["Counterparty", financing["counterparty_id"]],
                    ["Financing instance", financing["financing_instance_id"]],
                    [
                        "Reporting year / Assessment period",
                        f"{financing['reporting_year']} · {financing['period_start']} → {financing['period_end']}",
                    ],
                    ["Currency / basis", f"{financing['currency']} · {financing['amount_basis']}"],
                    ["Assessment workflow status", financing["status"]],
                    ["Classification status / outcome", classification_row_value],
                ],
                col_widths=[55 * mm, 115 * mm],
            ),
            Spacer(1, 6),
            Paragraph("Economic activities and allocations", styles["SectionHead"]),
        ]
        act_data = [["Code", "Sector", "Role", "Share", "Amount", "Objectives"]]
        for activity in report.get("economic_activities") or []:
            act_data.append(
                [
                    activity.get("activity_code"),
                    activity.get("sector") or "—",
                    activity.get("line_role") or "—",
                    activity.get("allocation_share") or "—",
                    activity.get("allocation_amount") or "—",
                    ", ".join(activity.get("objectives") or []) or "—",
                ]
            )
        story.append(_table(act_data))
        story.append(Paragraph("Activity eligibility", styles["SectionHead"]))
        elig_data = [["Code", "Description", "Technology", "Reviewer"]]
        for activity in report.get("economic_activities") or []:
            elig = activity.get("eligibility") or {}
            elig_data.append(
                [
                    activity.get("activity_code"),
                    (elig.get("activity_description") or "—")[:80],
                    (elig.get("technology_project_type") or "—")[:40],
                    "Yes" if elig.get("reviewer_confirmed") else "No",
                ]
            )
        story.append(_table(elig_data))

        story.append(Paragraph("Technical screening / DNSH (summary)", styles["SectionHead"]))
        screen_data = [["Code", "Layer", "Requirement", "State"]]
        for activity in report.get("economic_activities") or []:
            for layer, items in (
                ("screening", activity.get("technical_screening") or []),
                ("generic DNSH", activity.get("generic_dnsh") or []),
                ("specific DNSH", activity.get("specific_dnsh") or []),
            ):
                for item in items[:40]:
                    screen_data.append(
                        [
                            activity.get("activity_code"),
                            layer,
                            (item.get("requirement_id") or "")[-42:],
                            item.get("state"),
                        ]
                    )
        if len(screen_data) == 1:
            screen_data.append(["—", "—", "No responses recorded", "—"])
        story.append(_table(screen_data))

        story.append(Paragraph("Minimum Social Safeguards", styles["SectionHead"]))
        mss_data = [["Requirement", "State"]]
        for row in report.get("minimum_social_safeguards") or []:
            mss_data.append([row.get("requirement_id"), row.get("state")])
        if len(mss_data) == 1:
            mss_data.append(["—", "No MSS responses linked"])
        story.append(_table(mss_data))

        story.append(Paragraph("Quantitative measurements", styles["SectionHead"]))
        meas_data = [["Code", "Requirement", "Value", "Unit", "Boundary"]]
        for activity in report.get("economic_activities") or []:
            for row in activity.get("measurements") or []:
                meas_data.append(
                    [
                        activity.get("activity_code"),
                        (row.get("requirement_id") or "")[-36:],
                        row.get("measured_value") or "—",
                        row.get("unit") or "—",
                        (row.get("measurement_boundary") or "—")[:40],
                    ]
                )
        if len(meas_data) == 1:
            meas_data.append(["—", "—", "—", "—", "None"])
        story.append(_table(meas_data))

        story.append(Paragraph("Proposed classification and approval history", styles["SectionHead"]))
        hist_data = [["Status", "Outcome", "Engine", "Package"]]
        for item in report.get("proposed_classification_and_approvals") or []:
            hist_data.append(
                [
                    item.get("status"),
                    item.get("proposed_outcome"),
                    item.get("engine_version"),
                    item.get("package_version"),
                ]
            )
        if len(hist_data) == 1:
            hist_data.append(["—", "No proposals", "—", "—"])
        story.append(_table(hist_data))
        story.append(Paragraph("Evidence register (metadata only)", styles["SectionHead"]))
        ev_data = [["Document", "Category", "Validity", "Review"]]
        for row in report.get("evidence_register") or []:
            ev_data.append(
                [
                    row.get("filename"),
                    row.get("category"),
                    row.get("validity"),
                    row.get("review_status"),
                ]
            )
        context_refs = report.get("context_evidence_references") or []
        if len(ev_data) == 1:
            if context_refs:
                ev_data.append(
                    [
                        "—",
                        "—",
                        "—",
                        "Classification used context evidence references; no PgtDocumentLink rows",
                    ]
                )
            else:
                ev_data.append(["—", "—", "—", "No linked evidence"])
        story.append(_table(ev_data))
        if not (report.get("evidence_register") or []) and context_refs:
            story.append(Paragraph("Context evidence references (no document links)", styles["SectionHead"]))
            ctx_data = [["Source", "Activity", "Reference"]]
            for row in context_refs[:40]:
                ref = row.get("reference")
                if isinstance(ref, dict):
                    ref_text = ", ".join(f"{k}={v}" for k, v in list(ref.items())[:4])
                else:
                    ref_text = str(ref) if ref is not None else "—"
                ctx_data.append(
                    [
                        (row.get("source") or "—").replace("_", " "),
                        row.get("activity_code") or "—",
                        ref_text[:80],
                    ]
                )
            story.append(_table(ctx_data))
        story.append(Paragraph("Methodology, versions and limitations", styles["SectionHead"]))
        versions = report.get("versions") or {}
        story.append(
            Paragraph(
                f"Methodology {versions.get('methodology_version') or '—'} · "
                f"engines {', '.join(versions.get('engine_versions') or []) or '—'} · "
                f"packages {', '.join(versions.get('package_versions') or []) or '—'}",
                styles["BodyMuted"],
            )
        )
        for note in report.get("methodology_limitations") or []:
            story.append(Paragraph(f"• {note}", styles["BodyMuted"]))
        story.append(Paragraph(report.get("disclaimer") or "", styles["PilotBanner"]))
        return story

    return _build_pdf(build)


def build_portfolio_pdf(report: Dict[str, Any]) -> bytes:
    financing = report.get("financing") or {}
    filters = report.get("filters") or {}
    pilot = report.get("classification_local_pilot") or {}
    recon = report.get("financing_reconciliation") or {}

    def build(styles):
        story = [
            Paragraph("Rethink Carbon", styles["BrandTitle"]),
            Paragraph("Portfolio report · Local Pilot — Not Reportable", styles["PilotBanner"]),
            Paragraph(report.get("reporting_boundary") or "", styles["BodyMuted"]),
            Paragraph("Reporting perimeter", styles["SectionHead"]),
            _table(
                [
                    ["Field", "Value"],
                    ["Reporting year", filters.get("reporting_year")],
                    ["Currency", filters.get("currency")],
                    ["Amount basis", filters.get("amount_basis")],
                    ["Exclude synthetic walkthrough", filters.get("exclude_synthetic_walkthrough")],
                    ["Exclude synthetic/test fixtures", filters.get("exclude_synthetic_test_fixtures", filters.get("exclude_extreme_amounts"))],
                ],
                col_widths=[55 * mm, 115 * mm],
            ),
            Paragraph("Financing totals", styles["SectionHead"]),
            _table(
                [
                    ["Metric", "Amount"],
                    ["Total financing", financing.get("total")],
                    ["Assessed", financing.get("assessed")],
                    ["Unassessed", financing.get("unassessed")],
                    ["Coverage (internal only)", financing.get("coverage_ratio")],
                ]
            ),
            Paragraph(
                "Coverage is an internal assessment coverage metric — not a regulatory alignment ratio.",
                styles["BodyMuted"],
            ),
            Paragraph("Local-pilot classification breakdown", styles["SectionHead"]),
            _table(
                [
                    ["Bucket", "Amount"],
                    ["Approved Green", pilot.get("approved_green")],
                    ["Approved Amber", pilot.get("approved_amber")],
                    ["Package reassessment required", pilot.get("package_reassessment_required")],
                    ["Not aligned", pilot.get("not_aligned")],
                    ["Pending review", pilot.get("pending_review")],
                    ["Unallocated", pilot.get("unallocated")],
                    ["Stale current", pilot.get("stale_current")],
                    ["Evidence blocked", pilot.get("evidence_blocked")],
                    ["Allocation conflict", pilot.get("allocation_conflict")],
                    ["Eligible overlay", pilot.get("eligible")],
                ]
            ),
            Paragraph("Financing reconciliation", styles["SectionHead"]),
        ]
        role_data = [["Exclusive role", "Amount"]]
        for key, value in (recon.get("exclusive_facility_roles") or {}).items():
            role_data.append([key, value])
        role_data.append(["exclusive_sum", recon.get("exclusive_sum")])
        role_data.append(["balanced", recon.get("balanced")])
        story.append(_table(role_data))

        story.append(Paragraph("Sector breakdown", styles["SectionHead"]))
        sector_data = [["Sector", "Amount"]]
        for row in report.get("sector_breakdown") or []:
            sector_data.append([row.get("sector"), row.get("amount")])
        if len(sector_data) == 1:
            sector_data.append(["—", "0.00"])
        story.append(_table(sector_data))

        story.append(Paragraph("Activity breakdown", styles["SectionHead"]))
        act_data = [["Activity", "Amount"]]
        for row in report.get("activity_breakdown") or []:
            act_data.append([row.get("activity_code"), row.get("amount")])
        if len(act_data) == 1:
            act_data.append(["—", "0.00"])
        story.append(_table(act_data))

        story.append(Paragraph("Outstanding assessments and evidence", styles["SectionHead"]))
        out_data = [["Assessment", "Activity", "Reason"]]
        for row in (report.get("outstanding_assessments_and_evidence") or [])[:40]:
            out_data.append(
                [
                    (row.get("assessment_id") or "")[:13],
                    row.get("activity_code") or "—",
                    (row.get("reason") or "").replace("_", " "),
                ]
            )
        if len(out_data) == 1:
            out_data.append(["—", "—", "None for this filter"])
        story.append(_table(out_data))

        story.append(Paragraph("Methodology and reporting boundary", styles["SectionHead"]))
        method = report.get("methodology_and_boundary") or {}
        for item in method.get("sources_reviewed") or []:
            story.append(Paragraph(f"• {item}", styles["BodyMuted"]))
        for item in ((report.get("data_quality_limitations") or {}).get("limitations") or []):
            story.append(Paragraph(f"• {item}", styles["BodyMuted"]))
        story.append(Paragraph(method.get("boundary") or "", styles["BodyMuted"]))
        story.append(Paragraph(report.get("disclaimer") or "", styles["PilotBanner"]))
        return story

    return _build_pdf(build)
