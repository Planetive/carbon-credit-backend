"""Parse operational workbooks. Does not write records or execute formulas."""

from __future__ import annotations

import io
import re
import zipfile
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter

from .energy_reconcile import electricity_reconciliation, fuel_series_checks
from .stock_reconcile import reconcile_stock

MAX_FILE_BYTES = 1_048_576
MAX_UNCOMPRESSED_BYTES = 8_388_608
MAX_SHEETS = 12
MAX_ROWS = 2_000
MAX_CELLS = 20_000
MAX_TEXT = 2_000

RECORD_TYPES = {
    "equipment",
    "meter",
    "production",
    "material_movement",
    "fuel",
    "electricity",
    "meter_reading",
    "operating",
}
RECORD_FIELDS = {
    "equipment": ("code", "name", "category", "equipment_type", "operating_status", "effective_on"),
    "meter": ("source_key", "name", "medium", "measurement_type", "unit", "transmitter_state"),
    "production": ("product_code", "product_name", "period", "quantity", "unit"),
    "material_movement": (
        "material_code",
        "material_name",
        "category",
        "period",
        "movement_type",
        "feed_class",
        "quantity",
        "unit",
        "inventory_boundary",
    ),
    "fuel": (
        "source_series",
        "fuel_code",
        "fuel_name",
        "fuel_family",
        "record_class",
        "energy_basis",
        "period",
        "volume",
        "volume_unit",
        "mass",
        "mass_unit",
        "calorific",
        "calorific_unit",
        "energy",
        "energy_unit",
    ),
    "electricity": (
        "source_series",
        "electricity_role",
        "reading_band",
        "period",
        "quantity",
        "unit",
        "supplier",
        "generation_source",
    ),
    "meter_reading": ("meter_source_key", "source_series", "reading_band", "read_on", "quantity", "unit"),
    "operating": ("source_series", "record_kind", "period", "quantity", "unit"),
}
QUANTITY_FIELDS = {"quantity", "volume", "mass", "calorific", "energy"}
UNIT_FIELDS = {"unit", "volume_unit", "mass_unit", "calorific_unit", "energy_unit"}
PRODUCTION_STATES = {"reported", "explicit_zero", "missing", "unknown", "not_applicable"}
FUEL_STATES = PRODUCTION_STATES | {"token_unresolved"}
DASHES = {"-", "—", "–"}
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,120}\.xlsx\Z")


class WorkbookRejected(Exception):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def safe_filename(name: str) -> str:
    text = (name or "").strip()
    if text != (name or "").strip() or "\\" in text or "/" in text or ".." in text:
        raise WorkbookRejected("The workbook filename is not accepted")
    if not FILENAME.fullmatch(text) or text.lower().endswith(".xlsm"):
        raise WorkbookRejected("Upload an .xlsx workbook")
    return text


def inspect_workbook(filename: str, content: bytes) -> str:
    safe = safe_filename(filename)
    if not content or len(content) > MAX_FILE_BYTES or content[:2] != b"PK":
        raise WorkbookRejected("The workbook is empty, too large, or not an xlsx file")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise WorkbookRejected("The workbook could not be read") from exc
    total = 0
    with archive:
        for info in archive.infolist():
            lowered = info.filename.replace("\\", "/").lower()
            if lowered.startswith("/") or ".." in lowered.split("/"):
                raise WorkbookRejected("The workbook structure is not accepted")
            if info.file_size < 0 or info.file_size > MAX_UNCOMPRESSED_BYTES:
                raise WorkbookRejected("The workbook is larger than the allowed content size")
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise WorkbookRejected("The workbook is larger than the allowed content size")
            if (
                "vbaproject" in lowered
                or lowered.startswith("xl/externallinks")
                or lowered.endswith("encryptioninfo")
                or lowered.endswith("encryptedpackage")
            ):
                raise WorkbookRejected("Encrypted workbooks, macros, and external links are not accepted")
    return safe


def worksheet_summary(content: bytes) -> list[dict]:
    workbook = _open(content, data_only=False)
    sheets = []
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise WorkbookRejected("The workbook has too many worksheets")
        for sheet in workbook.worksheets:
            if sheet.max_row and sheet.max_row > MAX_ROWS:
                raise WorkbookRejected("A worksheet has too many rows")
            sheets.append({
                "name": sheet.title,
                "headers": _header_entries(sheet, 1, None),
                "row_count": int(sheet.max_row or 0),
            })
    finally:
        workbook.close()
    return sheets


def headers_for_row(content: bytes, sheet_name: str, header_row: int) -> dict:
    if header_row < 1 or header_row > MAX_ROWS:
        raise WorkbookRejected("The header row is not accepted")
    formula_book = _open(content, data_only=False)
    cached_book = _open(content, data_only=True)
    try:
        names = [sheet.title for sheet in formula_book.worksheets]
        if sheet_name not in names:
            raise WorkbookRejected("The selected worksheet was not found")
        return {
            "sheet_name": sheet_name,
            "header_row": header_row,
            "headers": _header_entries(formula_book[sheet_name], header_row, cached_book[sheet_name]),
        }
    finally:
        formula_book.close()
        cached_book.close()


def build_preview(content: bytes, mapping: dict, facility_id: str, existing: dict | None = None) -> dict:
    parsed = parse_mapping(content, mapping)
    held = existing or {}
    issues = list(parsed["issues"])
    fuel_checks = fuel_series_checks([*held.get("fuel", []), *_fuel_objects(parsed["rows"], facility_id)])
    power_checks = electricity_reconciliation(
        [*held.get("readings", []), *_reading_objects(parsed["rows"], facility_id)],
        [*held.get("monthly", []), *_monthly_objects(parsed["rows"], facility_id)],
    )
    stock_checks = reconcile_stock([*held.get("movements", []), *_movement_dicts(parsed["rows"], facility_id)])
    for check in fuel_checks:
        if check["status"] in {"suspected_overlap", "unconfirmed_boundary"}:
            issues.append({
                "kind": check["status"],
                "cell": None,
                "message": "Fuel series stay separate. No combined consumption total is calculated.",
            })
    for check in power_checks:
        if check["status"] in {"discrepancy", "not_combined"}:
            issues.append({
                "kind": check["status"],
                "cell": None,
                "message": "Electricity readings stay as reported. Roles are not added together.",
            })
    for check in stock_checks:
        if check["status"] in {"discrepancy", "not_combined", "insufficient"}:
            issues.append({
                "kind": check["status"],
                "cell": None,
                "message": "Stock quantities stay as reported.",
            })
    review = [
        item for item in issues
        if item["kind"] in {
            "invalid", "formula_uncached", "token_unresolved", "suspected_overlap",
            "unconfirmed_boundary", "discrepancy", "not_combined",
        }
    ]
    return {
        "facility_id": facility_id,
        "worksheets": parsed["worksheets"],
        "selected_sheet": parsed["sheet_name"],
        "periods": parsed["periods"],
        "mapped_columns": parsed["mapped_columns"],
        "unmapped_columns": parsed["unmapped_columns"],
        "fixed_fields": parsed["fixed_fields"],
        "header_row": parsed["header_row"],
        "start_row": parsed["start_row"],
        "end_row": parsed["end_row"],
        "rows": parsed["rows"],
        "issues": issues,
        "reconciliation": {"fuel": fuel_checks, "electricity": power_checks, "stock": stock_checks},
        "requires_review": len(review),
        "accepted_writes": 0,
    }


def parse_mapping(content: bytes, mapping: dict) -> dict:
    record_type = str(mapping.get("record_type") or "")
    if record_type not in RECORD_TYPES:
        raise WorkbookRejected("Choose a record type")
    sheet_name = str(mapping.get("sheet_name") or "").strip()
    columns = mapping.get("columns") or {}
    constants = mapping.get("constants") or {}
    if not isinstance(columns, dict) or not isinstance(constants, dict) or not sheet_name:
        raise WorkbookRejected("Choose a worksheet and column mapping")
    if not columns:
        raise WorkbookRejected("Choose a column mapping")
    known = RECORD_FIELDS[record_type]
    unknown = [key for key in [*columns, *constants] if key not in known]
    if unknown:
        raise WorkbookRejected("The column mapping contains an unknown field")
    both = [key for key in columns if key in constants]
    if both:
        raise WorkbookRejected("A field cannot use both a column and a fixed value")
    for value in constants.values():
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_TEXT:
            raise WorkbookRejected("A fixed value is empty or too long")
    header_row, start_row, requested_end = _range_bounds(mapping)
    formula_book = _open(content, data_only=False)
    cached_book = _open(content, data_only=True)
    try:
        if len(formula_book.worksheets) > MAX_SHEETS:
            raise WorkbookRejected("The workbook has too many worksheets")
        names = [sheet.title for sheet in formula_book.worksheets]
        if sheet_name not in names:
            raise WorkbookRejected("The selected worksheet was not found")
        sheet = formula_book[sheet_name]
        cached = cached_book[sheet_name]
        if sheet.max_row and sheet.max_row > MAX_ROWS:
            raise WorkbookRejected("A worksheet has too many rows")
        header_map, headers = _headers(sheet, header_row)
        resolved = {}
        for field, label in columns.items():
            column = _resolve_column(str(label), header_map)
            if column is None:
                raise WorkbookRejected("A mapped column was not found")
            resolved[field] = column
        mapped_letters = sorted(set(resolved.values()), key=column_index_from_string)
        unmapped = [item["column"] for item in headers if item["column"] not in mapped_letters]
        header_text = {item["column"]: item["header"] for item in headers}
        end_row = min(requested_end, int(sheet.max_row or header_row))
        rows = []
        issues = []
        periods = []
        cells_seen = 0
        for row_number in range(start_row, end_row + 1):
            fields = {}
            empty = True
            for field, column in resolved.items():
                cells_seen += 1
                if cells_seen > MAX_CELLS:
                    raise WorkbookRejected("The workbook has too many cells")
                formula_cell = sheet.cell(row_number, column_index_from_string(column))
                cached_cell = cached.cell(row_number, column_index_from_string(column))
                parsed = _parse_cell(formula_cell, cached_cell, field)
                if parsed["original_text"] not in (None, ""):
                    empty = False
                fields[field] = parsed
            if empty or _repeated_header(fields, header_text):
                continue
            for field, value in constants.items():
                fields[field] = _parse_constant(field, value.strip())
            for parsed in fields.values():
                if parsed["state"] in {"invalid", "formula_uncached", "token_unresolved", "missing", "unknown"}:
                    issues.append({
                        "kind": parsed["state"],
                        "cell": parsed["cell_ref"],
                        "message": _issue_message(parsed["state"]),
                    })
            period = _period_of(fields)
            if period is not None:
                periods.append(period[0].isoformat()[:7])
            rows.append({
                "record_type": record_type,
                "sheet_name": sheet_name,
                "row_number": row_number,
                "fields": fields,
                "committable": _committable(record_type, fields),
                "period_start": None if period is None else period[0].isoformat(),
                "period_end": None if period is None else period[1].isoformat(),
            })
        return {
            "sheet_name": sheet_name,
            "worksheets": names,
            "mapped_columns": [{"field": field, "column": column} for field, column in resolved.items()],
            "unmapped_columns": unmapped,
            "fixed_fields": [{"field": field, "origin": "constant"} for field in constants],
            "header_row": header_row,
            "start_row": start_row,
            "end_row": end_row,
            "rows": rows,
            "issues": issues,
            "periods": sorted(set(periods)),
        }
    finally:
        formula_book.close()
        cached_book.close()


def _open(content: bytes, *, data_only: bool):
    try:
        return load_workbook(io.BytesIO(content), data_only=data_only, keep_links=False, read_only=False)
    except Exception as exc:
        raise WorkbookRejected("The workbook could not be read") from exc


def _range_bounds(mapping: dict) -> tuple[int, int, int]:
    try:
        header_row = int(mapping.get("header_row") or 1)
        start_value = mapping.get("start_row")
        end_value = mapping.get("end_row")
        start_row = header_row + 1 if start_value in (None, "") else int(start_value)
        end_row = MAX_ROWS if end_value in (None, "") else int(end_value)
    except (TypeError, ValueError) as exc:
        raise WorkbookRejected("The row range is not accepted") from exc
    if header_row < 1 or header_row > MAX_ROWS:
        raise WorkbookRejected("The header row is not accepted")
    if start_row <= header_row or start_row > MAX_ROWS or end_row < start_row or end_row > MAX_ROWS:
        raise WorkbookRejected("The row range is not accepted")
    return header_row, start_row, end_row


def _header_entries(sheet, header_row: int, cached_sheet) -> list[dict]:
    entries = []
    last = int(sheet.max_column or 1)
    if header_row > int(sheet.max_row or 0):
        return entries
    last_used = 0
    for index in range(1, last + 1):
        if sheet.cell(header_row, index).value not in (None, ""):
            last_used = index
    for index in range(1, last_used + 1):
        cell = sheet.cell(header_row, index)
        letter = get_column_letter(index)
        if cell.value in (None, ""):
            entries.append({"column": letter, "header": letter})
            continue
        label = _shown(cell.value)
        if cell.data_type == "f":
            cached_value = None if cached_sheet is None else cached_sheet.cell(header_row, index).value
            if isinstance(cached_value, (int, float, Decimal)):
                label = letter
            elif cached_value not in (None, ""):
                label = _shown(cached_value)
        entries.append({"column": letter, "header": label})
    return entries


def _repeated_header(fields: dict, header_text: dict) -> bool:
    saw = False
    for parsed in fields.values():
        if parsed.get("origin") == "constant":
            continue
        text = parsed.get("original_text")
        if text in (None, ""):
            continue
        letter = "".join(character for character in str(parsed["cell_ref"]) if character.isalpha())
        header = header_text.get(letter)
        if header is None or str(text).strip().casefold() != str(header).strip().casefold():
            return False
        saw = True
    return saw


def _headers(sheet, header_row: int) -> tuple[dict, list[dict]]:
    header_map = {}
    headers = []
    for cell in sheet[header_row]:
        if cell.value in (None, ""):
            continue
        letter = get_column_letter(cell.column)
        text = _shown(cell.value)
        header_map[text.casefold()] = letter
        headers.append({"column": letter, "header": text})
    return header_map, headers


def _resolve_column(label: str, header_map: dict) -> str | None:
    text = label.strip()
    if re.fullmatch(r"[A-Za-z]{1,3}", text):
        return text.upper()
    return header_map.get(text.casefold())


def _parse_constant(field: str, value: str) -> dict:
    ref = f"constant:{field}"
    if value in DASHES:
        parsed = _cell(ref, value, None, None, "token_unresolved", None, None, "constant")
    elif field in QUANTITY_FIELDS:
        parsed = _quantity_cell(ref, value, None, None)
        parsed["origin"] = "constant"
    else:
        if len(value) > MAX_TEXT:
            parsed = _cell(ref, None, None, None, "invalid", None, None, "constant")
        else:
            unit = value if field in UNIT_FIELDS else None
            parsed = _cell(ref, value, None, None, "reported", None, unit, "constant")
    return parsed


def _parse_cell(formula_cell, cached_cell, field: str) -> dict:
    ref = f"{get_column_letter(formula_cell.column)}{formula_cell.row}"
    formula = formula_cell.data_type == "f"
    formula_text = _shown(formula_cell.value) if formula else None
    source = cached_cell.value if formula else formula_cell.value
    cached_text = None if not formula or source is None else _shown(source)
    if formula and source is None:
        return _cell(ref, formula_text, formula_text, None, "formula_uncached", None, None)
    if source is None or (isinstance(source, str) and source.strip() == ""):
        return _cell(ref, None, formula_text, cached_text, "missing", None, None)
    if isinstance(source, str) and source.strip() in DASHES:
        return _cell(ref, source.strip(), formula_text, cached_text, "token_unresolved", None, None)
    if field in QUANTITY_FIELDS:
        return _quantity_cell(ref, source, formula_text, cached_text)
    shown = _shown(source)
    if len(shown) > MAX_TEXT:
        return _cell(ref, None, formula_text, None, "invalid", None, None)
    return _cell(ref, shown, formula_text, cached_text, "reported", None, shown if field in UNIT_FIELDS else None)


def _quantity_cell(ref: str, source, formula_text, cached_text) -> dict:
    if isinstance(source, str):
        text = source.strip()
        if text.casefold() == "unknown":
            return _cell(ref, text, formula_text, cached_text, "unknown", None, None)
        if text.casefold() in {"n/a", "na", "not applicable"}:
            return _cell(ref, text, formula_text, cached_text, "not_applicable", None, None)
        if len(text) > MAX_TEXT:
            return _cell(ref, None, formula_text, None, "invalid", None, None)
    try:
        amount = Decimal(str(source).strip())
    except (InvalidOperation, ValueError):
        return _cell(ref, _limited(source), formula_text, cached_text, "invalid", None, None)
    if not amount.is_finite() or amount < 0:
        return _cell(ref, _limited(source), formula_text, cached_text, "invalid", None, None)
    if amount == 0:
        return _cell(ref, _shown(source), formula_text, cached_text, "explicit_zero", Decimal("0"), None)
    return _cell(ref, _shown(source), formula_text, cached_text, "reported", amount, None)


def _cell(ref, original, formula_text, cached_text, state, quantity, unit, origin="cell") -> dict:
    return {
        "cell_ref": ref,
        "origin": origin,
        "original_text": original,
        "formula_text": formula_text,
        "cached_text": cached_text,
        "state": state,
        "quantity": None if quantity is None else format(quantity, "f"),
        "unit": unit,
    }


def _committable(record_type: str, fields: dict) -> bool:
    if any(parsed["state"] in {"invalid", "formula_uncached"} for parsed in fields.values()):
        return False
    required = {
        "equipment": ("code", "name", "category", "equipment_type", "operating_status", "effective_on"),
        "meter": ("source_key", "name", "medium", "measurement_type", "unit", "transmitter_state"),
        "production": ("product_code", "product_name", "period", "quantity", "unit"),
        "material_movement": (
            "material_code", "material_name", "category", "period", "movement_type",
            "feed_class", "quantity", "unit", "inventory_boundary",
        ),
        "fuel": ("source_series", "fuel_code", "fuel_name", "fuel_family", "record_class", "energy_basis", "period"),
        "electricity": ("source_series", "electricity_role", "reading_band", "period", "quantity"),
        "meter_reading": ("meter_source_key", "source_series", "reading_band", "read_on", "quantity"),
        "operating": ("source_series", "record_kind", "period", "quantity"),
    }[record_type]
    allowed = FUEL_STATES if record_type in {"fuel", "electricity", "meter_reading", "operating"} else PRODUCTION_STATES
    for field in required:
        parsed = fields.get(field)
        if parsed is None or parsed["state"] in {"invalid", "formula_uncached"}:
            return False
        if field in QUANTITY_FIELDS and parsed["state"] not in allowed:
            return False
        if field not in QUANTITY_FIELDS and parsed["state"] != "reported":
            return False
    if record_type == "fuel":
        for measure, unit_name in (
            ("volume", "volume_unit"),
            ("mass", "mass_unit"),
            ("calorific", "calorific_unit"),
            ("energy", "energy_unit"),
        ):
            measure_cell = fields.get(measure)
            if measure_cell and measure_cell["state"] in {"reported", "explicit_zero"}:
                unit_cell = fields.get(unit_name)
                if unit_cell is None or unit_cell["state"] != "reported" or not unit_cell["original_text"]:
                    return False
    else:
        quantity = fields.get("quantity")
        if quantity and quantity["state"] in {"reported", "explicit_zero"}:
            unit_cell = fields.get("unit")
            if unit_cell is None or unit_cell["state"] != "reported" or not unit_cell["original_text"]:
                return False
    return _period_of(fields) is not None or record_type in {"equipment", "meter"}


def _period_of(fields: dict):
    if "read_on" in fields and fields["read_on"]["state"] == "reported":
        read_on = _as_date(fields["read_on"]["original_text"])
        if read_on is None:
            return None
        return _month_bounds(read_on)
    period = fields.get("period") or fields.get("effective_on")
    if period is None or period["state"] != "reported":
        return None
    found = _as_date(period["original_text"])
    if found is None:
        return None
    return _month_bounds(found)


def _as_date(value: str | None):
    if not value:
        return None
    text = value.strip()
    for size in (10, 7):
        try:
            if size == 10:
                found = datetime.strptime(text[:10], "%Y-%m-%d").date()
            else:
                found = datetime.strptime(text[:7], "%Y-%m").date().replace(day=1)
            return found
        except ValueError:
            continue
    return None


def _month_bounds(found: date) -> tuple[date, date]:
    start = found.replace(day=1)
    end = date(start.year, start.month, monthrange(start.year, start.month)[1])
    return start, end


def _issue_message(state: str) -> str:
    if state == "formula_uncached":
        return "A formula has no cached value and is not stored as zero."
    if state == "token_unresolved":
        return "A dash is not zero and is not confirmed no operation."
    if state == "invalid":
        return "A mapped cell cannot be imported as entered."
    if state == "missing":
        return "A blank cell stays missing."
    if state == "unknown":
        return "An unknown value stays unknown."
    return "The cell needs review."


def _shown(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    return str(value).strip()


def _limited(value) -> str | None:
    text = _shown(value)
    if len(text) > MAX_TEXT:
        return None
    return text


def _fuel_objects(rows: list[dict], facility_id: str) -> list:
    objects = []
    for row in rows:
        if row["record_type"] != "fuel":
            continue
        fields = row["fields"]
        objects.append(SimpleNamespace(
            facility_id=facility_id,
            period_start=row["period_start"],
            period_end=row["period_end"],
            record_class=_text(fields, "record_class") or "consumption",
            fuel_family=_text(fields, "fuel_family") or "other",
            source_series=_text(fields, "source_series") or "",
            volume_state=_state(fields, "volume"),
            volume_quantity=_number(fields, "volume"),
            volume_unit=_text(fields, "volume_unit"),
            mass_state=_state(fields, "mass"),
            mass_quantity=_number(fields, "mass"),
            mass_unit=_text(fields, "mass_unit"),
            calorific_state=_state(fields, "calorific"),
            calorific_quantity=_number(fields, "calorific"),
            calorific_unit=_text(fields, "calorific_unit"),
            energy_state=_state(fields, "energy"),
            energy_quantity=_number(fields, "energy"),
            energy_unit=_text(fields, "energy_unit"),
        ))
    return objects


def _reading_objects(rows: list[dict], facility_id: str) -> list:
    objects = []
    for row in rows:
        if row["record_type"] != "meter_reading":
            continue
        fields = row["fields"]
        read_on = _as_date(_text(fields, "read_on"))
        if read_on is None:
            continue
        objects.append(SimpleNamespace(
            id=row["row_number"],
            facility_id=facility_id,
            meter_id=_text(fields, "meter_source_key") or "preview-meter",
            source_series=_text(fields, "source_series") or "",
            reading_band=_text(fields, "reading_band") or "total",
            quantity_state=_state(fields, "quantity"),
            quantity=_number(fields, "quantity"),
            unit=_text(fields, "unit"),
            read_on=read_on,
        ))
    return objects


def _monthly_objects(rows: list[dict], facility_id: str) -> list:
    objects = []
    for row in rows:
        if row["record_type"] != "electricity":
            continue
        fields = row["fields"]
        objects.append(SimpleNamespace(
            facility_id=facility_id,
            meter_id=_text(fields, "source_series") or "preview-meter",
            source_series=_text(fields, "source_series") or "",
            reading_band=_text(fields, "reading_band") or "total",
            electricity_role=_text(fields, "electricity_role") or "",
            quantity_state=_state(fields, "quantity"),
            quantity=_number(fields, "quantity"),
            unit=_text(fields, "unit"),
            period_end=None if row["period_end"] is None else date.fromisoformat(row["period_end"]),
        ))
    return objects


def _movement_dicts(rows: list[dict], facility_id: str) -> list[dict]:
    movements = []
    for row in rows:
        if row["record_type"] != "material_movement" or row["period_start"] is None:
            continue
        fields = row["fields"]
        movements.append({
            "facility_id": facility_id,
            "material_id": _text(fields, "material_code") or "",
            "period_start": row["period_start"],
            "period_end": row["period_end"],
            "inventory_boundary": _text(fields, "inventory_boundary") or "",
            "unit": _text(fields, "unit") or "",
            "movement_type": _text(fields, "movement_type") or "",
            "feed_class": _text(fields, "feed_class") or "",
            "quantity_state": _state(fields, "quantity"),
            "quantity": _number(fields, "quantity"),
            "quantity_origin": "reported",
        })
    return movements


def _text(fields: dict, key: str) -> str | None:
    field = fields.get(key)
    if field is None:
        return None
    return field.get("original_text")


def _state(fields: dict, key: str) -> str:
    field = fields.get(key)
    if field is None:
        return "missing"
    return field["state"]


def _number(fields: dict, key: str):
    field = fields.get(key)
    if field is None:
        return None
    return field.get("quantity")
