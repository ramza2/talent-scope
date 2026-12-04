"""V42-D3: read-only native DOCX project-row inventory.

No page/evidence assignment, LLM calls, or candidate mutations. This probe
is deliberately not wired into production extraction until D4 verifies
source authority. Table/row/grid indexes are zero-based OOXML locators.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from io import BytesIO
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_HEADERS = {
    "title": {"프로젝트명", "사업명", "프로젝트수행명"},
    "period": {"기간", "참여기간", "수행기간", "프로젝트기간"},
    "customer": {"고객사", "발주처", "발주기관"},
    "company": {"근무회사", "소속회사"},
    "role": {"역할", "담당역할", "수행역할"},
    "duty": {"업무내용", "담당업무", "담당업무상세"},
}
_REQUIRED = {"title", "period", "customer", "role", "duty"}
_DATE = r"(?:19|20)\d{2}\s*[./-]\s*\d{1,2}(?:\s*[./-]\s*\d{1,2})?"
_RANGE = re.compile(rf"^({_DATE})(?:\s*[~～–—-]\s*|\s+)({_DATE})$")
_OPEN = re.compile(rf"^({_DATE})\s*[~～–—-]?$")


@dataclass(frozen=True)
class NativeProjectRow:
    table_index: int
    row_index: int
    project_name_raw: str
    period_raw: str
    customer_raw: str
    company_raw: str
    role_raw: str
    duty_raw: str
    start_date: str | None
    end_date: str | None
    title_requires_review: bool
    period_requires_review: bool
    source_cells: tuple[str, ...] = ()


@dataclass(frozen=True)
class NativeProjectTable:
    table_index: int
    rows: tuple[NativeProjectRow, ...]
    rejected_row_indexes: tuple[int, ...]

    @property
    def complete(self) -> bool:
        """Structural coverage only, not proof of source/candidate quality."""
        return bool(self.rows) and not self.rejected_row_indexes


def _text(cell: ET.Element) -> str:
    return " ".join(" ".join(
        "".join(t.text or "" for t in p.iter(_W + "t"))
        for p in cell.findall(_W + "p")
    ).split())


def _label(value: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", unicodedata.normalize("NFKC", value).lower())


def _number(element: ET.Element | None, default: int) -> int:
    return default if element is None else int(element.attrib[_W + "val"])


def _grid(row: ET.Element, width: int) -> list[tuple[str, str, int]]:
    """Expand gridSpan; never fill vertical continuation with data values."""
    before = _number(row.find(f"{_W}trPr/{_W}gridBefore"), 0)
    after = _number(row.find(f"{_W}trPr/{_W}gridAfter"), 0)
    if before < 0 or after < 0 or before + after > width:
        raise ValueError("invalid row grid")
    result = [("", "missing", -1)] * before
    for index, cell in enumerate(row.findall(_W + "tc")):
        span = _number(cell.find(f"{_W}tcPr/{_W}gridSpan"), 1)
        if not 1 <= span <= width or len(result) + span > width:
            raise ValueError("invalid cell span")
        vm = cell.find(f"{_W}tcPr/{_W}vMerge")
        merge = "" if vm is None else vm.get(_W + "val", "continue")
        if merge not in {"", "restart", "continue"}:
            raise ValueError("invalid vertical merge")
        result.extend([(_text(cell), merge, index)] * span)
    result.extend([("", "missing", -1)] * after)
    if len(result) != width:
        raise ValueError("invalid row width")
    return result


def _columns(*headers: list[tuple[str, str, int]]) -> dict[str, int]:
    """Map explicit labels by logical column across one/two header rows."""
    result: dict[str, int] = {}
    for row in headers:
        for index, (value, merge, _) in enumerate(row):
            if merge == "continue":
                continue
            for field, labels in _HEADERS.items():
                if _label(value) in labels:
                    if field in result and result[field] != index:
                        return {}
                    result[field] = index
    if len(set(result.values())) != len(result):
        return {}
    return result if _REQUIRED <= result.keys() else {}


def _month(value: str) -> str | None:
    parts = [int(x) for x in re.findall(r"\d+", value)]
    if len(parts) not in (2, 3):
        return None
    try:
        date(parts[0], parts[1], parts[2] if len(parts) == 3 else 1)
    except ValueError:
        return None
    return f"{parts[0]:04d}.{parts[1]:02d}"


def _dates(value: str) -> tuple[str | None, str | None, bool]:
    text = unicodedata.normalize("NFKC", value).strip()
    match = _RANGE.fullmatch(text)
    if match:
        start, end = (_month(v) for v in match.groups())
        if start and end and start <= end:
            return start, end, False
        return None, None, True
    match = _OPEN.fullmatch(text)
    if match:
        return _month(match.group(1)), None, True
    # Ambiguous dates are retained as raw text, not invented or repaired.
    return None, None, True


def extract_native_project_tables(docx_bytes: bytes) -> tuple[NativeProjectTable, ...]:
    """Find explicitly headed project tables; preserve imperfect data rows.

    Scope: top-level DOCX tables with all five required column labels. Reject
    ambiguous grids; do not infer projects from ordinary employment tables.
    """
    try:
        with zipfile.ZipFile(BytesIO(docx_bytes)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 16 * 1024 * 1024:
                return ()
            xml = archive.read(info)
            if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                return ()
            root = ET.fromstring(xml)
    except (ValueError, KeyError, zipfile.BadZipFile, ET.ParseError, OSError):
        return ()

    tables = root.findall(f"{_W}body/{_W}tbl")
    if len(tables) > 500:
        return ()
    result: list[NativeProjectTable] = []
    for ti, table in enumerate(tables):
        rows = table.findall(_W + "tr")
        width = len(table.findall(f"{_W}tblGrid/{_W}gridCol"))
        if not 1 <= width <= 40 or not 2 <= len(rows) <= 200:
            continue
        try:
            grids = [_grid(row, width) for row in rows]
        except (ValueError, KeyError):
            continue

        columns: dict[str, int] = {}
        header_end = 0
        # Prefer a complete single-row header, then an adjacent second row.
        for hi in range(min(4, len(grids) - 1)):
            columns = _columns(grids[hi])
            if columns:
                header_end = hi + 1
                break
            if hi + 2 < len(grids):
                columns = _columns(grids[hi], grids[hi + 1])
                if columns:
                    header_end = hi + 2
                    break
        if not columns:
            continue

        accepted: list[NativeProjectRow] = []
        rejected: list[int] = []
        for ri in range(header_end, len(grids)):
            grid = grids[ri]
            if not any(value for value, _, _ in grid):
                continue
            # Do not treat merged/continuation cells across data columns as
            # distinct project fields or copy a previous row's identity.
            selected = [grid[index] for index in columns.values()]
            if any(merge in {"continue", "missing"} for _, merge, _ in selected):
                rejected.append(ri)
                continue
            if len({index for _, _, index in selected}) != len(selected):
                rejected.append(ri)
                continue

            def value(field: str) -> str:
                return grid[columns[field]][0] if field in columns else ""

            title, period = value("title"), value("period")
            if not title or _label(title) in _HEADERS["title"]:
                rejected.append(ri)
                continue
            start, end, period_review = _dates(period)
            title_review = not bool(re.search(r"[A-Za-z가-힣]", title))
            accepted.append(NativeProjectRow(
                ti, ri, title, period, value("customer"), value("company"),
                value("role"), value("duty"), start, end, title_review, period_review,
                tuple(dict.fromkeys(text for text, merge, _ in grid if text and merge != "continue")),
            ))
        if accepted or rejected:
            result.append(NativeProjectTable(ti, tuple(accepted), tuple(rejected)))
    return tuple(result)
