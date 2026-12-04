"""V42-D4: conservative source-authoritative DOCX project assembly.

Only complete, explicitly identified SKILL INVENTORY tables whose every row
has independently verified original-page evidence are eligible. The LLM may
enrich relations; it cannot add roots or overwrite native scalar fields.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping

from app.ai.schemas.profile_candidate import (
    CodeRefCandidate, ProfileCandidateDocument, ProjectCandidate, SourceRef,
)
from app.modules.analysis.docx_native_project_inventory import (
    NativeProjectRow, extract_native_project_tables,
)
from app.modules.analysis.docx_career_project_table import original_page_body


def _compact(text: str | None) -> str:
    return "".join((text or "").split())


def _quote(text: str, value: str) -> str | None:
    """Unique contiguous original substring, tolerating PDF whitespace only."""
    key = _compact(value)
    if not key:
        return None
    indexes = [i for i, ch in enumerate(text) if not ch.isspace()]
    compact = "".join(text[i] for i in indexes)
    start = compact.find(key)
    if start < 0 or compact.find(key, start + 1) >= 0:
        return None
    return text[indexes[start]:indexes[start + len(key) - 1] + 1]


def _terminal_day_digit_loss_hit(
    row: NativeProjectRow, *,
    section: Mapping[int, str],
    original_pages: Mapping[int, str],
    prompt_pages: Mapping[int, str],
) -> list[tuple[int, str]] | None:
    """V42-D5B: tolerate one missing terminal day digit in PDF extraction.

    The authoritative period remains the native OOXML value. This is not
    fuzzy date matching: the complete start date, separator, and all other
    end-date characters must match. Require a unique complete project title
    and unique period fragments in the inventory, on the same page. Never
    manufacture a full-date Evidence quote from the shortened page text.
    """
    if row.period_requires_review or not row.start_date or not row.end_date:
        return None
    period = _compact(row.period_raw)
    # Narrow initial scope: the reproduced full-day dotted range.
    match = re.fullmatch(
        r"(\d{4}\.\d{2}\.\d{2})~(\d{4}\.\d{2}\.\d{2})", period
    )
    if not match:
        return None
    start, end = match.groups()
    shortened = period[:-1]
    short_end = end[:-1]
    title = _compact(row.project_name_raw)
    if row.title_requires_review or not title:
        return None
    # If the complete ending date is present anywhere, do not reinterpret
    # another shorter occurrence as a rendering loss.
    if any(end in _compact(text) for text in original_pages.values()):
        return None
    compact_section = {n: _compact(text) for n, text in section.items()}
    if (
        sum(text.count(title) for text in compact_section.values()) != 1
        or sum(text.count(start) for text in compact_section.values()) != 1
        or sum(text.count(short_end) for text in compact_section.values()) != 1
    ):
        return None
    for n, text in compact_section.items():
        # Reject a different full day (e.g. ...31), a longer numeric token,
        # or any extra characters inside the range.
        pattern = rf"(?<!\d){re.escape(shortened)}(?!\d)"
        if not re.search(pattern, text):
            continue
        if not re.search(pattern, _compact(prompt_pages.get(n, ""))):
            continue
        quote = _quote(section[n], row.project_name_raw)
        if quote and quote in prompt_pages.get(n, ""):
            return [(n, quote)]
    return None


def _month(value: str | None) -> str | None:
    match = re.fullmatch(r"(\d{4})[./-](\d{1,2})(?:[./-]\d{1,2})?", (value or "").strip())
    if not match:
        return None
    year, month = map(int, match.groups())
    if not 1 <= month <= 12:
        return None
    return f"{year:04d}.{month:02d}"


@dataclass(frozen=True)
class BoundProjectRow:
    row: NativeProjectRow
    refs: tuple[SourceRef, ...]
    period_evidence_tail_loss: bool = False


@dataclass(frozen=True)
class NativeDocxProjectAuthority:
    document_id: str
    rows: tuple[BoundProjectRow, ...]
    original_pages: Mapping[int, str]
    prompt_pages: Mapping[int, str]

    def _matches(self, row: NativeProjectRow, project: ProjectCandidate) -> bool:
        return (
            _compact(project.project_name) == _compact(row.project_name_raw)
            and _compact(project.customer_name) == _compact(row.customer_raw)
            and _month(project.start_date) == row.start_date
            and _month(project.end_date) == row.end_date
            and (not project.start_date or row.start_date is not None)
            and (not project.end_date or row.end_date is not None)
        )

    def _relations(self, bound: BoundProjectRow, values: list[CodeRefCandidate]) -> list[CodeRefCandidate]:
        # Keep only normalized coded relations with literal, row-local evidence.
        # Never attach a code solely because it appeared elsewhere on a page.
        cells = tuple(_compact(cell) for cell in bound.row.source_cells)
        pages = {ref.page_no for ref in bound.refs}
        output: list[CodeRefCandidate] = []
        seen: set[str] = set()
        for relation in values:
            if not relation.code or relation.code in seen:
                continue
            refs = []
            for ref in relation.source_refs:
                quote = (ref.quote_text or "").strip()
                key = _compact(quote)
                if (
                    ref.document_id == self.document_id
                    and ref.page_no is not None and ref.page_no in pages
                    and len(key) >= 2
                    and any(key in cell for cell in cells)
                    and quote in self.original_pages.get(ref.page_no, "")
                    and quote in self.prompt_pages.get(ref.page_no, "")
                ):
                    refs.append(ref)
            if refs:
                output.append(CodeRefCandidate(code=relation.code, source_refs=refs))
                seen.add(relation.code)
        return output

    def assemble(self, extracted: ProfileCandidateDocument) -> ProfileCandidateDocument:
        projects = []
        for bound in self.rows:
            row = bound.row
            matches = [p for p in extracted.projects if self._matches(row, p)]
            enrichment = matches[0] if len(matches) == 1 else None
            fields = {}
            if enrichment is not None:
                for field in ("jobs", "skills", "expertise", "business_domains", "customer_types"):
                    fields[field] = self._relations(bound, getattr(enrichment, field))
            projects.append(ProjectCandidate(
                project_name=row.project_name_raw,
                customer_name=row.customer_raw or None,
                start_date=row.start_date, end_date=row.end_date,
                responsibilities=row.duty_raw or row.role_raw or None,
                source_refs=list(bound.refs), **fields,
            ))
        return extracted.model_copy(update={"projects": projects})

    def preserves_roots(self, candidate: ProfileCandidateDocument) -> bool:
        if len(candidate.projects) != len(self.rows):
            return False
        return all(
            p.project_name == b.row.project_name_raw
            and p.customer_name == (b.row.customer_raw or None)
            and p.start_date == b.row.start_date and p.end_date == b.row.end_date
            and p.responsibilities == (b.row.duty_raw or b.row.role_raw or None)
            and all(ref in p.source_refs for ref in b.refs)
            for p, b in zip(candidate.projects, self.rows, strict=True)
        )

    def review_indexes(self) -> set[int]:
        return {i for i, bound in enumerate(self.rows)
                if (bound.row.title_requires_review
                    or bound.row.period_requires_review
                    or bound.period_evidence_tail_loss)}

    def metadata(self) -> dict:
        return {
            "mode": "SKILL_INVENTORY_NATIVE_DOCX",
            "row_count": len(self.rows),
            "review_row_count": len(self.review_indexes()),
            "rows": [
                {"candidate_index": i, "table_index": b.row.table_index,
                 "row_index": b.row.row_index, "period_raw": b.row.period_raw,
                 "title_requires_review": b.row.title_requires_review,
                 "period_requires_review": (
                     b.row.period_requires_review or b.period_evidence_tail_loss
                 ),
                 **({"period_evidence_tail_loss": True}
                    if b.period_evidence_tail_loss else {})}
                for i, b in enumerate(self.rows)
            ],
        }


def bind_native_docx_project_authority(
    docx_bytes: bytes, *, document_id: str,
    original_pages: Mapping[int, str], prompt_pages: Mapping[int, str],
    max_quote_chars: int = 400,
) -> NativeDocxProjectAuthority | None:
    tables = extract_native_project_tables(docx_bytes)
    if len(tables) != 1 or not tables[0].complete:
        return None
    table = tables[0]
    # A recognized table alone does not prove that it is the only project
    # section. Initial opt-in scope requires the explicit inventory heading.
    pages = {n: original_page_body(text) for n, text in original_pages.items()}
    if not pages or set(pages) != set(prompt_pages):
        return None
    headings = [n for n, body in pages.items() if "SKILLINVENTORY" in _compact(body).upper()]
    if len(headings) != 1:
        return None
    first = headings[0]
    header = _compact(pages[first])
    if not all(label in header for label in ("프로젝트명", "참여기간", "고객사", "역할", "업무내용")):
        return None
    # Restrict matching to the inventory pages (not earlier employment summaries).
    if sorted(pages) != list(range(1, max(pages) + 1)):
        return None
    section = {n: text for n, text in pages.items() if n >= first}
    heading_match = re.search(r"SKILL\s*INVENTORY", section[first], re.I)
    if heading_match is None:
        return None
    section[first] = section[first][heading_match.end():]
    bound: list[BoundProjectRow] = []
    identities: set[tuple] = set()
    for row in table.rows:
        identity = (_compact(row.project_name_raw), _compact(row.customer_raw),
                    row.start_date, row.end_date)
        if identity in identities:
            return None
        identities.add(identity)
        hits: list[list[tuple[int, str]]] = []
        for n, text in section.items():
            if row.period_raw and _quote(text, row.period_raw) is None:
                continue
            q = _quote(text, row.project_name_raw)
            if q:
                hits.append([(n, q)])
        if not hits and row.period_raw:
            # One native title can be split at a page boundary. Require its
            # prefix + period on one page and exact suffix at the next start.
            words = row.project_name_raw.split()
            for n, text in section.items():
                following = section.get(n + 1, "")
                if not following or _quote(text, row.period_raw) is None:
                    continue
                for cut in range(len(words) - 1, 0, -1):
                    prefix, suffix = " ".join(words[:cut]), " ".join(words[cut:])
                    if len(_compact(prefix)) < 8 or len(_compact(suffix)) < 5:
                        continue
                    p, q = _quote(text, prefix), _quote(following, suffix)
                    if p and q and _compact(following).startswith(_compact(suffix)):
                        hits.append([(n, p), (n + 1, q)])
                        break
        period_evidence_tail_loss = False
        if not hits:
            fallback = _terminal_day_digit_loss_hit(
                row, section=section, original_pages=pages,
                prompt_pages=prompt_pages,
            )
            if fallback is not None:
                hits.append(fallback)
                period_evidence_tail_loss = True
        if len(hits) != 1:
            return None
        refs = []
        for n, quote in hits[0]:
            if not quote or len(quote) > min(500, max_quote_chars) or quote not in prompt_pages[n]:
                return None
            refs.append(SourceRef(document_id=document_id, page_no=n, quote_text=quote))
        bound.append(BoundProjectRow(row, tuple(refs), period_evidence_tail_loss))
    return NativeDocxProjectAuthority(document_id, tuple(bound), pages, dict(prompt_pages))
