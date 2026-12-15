"""Conservative, read-only extraction of explicit PPTX qualification value cells.

Only key/value rows are supported (not certificate images or column-oriented
credential inventories). A native cell is authority for the name; a literal
quote on the corresponding stored page is required for downstream Evidence.
No candidate mutation, DB access, rendering, or model calls.
"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from xml.etree import ElementTree as ET

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_SLIDE_TYPE = _R[1:-1] + "/slide"
_SLIDE_TARGET = re.compile(r"(?:/ppt/)?slides/slide[1-9][0-9]*\.xml\Z")
_MAX_PACKAGE = 32 * 1024 * 1024
_MAX_MEMBERS = 4000
_MAX_XML = 8 * 1024 * 1024
_MAX_TOTAL_XML = 20 * 1024 * 1024
_MAX_SLIDES = 200
_MAX_CELLS = 10000
_MAX_NAMES_PER_CELL = 20
_MAX_NAME = 160

_LABELS = frozenset({
    "자격", "자격증", "자격사항", "보유자격", "보유자격증",
    "자격면허", "certification", "certifications", "qualification",
    "qualifications", "licenses",
})
_OTHER_LABELS = frozenset({
    "성명", "이름", "소속", "직책", "직위", "학력", "학력사항",
    "학교명", "전공", "학위", "근무경력", "기술경력", "사업명",
    "프로젝트명", "참여기간", "담당업무", "수행역할", "발주처",
    "고객사", "비고", "취득일", "발급기관", "자격명", "자격증명",
    "자격번호", "유효기간", "기술", "보유기술", "certificate",
    "name", "issuer", "date", "project", "role", "customer",
})
_PROJECT_TITLE = frozenset({"사업명", "프로젝트명", "과제명", "project", "projectname"})
_PROJECT_FIELDS = frozenset({
    "참여기간", "수행기간", "담당업무", "수행역할", "발주처",
    "고객사", "role", "customer", "period",
})
# Fail closed for prose, training, plans, exclusions and field-like values.
_NOT_HELD = re.compile(
    r"없음|미취득|미보유|취득\s*예정|응시\s*예정|준비\s*중|교육\s*(?:과정|수료)"
    r"|(?:^|\s)(?:none|n/a|pending|planned|training|course|expired)(?:$|\s)",
    re.IGNORECASE,
)
_DATE = re.compile(r"(?:19|20)[0-9]{2}[./-][0-9]{1,2}(?:[./-][0-9]{1,2})?")
_NAME_CHARS = re.compile(r"[\w .()+#&\-‐‑–]+", re.UNICODE)
_SPLIT = re.compile(r"[,，;\n]+")


class PptxCertificationExtractionError(ValueError):
    """Invalid package or unverified slide/page mapping."""


@dataclass(frozen=True)
class NativeCertification:
    certification_name: str
    document_id: str
    page_no: int
    quote_text: str
    table_index: int  # one-based within the physical slide
    row_index: int    # zero-based
    label_column: int # zero-based physical grid column
    value_column: int
    item_index: int   # zero-based within the explicit value cell


def certification_name_key(value: str) -> str:
    """Comparison only; do not rewrite source spelling or strip punctuation."""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _label(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split()).casefold().rstrip(":")


def _cell_text(cell: ET.Element) -> str:
    # Preserve run boundaries as authored and paragraph/soft line breaks.
    parts: list[str] = []
    for para in cell.findall(f"{_A}txBody/{_A}p"):
        chunks: list[str] = []
        for child in para:
            if child.tag == f"{_A}br":
                chunks.append("\n")
            elif child.tag in (f"{_A}r", f"{_A}fld"):
                chunks.append("".join(t.text or "" for t in child.findall(f"{_A}t")))
        parts.append("".join(chunks))
    return "\n".join(parts).strip()


def _true(value: str | None) -> bool:
    return value in ("1", "true")


def _logical_cells(row: ET.Element, width: int) -> list[tuple[int, str]] | None:
    """Resolve verified horizontal spans. Vertical/ambiguous spans are skipped."""
    cells = row.findall(f"{_A}tc")
    if len(cells) != width or not width:
        return None
    result: list[tuple[int, str]] = []
    remaining = 0
    for col, cell in enumerate(cells):
        if any(cell.get(key) not in (None, "0", "1", "false", "true")
               for key in ("hMerge", "vMerge")):
            return None
        if _true(cell.get("vMerge")) or cell.get("rowSpan", "1") != "1":
            return None
        text = _cell_text(cell)
        try:
            span = int(cell.get("gridSpan", "1"))
        except ValueError:
            return None
        if remaining:
            if not _true(cell.get("hMerge")) or span != 1 or text:
                return None
            remaining -= 1
            continue
        if _true(cell.get("hMerge")) or not 1 <= span <= width - col:
            return None
        result.append((col, text))
        remaining = span - 1
    return None if remaining else result


def _names(value: str) -> list[str]:
    items = [part.strip() for part in _SPLIT.split(value) if part.strip()]
    if not items or len(items) > _MAX_NAMES_PER_CELL:
        return []
    for name in items:
        normalized = unicodedata.normalize("NFKC", name)
        if (
            len(name) > _MAX_NAME or len(normalized.split()) > 12
            or _label(name) in _LABELS | _OTHER_LABELS
            or not _NAME_CHARS.fullmatch(normalized)
            or not any(ch.isalpha() for ch in normalized)
            or _NOT_HELD.search(normalized) or _DATE.search(normalized)
        ):
            return []
    return items


def _literal_quote(name: str, page: str) -> str | None:
    """Return an actual page substring; never fabricate a normalized quote."""
    words = name.split()
    if not words:
        return None
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in words) + r"(?!\w)"
    match = re.search(pattern, page, re.IGNORECASE)
    return match.group(0) if match and len(match.group(0)) <= 400 else None


def _parse_xml(data: bytes) -> ET.Element:
    # Native PPTX XML is UTF-8; reject DTD/entity declarations and other
    # encodings rather than attempt to parse unbounded entity expansion.
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
            raise PptxCertificationExtractionError("UNSAFE_XML")
        return ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise PptxCertificationExtractionError("INVALID_XML") from exc


def _slide_paths(archive: zipfile.ZipFile) -> list[str]:
    """Follow presentation relationship order, not numeric file order."""
    presentation = _parse_xml(archive.read("ppt/presentation.xml"))
    relationships = _parse_xml(archive.read("ppt/_rels/presentation.xml.rels"))
    if presentation.tag != f"{_P}presentation" or relationships.tag != f"{_REL}Relationships":
        raise PptxCertificationExtractionError("INVALID_PRESENTATION")
    by_id: dict[str, str] = {}
    seen: set[str] = set()
    for rel in relationships.findall(f"{_REL}Relationship"):
        rid = rel.get("Id", "")
        if not rid or rid in seen:
            raise PptxCertificationExtractionError("DUPLICATE_RELATIONSHIP")
        seen.add(rid)
        if rel.get("Type") != _SLIDE_TYPE:
            continue
        target = rel.get("Target", "")
        if rel.get("TargetMode", "Internal") != "Internal" or not _SLIDE_TARGET.fullmatch(target):
            raise PptxCertificationExtractionError("INVALID_SLIDE_TARGET")
        by_id[rid] = target.lstrip("/") if target.startswith("/") else "ppt/" + target
    ids = presentation.findall(f"{_P}sldIdLst/{_P}sldId")
    if not 1 <= len(ids) <= _MAX_SLIDES:
        raise PptxCertificationExtractionError("SLIDE_COUNT_LIMIT")
    paths = [by_id.get(item.get(f"{_R}id", ""), "") for item in ids]
    if not all(paths) or len(set(paths)) != len(paths):
        raise PptxCertificationExtractionError("INVALID_SLIDE_ORDER")
    return paths


def extract_pptx_native_certifications(
    raw: bytes,
    *,
    document_id: str,
    page_texts: Mapping[int, str],
) -> tuple[NativeCertification, ...]:
    """Return independently grounded names from unambiguous native value cells.

    Caller supplies a complete 1-based stored page mapping for this document.
    A cell with any ambiguous name or missing page quote is skipped as a unit.
    No name-based dedupe across separate cells: their source identity matters.
    """
    if not raw or len(raw) > _MAX_PACKAGE or not document_id:
        raise PptxCertificationExtractionError("PACKAGE_LIMIT_OR_ID")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_MEMBERS or len({i.filename for i in infos}) != len(infos):
                raise PptxCertificationExtractionError("ZIP_MEMBER_LIMIT_OR_DUPLICATE")
            xml_members = [
                i for i in infos
                if i.filename in ("ppt/presentation.xml", "ppt/_rels/presentation.xml.rels")
                or re.fullmatch(r"ppt/slides/slide[1-9][0-9]*\.xml", i.filename)
            ]
            if (any(i.file_size > _MAX_XML for i in xml_members)
                    or sum(i.file_size for i in xml_members) > _MAX_TOTAL_XML):
                raise PptxCertificationExtractionError("XML_SIZE_LIMIT")
            paths = _slide_paths(archive)
            if (set(page_texts) != set(range(1, len(paths) + 1))
                    or any(type(key) is not int for key in page_texts)
                    or any(not isinstance(text, str) for text in page_texts.values())):
                raise PptxCertificationExtractionError("SLIDE_PAGE_MISMATCH")
            result: list[NativeCertification] = []
            cell_count = 0
            for page_no, path in enumerate(paths, 1):
                root = _parse_xml(archive.read(path))
                if root.tag != f"{_P}sld" or root.get("show", "1") not in ("1", "true"):
                    raise PptxCertificationExtractionError("HIDDEN_OR_INVALID_SLIDE")
                table_index = 0
                for frame in root.findall(f".//{_P}graphicFrame"):
                    table = frame.find(f".//{_A}tbl")
                    if table is None:
                        continue
                    table_index += 1
                    props = frame.find(f"{_P}nvGraphicFramePr/{_P}cNvPr")
                    if props is not None and _true(props.get("hidden")):
                        continue
                    width = len(table.findall(f"{_A}tblGrid/{_A}gridCol"))
                    rows = table.findall(f"{_A}tr")
                    cell_count += sum(len(row.findall(f"{_A}tc")) for row in rows)
                    if cell_count > _MAX_CELLS:
                        raise PptxCertificationExtractionError("CELL_LIMIT")
                    # Do not treat cells inside a recognized project inventory
                    # as person-level key/value fields.
                    header_cells = {
                        _label(_cell_text(cell))
                        for row in rows[:3] for cell in row.findall(f"{_A}tc")
                    }
                    if header_cells & _PROJECT_TITLE and header_cells & _PROJECT_FIELDS:
                        continue
                    for row_index, row in enumerate(rows):
                        logical = _logical_cells(row, width)
                        if logical is None:
                            continue
                        for idx, (label_col, label_text) in enumerate(logical[:-1]):
                            if _label(label_text) not in _LABELS:
                                continue
                            value_col, value = logical[idx + 1]
                            names = _names(value)
                            quotes = [_literal_quote(n, page_texts[page_no]) for n in names]
                            if not names or not all(quotes):
                                continue
                            for item_index, (name, quote) in enumerate(zip(names, quotes, strict=True)):
                                assert quote is not None
                                result.append(NativeCertification(
                                    name, document_id, page_no, quote, table_index,
                                    row_index, label_col, value_col, item_index,
                                ))
            return tuple(result)
    except (zipfile.BadZipFile, KeyError, RuntimeError, OSError, NotImplementedError) as exc:
        raise PptxCertificationExtractionError("INVALID_PACKAGE") from exc
