"""Conservative post-extraction guards for clearly misplaced candidate values.

Run only on newly extracted candidates, before Diff creation. Never changes
Confirmed data or existing analysis runs, and never infers missing facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable

from app.ai.schemas.profile_candidate import (
    CertificationCandidate,
    EducationCandidate,
    EmploymentCandidate,
    ProfileCandidateDocument,
    ProjectCandidate,
    SourceRef,
)
from app.core.person_name import is_korean_person_name, person_name_match_key
from app.modules.analysis.confirm_dates import (
    is_ongoing_end_marker,
    parse_partial_date,
)
from app.modules.analysis.diff_engine import dates_compatible, parse_date_parts


# One plain mailbox, not an address/phone/name/collection pasted into email.
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+"
)

# Total career length belongs in career_document_value, never employment_type.
_CAREER_DURATION_RE = re.compile(
    r"(?:총\s*)?(?:경력\s*:?\s*)?"
    r"(?:\d+\s*년(?:\s*\d+\s*개월)?|\d+\s*개월)"
)

# NOTE: Do NOT treat 소속회사 as an employment section/row marker. KOSA
# 기술경력 / 프로젝트 수행 tables use 소속회사 + 참여기간 columns; matching
# them as 근무경력 flips sticky section context and fabricates employers.
_EMPLOYMENT_SECTION_RE = re.compile(
    r"근무경력|재직기간|경력사항|직장명|근무처|근무기관|재직회사|"
    r"회사명\s*기간\s*직위|최종직급|입사\s*일|퇴사\s*일"
)
_PROJECT_SECTION_RE = re.compile(
    r"프로젝트\s*수행내역|프로젝트\s*수행\s*경력|프로젝트\s*경력|기술경력|"
    r"수행내역|참여사업|수행사업|"
    r"경력기술서|경력기술|발주처|발주기관|고객사|사업명|수행역할|업무내용|"
    r"수행\s*프로젝트|참여기간"
)
_PROJECT_ROW_RE = re.compile(
    r"발주처|발주기관|고객사|사업명|프로젝트\s*수행|수행내역|정보화|"
    r"시스템\s*구축|BIA|BCP|이전통합|참여기간|소속회사"
)
# Participation tables include 소속회사/직위 columns, but their rows are
# projects, not employer-history dates. Require this explicit source heading
# before dropping a malformed v25 employer candidate.
_PROJECT_PARTICIPATION_TABLE_RE = re.compile(
    r"프로젝트\s*수행\s*(?:경력|내역)|기술경력|"
    r"(?:참여기간|사업명|사\s*업\s*명).*?(?:발주처|소속회사)",
    re.DOTALL,
)
_PROJECT_ROLE_AS_END_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:PM|PL)(?![A-Za-z])"
)
# Bare "프로젝트" alone is too weak for row classification — it often appears
# as the start of a following section header on collapsed KOSA lines.
_EMPLOYMENT_ROW_RE = re.compile(
    r"근무경력|재직기간|직장명|근무처|근무기관|재직회사|"
    r"회사명|최종직급|담당업무|직위|재직"
)
# Avoid bare "전공"/"학위" — they appear inside majors like 유전공학.
_EDUCATION_SECTION_RE = re.compile(
    r"학력사항|교육사항|학력|학교명|전공\s*명|학위\s*명|입학\s*일|졸업\s*일"
)
_CERT_SECTION_RE = re.compile(
    r"자격증|자격면허|자격\s*사항|자격명|취득일|발급기관|면허"
)
# Shape cue for certification titles (not used as fuzzy match / distance).
_CERT_NAME_SHAPE_RE = re.compile(
    r"(기사|기술사|산업기사|기능사|프로그래머|관리사|감리사)"
)
_CERT_HEADER_ONLY_RE = re.compile(
    r"^(자격증|자격면허|자격\s*사항|자격명|취득일|발급기관|면허)$"
)
_DATE_TOKEN_RE = re.compile(
    r"(?:19|20)\d{2}[./\-]\d{1,2}(?:[./\-]\d{1,2})?"
)
# Known KOSA/OCR confusions only — never general string similarity.
_CERT_OCR_CANONICAL: tuple[tuple[str, str], ...] = (
    ("경보처리기사", "정보처리기사"),
    ("전자계산기조작용용기사", "전자계산기조직응용기사"),
)
_DATE_RANGE_RE = re.compile(
    rf"(?P<start>{_DATE_TOKEN_RE.pattern})"
    r"\s*[~\-–—至到]\s*"
    rf"(?P<end>현재|재직\s*중|재직중|Present|PRESENT|{_DATE_TOKEN_RE.pattern})",
    re.IGNORECASE,
)
# Unparseable multi-value end_date → diff REVIEW. Both alternatives stay visible
# for humans; we never overwrite with a chosen calendar date.
_EMPLOYMENT_END_CONFLICT_SEP = " / "
_ONGOING_END_KEYS = frozenset({"현재", "재직중", "present"})
_PROFILE_LIKE_DOC_TYPES = frozenset(
    {"DOC-PROFILE", "DOC-RESUME", "DOC-CAREER"}
)
# DOCX employer-table column headers (not company-name cells).
_EMPLOYMENT_HEADER_CELL_RE = re.compile(
    r"^(?:회사명|기간|직위|담당업무|근무처|직장명|소속회사|근무기관|재직회사|"
    r"최종직급|입사\s*일|퇴사\s*일|근무경력|재직기간|경력사항)$"
)
# Korean corporate forms: leading/trailing on folded Hangul/token text.
_CORP_SUFFIX_KO_RE = re.compile(
    r"(?:주식회사|유한책임회사|유한회사|\(주\)|㈜|\(유\)|\(사\))$"
)
_CORP_PREFIX_KO_RE = re.compile(
    r"^(?:주식회사|유한책임회사|유한회사|\(주\)|㈜|\(유\)|\(사\))"
)
# English corporate forms: independent trailing tokens only (not Zinc→Z).
_CORP_SUFFIX_EN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:co\.?,?\s*ltd\.?|corp\.?|inc\.?|llc\.?)\s*$"
)


@dataclass(frozen=True)
class _ContextSpan:
    doc_id: str
    page_no: int
    section: str
    text: str
    doc_type: str | None


def _key(value: str | None) -> str | None:
    if not value:
        return None
    folded = "".join(value.split()).casefold()
    return folded or None


def _fold(value: str) -> str:
    return "".join(ch for ch in value if not ch.isspace())


def _no_independent_project_details(project: ProjectCandidate) -> bool:
    # A customer label alone is not a separate project when another actual
    # project already identifies it as its customer. Never drop dated/detail rows.
    return not any(
        (
            project.start_date,
            project.end_date,
            project.responsibilities,
            project.project_summary,
            project.jobs,
            project.skills,
            project.expertise,
            project.business_domains,
            project.customer_types,
        )
    )


def _normalize_date_token(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if text.casefold() in {"현재", "재직중", "재직 중", "present"}:
        return text.replace(" ", "")
    parts = parse_date_parts(text.replace(".", "-").replace("/", "-"))
    if parts is None:
        return text
    year, month, day = parts
    if month is None:
        return f"{year:04d}"
    if day is None:
        return f"{year:04d}.{month:02d}"
    return f"{year:04d}.{month:02d}.{day:02d}"


def _employment_end_conflict_token(a: str, b: str) -> str:
    parts: list[str] = []
    for raw in (a, b):
        text = (raw or "").strip()
        if not text:
            continue
        if _EMPLOYMENT_END_CONFLICT_SEP in text:
            parts.extend(
                p.strip()
                for p in text.split(_EMPLOYMENT_END_CONFLICT_SEP)
                if p.strip()
            )
        else:
            parts.append(text)
    unique = sorted(dict.fromkeys(parts), key=lambda s: s.casefold())
    return _EMPLOYMENT_END_CONFLICT_SEP.join(unique)


def _is_company_continue_char(ch: str) -> bool:
    """Letter/Hangul that can extend a company token (digits/punct do not)."""
    if "가" <= ch <= "힣":
        return True
    return ch.isalpha()


def _line_has_company(line: str, company: str) -> bool:
    """True when company appears as a bounded token (KT ⊄ SKT).

    Boundaries are checked on the original line so section headers like
    ``학력 한림대학교`` do not glue into one Hangul run after space-folding.
    Digits after the name remain valid (dates). A space-folded fallback still
    allows ``피엔드티 컨설팅`` ↔ ``피엔드티컨설팅`` when letter-bounded.
    """
    needle = company.strip()
    if not needle:
        return False
    esc = re.escape(needle)
    # Letter/Hangul boundaries; digits after the token are allowed (dates).
    if re.search(rf"(?<![0-9A-Za-z가-힣]){esc}(?![A-Za-z가-힣])", line):
        return True
    folded_needle = _fold(needle)
    folded_line = _fold(line)
    if not folded_needle or folded_needle not in folded_line:
        return False
    # Fallback only when needle itself contains whitespace that folding removes.
    if not any(ch.isspace() for ch in needle):
        return False
    start = 0
    while True:
        idx = folded_line.find(folded_needle, start)
        if idx < 0:
            return False
        before_ok = idx == 0 or not _is_company_continue_char(
            folded_line[idx - 1]
        )
        after_idx = idx + len(folded_needle)
        after_ok = (
            after_idx >= len(folded_line)
            or not _is_company_continue_char(folded_line[after_idx])
        )
        if before_ok and after_ok:
            return True
        start = idx + 1


def _classify_span(text: str, *, section: str, doc_type: str | None = None) -> str:
    """Classify with sticky context; only KOSA technical headers get an override."""
    has_participation = bool(_PROJECT_PARTICIPATION_TABLE_RE.search(text))
    has_emp_section = bool(_EMPLOYMENT_SECTION_RE.search(text))
    has_proj_section = bool(_PROJECT_SECTION_RE.search(text))
    has_emp_row = bool(_EMPLOYMENT_ROW_RE.search(text))
    has_proj_row = bool(_PROJECT_ROW_RE.search(text))

    # Participation / 기술경력 tables win over any 소속회사-like residue.
    if has_participation:
        return "project"
    # Explicit section headers win; mixed supply of both stays sticky-driven.
    if has_proj_section and not has_emp_section:
        return "project"
    if has_emp_section and not has_proj_section:
        # A generic column header (회사명/입사일/퇴사일) can appear in
        # misread KOSA technical-history tables. Sticky project context
        # remains authoritative unless a real employment-section heading
        # is present. The source span classifier supplies that context.
        if (
            section == "project"
            and (doc_type or "").strip().upper() == "DOC-KOSA"
            and not re.search(
                r"근\s*무\s*경\s*력|재\s*직\s*기\s*간|경\s*력\s*사\s*항",
                text,
            )
        ):
            return "project"
        return "employment"
    if has_proj_section and has_emp_section:
        return "project"
    if section == "project":
        return "project"
    if has_proj_row and not has_emp_row and not has_emp_section:
        return "project"
    if has_emp_row or section == "employment":
        # Dates / employer-table rows inside an employer section count.
        return "employment"
    # Unknown + date alone is never employment evidence (KOSA p2~3 project
    # rows often lack headers; treating dates as employers causes mix-ins).
    return "ambiguous"


def _extract_range_dates(line: str) -> list[tuple[str | None, str | None]]:
    out: list[tuple[str | None, str | None]] = []
    for match in _DATE_RANGE_RE.finditer(line):
        out.append(
            (
                _normalize_date_token(match.group("start")),
                _normalize_date_token(match.group("end")),
            )
        )
    return out


def _default_page_section(doc_type: str | None, page_no: int) -> str:
    """Document/page prior when explicit section headers are absent."""
    dtype = (doc_type or "").strip().upper()
    if dtype in _PROFILE_LIKE_DOC_TYPES:
        # Typical career DOCX: p1 employer table, later pages project history.
        return "employment" if page_no <= 1 else "project"
    if dtype == "DOC-KOSA":
        # KOSA p2+ continues 수행내역 even when the header is omitted.
        return "unknown" if page_no <= 1 else "project"
    return "unknown"


def _split_collapsed_line(line: str, *, page_section: str) -> list[tuple[str, str]]:
    """Split KOSA-style collapsed lines into section-tagged spans."""
    # Collect (start, end, section), keep longest-leftmost non-overlapping markers
    # so "프로젝트 수행내역" is not chopped into a trailing bare "프로젝트" stub.
    raw: list[tuple[int, int, str]] = []
    for match in _EMPLOYMENT_SECTION_RE.finditer(line):
        raw.append((match.start(), match.end(), "employment"))
    for match in _PROJECT_SECTION_RE.finditer(line):
        raw.append((match.start(), match.end(), "project"))
    if not raw:
        return [(page_section, line)]
    raw.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    markers: list[tuple[int, int, str]] = []
    for start, end, section in raw:
        if markers and start < markers[-1][1]:
            continue
        markers.append((start, end, section))
    spans: list[tuple[str, str]] = []
    if markers[0][0] > 0:
        spans.append((page_section, line[: markers[0][0]].strip()))
    for index, (start, _end, section) in enumerate(markers):
        cut = markers[index + 1][0] if index + 1 < len(markers) else len(line)
        piece = line[start:cut].strip()
        if piece:
            spans.append((section, piece))
    return [(section, text) for section, text in spans if text]


def _iter_context_spans(
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
) -> Iterable[_ContextSpan]:
    if not page_texts:
        return
    type_map = document_type_by_id or {}
    # Carry explicit section sticky across later unknown pages of the same doc
    # (e.g. KOSA p1 ends in 수행내역 → headerless p2/p3 stay project).
    sticky_by_doc: dict[str, str] = {}
    ordered = sorted(
        page_texts.items(),
        key=lambda item: (str(item[0][0]), int(item[0][1])),
    )
    for (doc_id, page_no), text in ordered:
        doc_key = str(doc_id)
        doc_type = type_map.get(doc_key)
        page_section = _default_page_section(doc_type, int(page_no))
        if page_section == "unknown":
            sticky = sticky_by_doc.get(doc_key, "unknown")
        else:
            sticky = page_section
        raw_text = str(text or "")
        lines = raw_text.splitlines() or ([raw_text] if raw_text.strip() else [])
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            for section_hint, span_text in _split_collapsed_line(
                line, page_section=sticky
            ):
                # Prefer 기술경력 / 참여기간 participation tables over employment
                # sticky so 소속회사 columns never re-open 근무경력 context.
                if _PROJECT_PARTICIPATION_TABLE_RE.search(
                    span_text
                ) or _PROJECT_SECTION_RE.search(span_text):
                    sticky = "project"
                    section = "project"
                elif _EMPLOYMENT_SECTION_RE.search(span_text):
                    # KOSA 기술경력 can contain a table header such as
                    # "회사명 | 입사일 | 퇴사일 | 근무기간". A generic column
                    # label must not re-open employment after 기술경력.
                    # Only an explicit work-history section may do so.
                    explicit_work_section = bool(
                        re.search(r"근\s*무\s*경\s*력|재\s*직\s*기\s*간|경\s*력\s*사\s*항", span_text)
                    )
                    if (
                        (doc_type or "").strip().upper() == "DOC-KOSA"
                        and sticky == "project"
                        and not explicit_work_section
                    ):
                        section = "project"
                    else:
                        sticky = "employment"
                        section = "employment"
                else:
                    section = section_hint if section_hint != "unknown" else sticky
                yield _ContextSpan(
                    doc_id=doc_key,
                    page_no=int(page_no),
                    section=section,
                    text=span_text,
                    doc_type=doc_type,
                )
        if sticky != "unknown":
            sticky_by_doc[doc_key] = sticky


def _is_ongoing_end(value: str | None) -> bool:
    text = (value or "").strip().casefold().replace(" ", "")
    return text in _ONGOING_END_KEYS


def _linked_source_ends(
    emp_dates: list[tuple[str | None, str | None]],
    *,
    candidate_start: str | None,
) -> list[str]:
    """Ends from employer-table ranges whose start matches the candidate start."""
    start = (candidate_start or "").strip()
    if not start:
        return []
    ends: list[str] = []
    for src_start, src_end in emp_dates:
        if not src_start or not src_end or _is_ongoing_end(src_end):
            continue
        if not dates_compatible(start, src_start):
            continue
        ends.append(src_end)
    return ends


def _unique_incompatible_ends(ends: list[str]) -> list[str]:
    """Collapse precision-compatible ends; return mutually incompatible set."""
    unique: list[str] = []
    for end in ends:
        matched = False
        for i, kept in enumerate(unique):
            if dates_compatible(end, kept):
                score_new = sum(ch.isdigit() for ch in end) + end.count(".")
                score_old = sum(ch.isdigit() for ch in kept) + kept.count(".")
                if score_new > score_old:
                    unique[i] = end
                matched = True
                break
        if not matched:
            unique.append(end)
    return unique


@dataclass(frozen=True)
class _KosaExactEmploymentPeriod:
    """One exact-day KOSA employment-section period for a single employer."""

    doc_id: str
    page_no: int
    quote_text: str
    start: str
    end: str

    @property
    def key(self) -> tuple[str, int, str, str, str]:
        return (
            self.doc_id,
            self.page_no,
            self.start,
            self.end,
            _fold(self.quote_text),
        )


def _exact_calendar_day(token: str | None) -> date | None:
    """Return a calendar date only for exact YYYY.MM.DD (or -/ /) tokens."""
    text = (token or "").strip()
    if not text:
        return None
    parts = parse_date_parts(text.replace(".", "-").replace("/", "-"))
    if parts is None:
        return None
    year, month, day = parts
    if month is None or day is None:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _collect_kosa_exact_day_employment_periods(
    spans: list[_ContextSpan],
    *,
    company: str,
) -> list[_KosaExactEmploymentPeriod]:
    """Independent same-company exact-day periods from KOSA 근무경력 only.

    Project/수행내역 spans are never used. Ambiguous multi-range lines are
    skipped. Company match is conservative (``_company_match_key`` / bounded).
    """
    raw = (company or "").strip()
    stem = _company_match_key(raw)
    if not raw or not stem:
        return []
    out: list[_KosaExactEmploymentPeriod] = []
    seen: set[tuple[str, int, str, str, str]] = set()
    for span in spans:
        if (span.doc_type or "").strip().upper() != "DOC-KOSA":
            continue
        if _classify_span(span.text, section=span.section, doc_type=span.doc_type) != "employment":
            continue
        if not _span_matches_employment_company(span.text, raw=raw, stem=stem):
            continue
        ranges = _extract_range_dates(span.text)
        if len(ranges) != 1:
            continue
        start_tok, end_tok = ranges[0]
        if (
            _exact_calendar_day(start_tok) is None
            or _exact_calendar_day(end_tok) is None
        ):
            continue
        assert start_tok is not None and end_tok is not None
        start_d = _exact_calendar_day(start_tok)
        end_d = _exact_calendar_day(end_tok)
        assert start_d is not None and end_d is not None
        if end_d < start_d:
            continue
        quote = span.text.strip()
        if len(quote) > 500:
            quote = quote[:500]
        period = _KosaExactEmploymentPeriod(
            doc_id=span.doc_id,
            page_no=span.page_no,
            quote_text=quote,
            start=_normalize_date_token(start_tok) or start_tok,
            end=_normalize_date_token(end_tok) or end_tok,
        )
        if period.key in seen:
            continue
        seen.add(period.key)
        out.append(period)
    return out


def _contiguous_kosa_chain_from_start(
    periods: list[_KosaExactEmploymentPeriod],
    *,
    candidate_start: str | None,
) -> list[_KosaExactEmploymentPeriod] | None:
    """Build a ≥2-segment day-contiguous chain that starts at candidate_start.

    All periods must share one ``doc_id`` (same KOSA document). Contiguity
    requires ``prev.end + 1 day == next.start``. Gaps, overlaps, or branching
    next segments refuse resolution. Cross-document linking is never allowed.
    """
    start_day = _exact_calendar_day(candidate_start)
    if start_day is None or len(periods) < 2:
        return None
    doc_ids = {period.doc_id for period in periods}
    if len(doc_ids) != 1:
        return None

    def _sort_key(period: _KosaExactEmploymentPeriod) -> tuple[date, date]:
        start = _exact_calendar_day(period.start)
        end = _exact_calendar_day(period.end)
        assert start is not None and end is not None
        return (start, end)

    ordered = sorted(periods, key=_sort_key)
    anchors = [p for p in ordered if _exact_calendar_day(p.start) == start_day]
    if len(anchors) != 1:
        return None
    chain = [anchors[0]]
    remaining = [p for p in ordered if p.key != anchors[0].key]
    while remaining:
        last_end = _exact_calendar_day(chain[-1].end)
        assert last_end is not None
        expect = last_end + timedelta(days=1)
        nxt_matches = [
            p for p in remaining if _exact_calendar_day(p.start) == expect
        ]
        if not nxt_matches:
            break
        if len(nxt_matches) != 1:
            return None
        nxt = nxt_matches[0]
        chain.append(nxt)
        remaining = [p for p in remaining if p.key != nxt.key]
    if len(chain) < 2:
        return None
    return chain


def _leftover_kosa_periods_conflict_with_chain(
    chain: list[_KosaExactEmploymentPeriod],
    periods: list[_KosaExactEmploymentPeriod],
) -> bool:
    """True when a non-chain same-company period overlaps or branches the chain.

    Unrelated earlier/later careers that do not touch the chain span are OK.
    """
    if not chain:
        return True
    chain_keys = {period.key for period in chain}
    chain_start = _exact_calendar_day(chain[0].start)
    chain_end = _exact_calendar_day(chain[-1].end)
    if chain_start is None or chain_end is None:
        return True
    segment_starts = {
        day
        for period in chain
        if (day := _exact_calendar_day(period.start)) is not None
    }
    for period in periods:
        if period.key in chain_keys:
            continue
        start = _exact_calendar_day(period.start)
        end = _exact_calendar_day(period.end)
        if start is None or end is None:
            continue
        # Overlap with the resolved chain span (inclusive).
        if start <= chain_end and end >= chain_start:
            return True
        # Duplicate / branch at a chain segment start.
        if start in segment_starts:
            return True
    return False


def _end_date_conflict_alternatives(
    candidate_end: str | None,
    linked_ends: list[str],
) -> list[str]:
    """Collect distinct end tokens that participate in a conflict decision."""
    alts: list[str] = []
    cand = (candidate_end or "").strip()
    if cand and _EMPLOYMENT_END_CONFLICT_SEP in cand:
        alts.extend(
            part.strip()
            for part in cand.split(_EMPLOYMENT_END_CONFLICT_SEP)
            if part.strip()
        )
    elif cand and not _is_ongoing_end(cand):
        alts.append(cand)
    for raw in linked_ends:
        text = (raw or "").strip()
        if text and not _is_ongoing_end(text):
            alts.append(text)
    unique: list[str] = []
    seen: set[str] = set()
    for alt in alts:
        normalized = _normalize_date_token(alt) or alt
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(normalized)
    return unique


def _alternatives_explained_by_kosa_chain(
    alternatives: list[str],
    chain: list[_KosaExactEmploymentPeriod],
) -> bool:
    """True when every alternative is a verified chain segment end."""
    chain_ends = {
        (_normalize_date_token(period.end) or period.end).casefold()
        for period in chain
    }
    if not alternatives:
        return False
    for alt in alternatives:
        key = (_normalize_date_token(alt) or alt).casefold()
        if key not in chain_ends:
            return False
    return True


def _try_resolve_kosa_contiguous_employment_end(
    *,
    company: str,
    candidate_start: str | None,
    candidate_end: str | None,
    linked_ends: list[str],
    spans: list[_ContextSpan],
) -> tuple[str, list[SourceRef]] | None:
    """Resolve end_date to the final contiguous KOSA period end when safe.

    Only same-document, same-company, exact-day, end+1=next.start KOSA
    근무경력 chains qualify. Leftover same-company periods that overlap or
    branch the chain (including other KOSA documents) keep REVIEW. Existing
    conflict tokens are eligible when every alternative is a chain segment end.
    """
    periods = _collect_kosa_exact_day_employment_periods(spans, company=company)
    by_doc: dict[str, list[_KosaExactEmploymentPeriod]] = {}
    for period in periods:
        by_doc.setdefault(period.doc_id, []).append(period)

    candidate_chains: list[list[_KosaExactEmploymentPeriod]] = []
    for doc_periods in by_doc.values():
        chain = _contiguous_kosa_chain_from_start(
            doc_periods, candidate_start=candidate_start
        )
        if chain is None:
            continue
        if _leftover_kosa_periods_conflict_with_chain(chain, doc_periods):
            continue
        candidate_chains.append(chain)

    # Exactly one same-document chain; never stitch across KOSA documents.
    if len(candidate_chains) != 1:
        return None
    chain = candidate_chains[0]
    # Other-document same-company periods that overlap/branch block resolve.
    if _leftover_kosa_periods_conflict_with_chain(chain, periods):
        return None

    final_end = _normalize_date_token(chain[-1].end) or chain[-1].end
    alternatives = _end_date_conflict_alternatives(candidate_end, linked_ends)
    if alternatives:
        if not _alternatives_explained_by_kosa_chain(alternatives, chain):
            return None
    else:
        cand = (candidate_end or "").strip()
        if cand and not _is_ongoing_end(cand):
            cand_norm = (_normalize_date_token(cand) or cand).casefold()
            chain_ends = {
                (_normalize_date_token(p.end) or p.end).casefold() for p in chain
            }
            if cand_norm not in chain_ends and cand_norm != final_end.casefold():
                return None
    refs: list[SourceRef] = []
    seen: set[tuple[str, int, str]] = set()
    for period in chain:
        key = (period.doc_id, period.page_no, period.quote_text)
        if key in seen:
            continue
        seen.add(key)
        refs.append(
            SourceRef(
                document_id=period.doc_id,
                page_no=period.page_no,
                quote_text=period.quote_text,
            )
        )
    return final_end, refs


def _resolve_end_date_for_review(
    *,
    candidate_end: str | None,
    linked_ends: list[str],
) -> str | None:
    """Return REVIEW conflict token when ends disagree; never pick a winner.

    Joined unparseable tokens keep both alternatives visible and trip the
    existing employment date REVIEW path. We do not invent a chosen date.
    Contiguous KOSA chains are resolved earlier in ``_guard_employment_history``.
    """
    cand_end = (candidate_end or "").strip()
    if cand_end and _EMPLOYMENT_END_CONFLICT_SEP in cand_end:
        return cand_end
    unique_ends = _unique_incompatible_ends(linked_ends)
    if not unique_ends:
        return None
    if len(unique_ends) > 1:
        token = unique_ends[0]
        for extra in unique_ends[1:]:
            token = _employment_end_conflict_token(token, extra)
        if cand_end and all(
            not dates_compatible(cand_end, src) for src in unique_ends
        ):
            token = _employment_end_conflict_token(token, cand_end)
        return token
    source_end = unique_ends[0]
    if not cand_end:
        return None
    if dates_compatible(cand_end, source_end):
        return None
    return _employment_end_conflict_token(cand_end, source_end)


def _matches_project_customer_period(
    row: EmploymentCandidate,
    projects: list[ProjectCandidate],
) -> bool:
    """True when employment dates mirror a project row for the same customer."""
    company_key = _key(row.company_name)
    if company_key is None:
        return False
    for project in projects:
        if _key(project.customer_name) != company_key:
            continue
        if not dates_compatible(row.start_date, project.start_date):
            continue
        # End may be omitted on either side; compatible ends strengthen the hit.
        if row.end_date and project.end_date:
            if not dates_compatible(row.end_date, project.end_date):
                continue
        return True
    return False


def _matches_project_participation_period(
    row: EmploymentCandidate,
    projects: list[ProjectCandidate],
) -> bool:
    """True when employer dates are a full 참여기간 clone of some project.

    Both start and end must be present on each side and compatible. Period
    overlap alone (longer 근무경력 containing a project window, or missing
    ends) does **not** match — those rows must be preserved as employment.
    Does not require customer_name == company_name.
    """
    if not (row.start_date or "").strip() or not (row.end_date or "").strip():
        return False
    for project in projects:
        if not (project.start_date or "").strip() or not (
            project.end_date or ""
        ).strip():
            continue
        if not dates_compatible(row.start_date, project.start_date):
            continue
        if not dates_compatible(row.end_date, project.end_date):
            continue
        return True
    return False


_KOSA_PROJECT_FIELD_LABEL_RE = re.compile(
    r"^(확인|사업명|사\s*업\s*명|참여기간|수행기간|기간|발주처|발주기관|"
    r"고객사|소속회사|소속기관|직위|담당업무)\s*[:：]?\s*(.*)$"
)
_KOSA_PROJECT_STATUS_ONLY_RE = re.compile(r"^확인$")


def _iter_kosa_project_windows(
    spans: list[_ContextSpan],
) -> list[tuple[str, int, list[str]]]:
    """Group consecutive DOC-KOSA project lines on the same page.

    Multi-line VLM rows often emit one field per line
    (확인 / 사업명 / 기간 / 발주처 / 소속회사 / 직위). Same-line attestation
    misses those; windows reconnect company + period.
    """
    windows: list[tuple[str, int, list[str]]] = []
    current_key: tuple[str, int] | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf, current_key
        if current_key is not None and buf:
            windows.append((current_key[0], current_key[1], list(buf)))
        buf = []
        current_key = None

    for span in spans:
        if (span.doc_type or "").strip().upper() != "DOC-KOSA":
            flush()
            continue
        if _classify_span(span.text, section=span.section, doc_type=span.doc_type) != "project":
            flush()
            continue
        key = (span.doc_id, span.page_no)
        line = span.text.strip()
        if not line:
            continue
        if current_key != key:
            flush()
            current_key = key
        # Start a new logical row on blank-separated '확인' markers.
        if buf and _KOSA_PROJECT_STATUS_ONLY_RE.match(line):
            flush()
            current_key = key
        buf.append(line)
        # Keep windows small so unrelated rows do not merge.
        if len(buf) >= 8:
            flush()
    flush()
    return windows


def _parse_kosa_project_window_affiliation(
    lines: list[str],
) -> list[tuple[str, str, str]]:
    """Extract (company, start, end) from one multi-line project window."""
    labeled: dict[str, str] = {}
    unlabeled: list[str] = []
    for raw in lines:
        match = _KOSA_PROJECT_FIELD_LABEL_RE.match(raw.strip())
        if match:
            label = re.sub(r"\s+", "", match.group(1))
            value = (match.group(2) or "").strip()
            if label in {"소속회사", "소속기관"} and value:
                labeled["employer"] = value
            elif label in {"참여기간", "수행기간", "기간"} and value:
                labeled["period"] = value
            elif label == "확인" and value:
                unlabeled.append(value)
            continue
        if _KOSA_PROJECT_STATUS_ONLY_RE.match(raw.strip()):
            continue
        unlabeled.append(raw.strip())

    period_text = labeled.get("period") or ""
    ranges = _extract_range_dates(period_text)
    if not ranges:
        for item in unlabeled:
            ranges = _extract_range_dates(item)
            if ranges:
                break
    if not ranges:
        return []
    start, end = ranges[0]
    if not start or not end:
        return []

    company = labeled.get("employer")
    if not company:
        # Unlabeled shape: status, name, period, customer, employer, title.
        # Prefer the line after the period that looks like a company and is
        # not itself another date range.
        period_idx = None
        for idx, item in enumerate(unlabeled):
            if _extract_range_dates(item):
                period_idx = idx
                break
        if period_idx is not None:
            for item in unlabeled[period_idx + 1 :]:
                if _extract_range_dates(item):
                    continue
                if _EMPLOYMENT_HEADER_CELL_RE.match(item):
                    continue
                if len(item) < 2:
                    continue
                company = item
                # Prefer the second non-date after period (employer) when a
                # customer line precedes 소속회사.
                for later in unlabeled[period_idx + 2 :]:
                    if _extract_range_dates(later):
                        break
                    if _EMPLOYMENT_HEADER_CELL_RE.match(later):
                        continue
                    if len(later) >= 2:
                        company = later
                        break
                break
    if not company:
        return []
    return [(company, start, end)]


def _kosa_source_affiliation_periods(
    spans: list[_ContextSpan],
) -> list[tuple[str, str, str]]:
    """Strong source-only 소속회사+참여기간 hits (candidate projects optional)."""
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for _doc_id, _page_no, lines in _iter_kosa_project_windows(spans):
        for company, start, end in _parse_kosa_project_window_affiliation(lines):
            key = (_company_match_key(company) or company, start, end)
            if key in seen:
                continue
            seen.add(key)
            out.append((company, start, end))
    return out


def _kosa_project_span_attests_affiliation_period(
    row: EmploymentCandidate,
    *,
    spans: list[_ContextSpan],
) -> bool:
    """KOSA project evidence carries company + the row's period.

    Accepts same-line spans or multi-line windows (확인/사업명/기간/발주처/
    소속회사/직위). Fail-closed for non-KOSA documents.
    """
    company = (row.company_name or "").strip()
    if not company:
        return False
    if not any(
        (span.doc_type or "").strip().upper() == "DOC-KOSA" for span in spans
    ):
        return False
    # Same-line (legacy) attestation.
    for span in spans:
        if (span.doc_type or "").strip().upper() != "DOC-KOSA":
            continue
        if _classify_span(span.text, section=span.section, doc_type=span.doc_type) != "project":
            continue
        if not _line_has_company(span.text, company):
            continue
        for start, end in _extract_range_dates(span.text):
            if _employment_period_compatible(
                row.start_date, row.end_date, start, end
            ):
                return True
    # Multi-line grouped windows.
    for hit_company, start, end in _kosa_source_affiliation_periods(spans):
        if not (
            _line_has_company(hit_company, company)
            or _company_match_key(hit_company) == _company_match_key(company)
        ):
            continue
        if _employment_period_compatible(
            row.start_date, row.end_date, start, end
        ):
            return True
    return False


def _matches_kosa_source_participation_period(
    row: EmploymentCandidate,
    *,
    spans: list[_ContextSpan],
) -> bool:
    """True when row is a full 참여기간 clone attested in KOSA source text.

    Does not require the period to exist in candidate.projects — multi-line
    windows or same-line project spans with company + exact period suffice.
    """
    if not (row.start_date or "").strip() or not (row.end_date or "").strip():
        return False
    company = (row.company_name or "").strip()
    if not company:
        return False
    for hit_company, start, end in _kosa_source_affiliation_periods(spans):
        if not (
            _line_has_company(hit_company, company)
            or _company_match_key(hit_company) == _company_match_key(company)
        ):
            continue
        if not dates_compatible(row.start_date, start):
            continue
        if not dates_compatible(row.end_date, end):
            continue
        return True
    for span in spans:
        if (span.doc_type or "").strip().upper() != "DOC-KOSA":
            continue
        if _classify_span(span.text, section=span.section, doc_type=span.doc_type) != "project":
            continue
        if not _line_has_company(span.text, company):
            continue
        for start, end in _extract_range_dates(span.text):
            if not start or not end:
                continue
            if not dates_compatible(row.start_date, start):
                continue
            if not dates_compatible(row.end_date, end):
                continue
            return True
    return False


def _company_match_key(name: str | None) -> str | None:
    """Canonical employer key with conservative corporate-form stripping.

    - Korean ``(주)`` / ``주식회사`` etc. strip only as leading/trailing forms
      on the whitespace-folded token.
    - English ``Inc`` / ``Corp`` / ``LLC`` / ``Co., Ltd`` strip only as
      independent trailing tokens (``(?<![A-Za-z0-9])…$``), so ``Zinc`` / ``Prince``
      / ``Pre`` stay distinct.
    Empty residue after stripping is not a key.
    """
    text = (name or "").strip()
    if not text:
        return None
    previous = None
    while previous != text:
        previous = text
        text = _CORP_SUFFIX_EN_RE.sub("", text).strip(" -_/·•")
        folded = _fold(text)
        folded = _CORP_SUFFIX_KO_RE.sub("", folded)
        folded = _CORP_PREFIX_KO_RE.sub("", folded)
        text = folded.strip(" -_/·•")
    return text.casefold() or None


def _has_edge_corp_form_marker(name: str) -> bool:
    raw = name.strip()
    if not raw:
        return False
    if _CORP_SUFFIX_EN_RE.search(raw):
        return True
    folded = _fold(raw)
    return bool(
        _CORP_SUFFIX_KO_RE.search(folded) or _CORP_PREFIX_KO_RE.search(folded)
    )


def _prefer_company_display(a: str | None, b: str | None) -> str | None:
    sa = (a or "").strip() or None
    sb = (b or "").strip() or None
    if sa is None:
        return sb
    if sb is None:
        return sa
    # Prefer a form that still carries an explicit corporate marker.
    a_marked = _has_edge_corp_form_marker(sa)
    b_marked = _has_edge_corp_form_marker(sb)
    if a_marked and not b_marked:
        return sa
    if b_marked and not a_marked:
        return sb
    return sa if len(sa) >= len(sb) else sb


def _date_for_compat(value: str | None) -> str | None:
    """Normalize calendar tokens for dates_compatible (dash-separated)."""
    token = _normalize_date_token(value)
    if not token:
        return None
    if is_ongoing_end_marker(token):
        return token
    return token.replace(".", "-").replace("/", "-")


def _resolve_employment_end_merge(a: str | None, b: str | None) -> str | None:
    """Merge ends without choosing a conflict winner (REVIEW token on clash)."""
    if a in (None, "") and b in (None, ""):
        return None
    if a in (None, ""):
        return b
    if b in (None, ""):
        return a
    if a == b:
        return a
    if _EMPLOYMENT_END_CONFLICT_SEP in a or _EMPLOYMENT_END_CONFLICT_SEP in b:
        return _employment_end_conflict_token(a, b)
    if is_ongoing_end_marker(a) and is_ongoing_end_marker(b):
        return a
    if is_ongoing_end_marker(a) or is_ongoing_end_marker(b):
        return _employment_end_conflict_token(a, b)
    if dates_compatible(_date_for_compat(a), _date_for_compat(b)):
        return _prefer_date(a, b)
    return _employment_end_conflict_token(a, b)


@dataclass(frozen=True)
class _EmploymentEvidenceHit:
    """One original employment-section row that clearly matches company+period."""

    doc_id: str
    page_no: int
    folded_line: str
    quote_text: str
    start: str | None
    end: str | None

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.doc_id, self.page_no, self.folded_line)


def _employment_period_compatible(
    cand_start: str | None,
    cand_end: str | None,
    span_start: str | None,
    span_end: str | None,
) -> bool:
    """True when candidate period agrees with an original row (precision OK)."""
    if not span_start:
        return False
    if not dates_compatible(
        _date_for_compat(cand_start), _date_for_compat(span_start)
    ):
        return False
    if not cand_end or not span_end:
        return True
    if _is_ongoing_end(cand_end) or _is_ongoing_end(span_end):
        return _is_ongoing_end(cand_end) and _is_ongoing_end(span_end)
    return dates_compatible(
        _date_for_compat(cand_end), _date_for_compat(span_end)
    )


def _hits_share_single_period(hits: list[_EmploymentEvidenceHit]) -> bool:
    """False when hits cover mutually incompatible employer periods."""
    for index, left in enumerate(hits):
        for right in hits[index + 1 :]:
            if not dates_compatible(
                _date_for_compat(left.start), _date_for_compat(right.start)
            ):
                return False
            if not left.end or not right.end:
                continue
            if _is_ongoing_end(left.end) or _is_ongoing_end(right.end):
                if not (
                    _is_ongoing_end(left.end) and _is_ongoing_end(right.end)
                ):
                    return False
                continue
            if not dates_compatible(
                _date_for_compat(left.end), _date_for_compat(right.end)
            ):
                return False
    return True


def _is_employment_header_cell(line: str) -> bool:
    return bool(_EMPLOYMENT_HEADER_CELL_RE.match(line.strip()))


def _line_is_single_date_range(
    line: str,
) -> tuple[str | None, str | None] | None:
    """Return (start, end) when the cell is exactly one employment date range."""
    text = line.strip()
    if not text:
        return None
    matches = list(_DATE_RANGE_RE.finditer(text))
    if len(matches) != 1:
        return None
    residual = _DATE_RANGE_RE.sub("", text)
    residual = re.sub(r"[\s./\-~\—–·•|/]+", "", residual)
    if residual:
        return None
    match = matches[0]
    return (
        _normalize_date_token(match.group("start")),
        _normalize_date_token(match.group("end")),
    )


def _line_is_company_name_only_cell(line: str) -> bool:
    """True for a DOCX company-name cell (no dates / headers / section labels)."""
    text = line.strip()
    if not text or _is_employment_header_cell(text):
        return False
    if _DATE_TOKEN_RE.search(text) or _DATE_RANGE_RE.search(text):
        return False
    if _PROJECT_SECTION_RE.search(text) or _EDUCATION_SECTION_RE.search(text):
        return False
    if _CERT_SECTION_RE.search(text):
        return False
    if not re.search(r"[A-Za-z가-힣]", text):
        return False
    return len(text) <= 80


def _span_matches_employment_company(
    span_text: str, *, raw: str, stem: str | None
) -> bool:
    return bool(
        _line_has_company(span_text, raw)
        or (stem and _line_has_company(span_text, stem))
    )


def _employment_hit_from_quote(
    *,
    doc_id: str,
    page_no: int,
    quote_text: str,
    start: str | None,
    end: str | None,
) -> _EmploymentEvidenceHit:
    quote = quote_text.strip()
    if len(quote) > 500:
        quote = quote[:500]
    return _EmploymentEvidenceHit(
        doc_id=doc_id,
        page_no=page_no,
        folded_line=_fold(quote),
        quote_text=quote,
        start=start,
        end=end,
    )


def _clear_employment_evidence_hits(
    spans: list[_ContextSpan],
    *,
    company: str,
    start: str | None,
    end: str | None,
) -> list[_EmploymentEvidenceHit] | None:
    """Period-clear original rows for this employer.

    Accepts:
    - same-line company + date range (KOSA-style), or
    - company-name cell whose **immediate next original span** is also
      employment and exactly one date-range cell on the same document/page
      (DOCX table cells). Intervening project/other/ambiguous spans block
      pairing (do not skip via employment-only reindexing).

    Ignores possibly wrong ``source_refs``. Returns ``None`` when a line or the
    hit set is ambiguous (multiple incompatible periods). Empty list means no
    clear row. Never borrows project/education/other-company dates.
    """
    raw = (company or "").strip()
    if not raw or not (start or "").strip():
        return []
    stem = _company_match_key(raw)
    hits: list[_EmploymentEvidenceHit] = []
    # Walk original span order — never skip project/other/ambiguous neighbors
    # by filtering to employment-only indices first.
    for index, span in enumerate(spans):
        span_kind = _classify_span(span.text, section=span.section, doc_type=span.doc_type)
        if span_kind != "employment":
            continue
        if not _span_matches_employment_company(span.text, raw=raw, stem=stem):
            continue
        ranges = _extract_range_dates(span.text)
        if ranges:
            matched = [
                (span_start, span_end)
                for span_start, span_end in ranges
                if _employment_period_compatible(
                    start, end, span_start, span_end
                )
            ]
            if not matched:
                continue
            if len(matched) > 1:
                return None
            span_start, span_end = matched[0]
            hits.append(
                _employment_hit_from_quote(
                    doc_id=span.doc_id,
                    page_no=span.page_no,
                    quote_text=span.text,
                    start=span_start,
                    end=span_end,
                )
            )
            continue

        # DOCX: company cell → immediate next original span only, when that
        # neighbor is also employment and exactly one date-range cell.
        if not _line_is_company_name_only_cell(span.text):
            continue
        if index + 1 >= len(spans):
            continue
        nxt = spans[index + 1]
        if nxt.doc_id != span.doc_id or nxt.page_no != span.page_no:
            continue
        nxt_kind = _classify_span(nxt.text, section=nxt.section, doc_type=nxt.doc_type)
        if nxt_kind != "employment":
            continue
        range_pair = _line_is_single_date_range(nxt.text)
        if range_pair is None:
            continue
        span_start, span_end = range_pair
        if not _employment_period_compatible(start, end, span_start, span_end):
            continue
        quote = f"{span.text.strip()}\n{nxt.text.strip()}"
        hits.append(
            _employment_hit_from_quote(
                doc_id=span.doc_id,
                page_no=span.page_no,
                quote_text=quote,
                start=span_start,
                end=span_end,
            )
        )
    if not hits:
        return []
    if not _hits_share_single_period(hits):
        return None
    # Deduplicate identical keys while preserving first quote/period.
    unique: list[_EmploymentEvidenceHit] = []
    seen: set[tuple[str, int, str]] = set()
    for hit in hits:
        if hit.key in seen:
            continue
        seen.add(hit.key)
        unique.append(hit)
    return unique


def _employment_evidence_key_set(
    hits: list[_EmploymentEvidenceHit],
) -> set[tuple[str, int, str]]:
    return {hit.key for hit in hits}


def _has_independent_employment_evidence(
    left: EmploymentCandidate,
    right: EmploymentCandidate,
    *,
    spans: list[_ContextSpan],
) -> bool:
    """True when company+period has clear, distinct original-row evidence.

    Mislinked ``source_refs`` do not block discovery of a clear KOSA/DOCX row.
    A single shared original line never counts as dual evidence. Multiple
    incompatible period matches refuse the merge.
    """
    left_hits = _clear_employment_evidence_hits(
        spans,
        company=left.company_name or "",
        start=left.start_date,
        end=left.end_date,
    )
    right_hits = _clear_employment_evidence_hits(
        spans,
        company=right.company_name or "",
        start=right.start_date,
        end=right.end_date,
    )
    if left_hits is None or right_hits is None:
        return False
    if not left_hits or not right_hits:
        return False
    left_keys = _employment_evidence_key_set(left_hits)
    right_keys = _employment_evidence_key_set(right_hits)
    shared = left_keys & right_keys
    # Same employer period evidenced on ≥2 distinct original rows.
    if len(shared) >= 2:
        return True
    left_unique = left_keys - right_keys
    right_unique = right_keys - left_keys
    return bool(left_unique and right_unique)


def _verified_employment_source_refs(
    left: EmploymentCandidate,
    right: EmploymentCandidate,
    *,
    spans: list[_ContextSpan],
) -> list[SourceRef]:
    """Build refs only from clear original rows (never invent anchors)."""
    left_hits = _clear_employment_evidence_hits(
        spans,
        company=left.company_name or "",
        start=left.start_date,
        end=left.end_date,
    ) or []
    right_hits = _clear_employment_evidence_hits(
        spans,
        company=right.company_name or "",
        start=right.start_date,
        end=right.end_date,
    ) or []
    refs: list[SourceRef] = []
    seen: set[tuple[str, int, str]] = set()
    for hit in [*left_hits, *right_hits]:
        if hit.key in seen:
            continue
        seen.add(hit.key)
        refs.append(
            SourceRef(
                document_id=hit.doc_id,
                page_no=hit.page_no,
                quote_text=hit.quote_text,
            )
        )
    return refs


def _merge_employment_duplicate_pair(
    left: EmploymentCandidate,
    right: EmploymentCandidate,
    *,
    spans: list[_ContextSpan],
) -> EmploymentCandidate:
    verified = _verified_employment_source_refs(left, right, spans=spans)
    return left.model_copy(
        update={
            "company_name": _prefer_company_display(
                left.company_name, right.company_name
            ),
            "department": left.department or right.department,
            "title": left.title or right.title,
            "start_date": _prefer_date(left.start_date, right.start_date),
            "end_date": _resolve_employment_end_merge(
                left.end_date, right.end_date
            ),
            "responsibilities": left.responsibilities or right.responsibilities,
            "confidence": max(left.confidence or 0.0, right.confidence or 0.0)
            or left.confidence
            or right.confidence,
            "source_refs": _merge_source_refs(
                _merge_source_refs(left.source_refs, right.source_refs),
                verified,
            ),
        }
    )


def _employment_duplicates_mergeable(
    left: EmploymentCandidate,
    right: EmploymentCandidate,
    *,
    spans: list[_ContextSpan],
) -> bool:
    """Same employer period with independent page evidence; no fuzzy names."""
    left_key = _company_match_key(left.company_name)
    right_key = _company_match_key(right.company_name)
    # Empty keys (e.g. bare ``(주)``) must never merge.
    if not left_key or not right_key or left_key != right_key:
        return False
    left_start = (left.start_date or "").strip() or None
    right_start = (right.start_date or "").strip() or None
    # Distinct undated periods must not collapse.
    if not left_start or not right_start:
        return False
    if not dates_compatible(
        _date_for_compat(left_start), _date_for_compat(right_start)
    ):
        return False
    # Ambiguous / shared-only original lines do not count as dual evidence.
    if not _has_independent_employment_evidence(left, right, spans=spans):
        return False
    return True


def _dedupe_employment_history(
    rows: list[EmploymentCandidate],
    *,
    spans: list[_ContextSpan],
) -> list[EmploymentCandidate]:
    """Merge DOCX/KOSA employer duplicates; keep conflicting ends as REVIEW."""
    merged: list[EmploymentCandidate] = []
    for row in rows:
        placed = False
        for index, prev in enumerate(merged):
            if not _employment_duplicates_mergeable(prev, row, spans=spans):
                continue
            merged[index] = _merge_employment_duplicate_pair(
                prev, row, spans=spans
            )
            placed = True
            break
        if not placed:
            merged.append(row)
    return merged


def _verified_kosa_p1_employment_companies(
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
    *,
    spans: list[_ContextSpan],
) -> tuple[str, set[str]] | None:
    """Employer keys in a structured, recovered KOSA p1 employment table.

    Only one DOC-KOSA input and >=3 independent company/date rows qualify.
    This is deliberately unavailable for a blank VLM page or a mixed DOCX
    analysis, to avoid treating a partial employer list as exhaustive.
    """
    if not page_texts:
        return None
    doc_ids = {str(doc_id) for doc_id, _ in page_texts}
    if len(doc_ids) != 1:
        return None
    doc_id = next(iter(doc_ids))
    if (document_type_by_id or {}).get(doc_id, "").strip().upper() != "DOC-KOSA":
        return None
    seen: set[tuple[str, str, str]] = set()
    for span in spans:
        if span.doc_id != doc_id or span.page_no != 1 or span.section != "employment":
            continue
        cells = [cell.strip() for cell in span.text.strip("|").split("|")]
        if len(cells) not in (2, 3):
            continue
        company = _company_match_key(cells[0])
        if not company:
            continue
        ranges = _extract_range_dates(cells[1])
        if len(ranges) != 1:
            continue
        start, end = ranges[0]
        if not start or not end:
            continue
        seen.add((company, start, end))
    if len(seen) < 3:
        return None
    return doc_id, {company for company, _, _ in seen}


def _has_verified_kosa_p1_employment_period(
    row: EmploymentCandidate,
    *,
    verified: tuple[str, set[str]] | None,
    spans: list[_ContextSpan],
) -> bool:
    """Protect exact p1 employer+period evidence even when duty text looks project-like.

    A work-table row such as '회사 | 날짜 | 시스템구축 및 운영' may be
    classified as a project because of the duty description. Its p1 source
    section and matching company+period are stronger evidence than that
    keyword. Never infer employers from p2 project periods or customer names.
    """
    if verified is None:
        return False
    company = (row.company_name or "").strip()
    key = _company_match_key(company)
    if not key or key not in verified[1]:
        return False
    return any(
        span.doc_id == verified[0]
        and span.page_no == 1
        and span.section == "employment"
        and _line_has_company(span.text, company)
        and any(
            _employment_period_compatible(
                row.start_date, row.end_date, start, end
            )
            for start, end in _extract_range_dates(span.text)
        )
        for span in spans
    )


def _guard_employment_history(
    candidate: ProfileCandidateDocument,
    *,
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
) -> list[EmploymentCandidate]:
    """Drop certain project-customer mix-ins; REVIEW start-linked end conflicts.

    Uses document/page/section spans (including collapsed KOSA lines). Project
    page dates never count as employer-table evidence. Ambiguous rows are kept.
    After customer filtering, merge clear DOCX/KOSA employer duplicates when
    company form + compatible start + employment-section evidence agree.
    """
    rows = list(candidate.employment_history or [])
    if not rows:
        return rows
    if not page_texts:
        return rows

    projects = list(candidate.projects or [])
    customer_keys = {
        key
        for project in projects
        if (key := _key(project.customer_name)) is not None
    }
    spans = list(_iter_context_spans(page_texts, document_type_by_id))
    verified_kosa_work = _verified_kosa_p1_employment_companies(
        page_texts, document_type_by_id, spans=spans
    )
    kept: list[EmploymentCandidate] = []

    for row in rows:
        company = (row.company_name or "").strip()
        company_key = _key(company)
        if not company_key:
            kept.append(row)
            continue

        emp_dates: list[tuple[str | None, str | None]] = []
        has_employment_evidence = False
        has_matching_employment_period = False
        has_project_evidence = False

        for span in spans:
            if not _line_has_company(span.text, company):
                continue
            kind = _classify_span(span.text, section=span.section, doc_type=span.doc_type)
            if kind == "employment":
                has_employment_evidence = True
                ranges = _extract_range_dates(span.text)
                emp_dates.extend(ranges)
                for start, end in ranges:
                    if _employment_period_compatible(
                        row.start_date, row.end_date, start, end
                    ):
                        has_matching_employment_period = True
            elif kind == "project":
                has_project_evidence = True

        if _has_verified_kosa_p1_employment_period(
            row, verified=verified_kosa_work, spans=spans
        ):
            # This is actual employer-table evidence regardless of whether
            # '시스템구축' in the responsibilities misclassified the span.
            has_employment_evidence = True
            has_matching_employment_period = True

        # After a structured KOSA p1 work table is recovered, a
        # technical-history affiliation must not become a new employer.
        # p2+ project-only rows remain filtered as before; p1 entries are
        # filtered only when the independently verified lower 기술경력
        # section actually contains the company and matching period.
        if (
            verified_kosa_work is not None
            and _company_match_key(company) not in verified_kosa_work[1]
            and not has_employment_evidence
            and has_project_evidence
            and row.source_refs
            and all(
                (ref.document_id or "").strip() == verified_kosa_work[0]
                and ref.page_no is not None
                and (
                    ref.page_no >= 2
                    or (
                        ref.page_no == 1
                        and any(
                            span.doc_id == verified_kosa_work[0]
                            and span.page_no == 1
                            and span.section == "project"
                            and _line_has_company(span.text, company)
                            and any(
                                _employment_period_compatible(
                                    row.start_date, row.end_date, start, end
                                )
                                for start, end in _extract_range_dates(span.text)
                            )
                            for span in spans
                        )
                    )
                )
                for ref in row.source_refs
            )
        ):
            continue

        is_customer_name = company_key in customer_keys
        mirrors_project = _matches_project_customer_period(row, projects)
        mirrors_participation = _matches_project_participation_period(
            row, projects
        )
        mirrors_source_participation = (
            _matches_kosa_source_participation_period(row, spans=spans)
        )
        kosa_affiliation_row = _kosa_project_span_attests_affiliation_period(
            row, spans=spans
        )
        # Certain mix-in only: project customer with no employer evidence, or
        # KOSA 소속회사+참여기간 clones lacking matching 근무경력 period evidence.
        # Source multi-line grouping can drop without candidate.projects.
        # Overlapping longer employer tenures are preserved (not a full clone,
        # or has_matching_employment_period).
        if (
            is_customer_name
            and not has_employment_evidence
            and (has_project_evidence or mirrors_project)
        ):
            continue
        if (
            (mirrors_participation or mirrors_source_participation)
            and kosa_affiliation_row
            and not has_matching_employment_period
        ):
            continue

        updated = row
        linked_ends = _linked_source_ends(
            emp_dates, candidate_start=row.start_date
        )
        contiguous = _try_resolve_kosa_contiguous_employment_end(
            company=company,
            candidate_start=row.start_date,
            candidate_end=row.end_date,
            linked_ends=linked_ends,
            spans=spans,
        )
        if contiguous is not None:
            final_end, verified_refs = contiguous
            updated = row.model_copy(
                update={
                    "end_date": final_end,
                    "source_refs": _merge_source_refs(
                        row.source_refs, verified_refs
                    ),
                }
            )
        else:
            review_end = _resolve_end_date_for_review(
                candidate_end=row.end_date, linked_ends=linked_ends
            )
            if review_end is not None:
                updated = row.model_copy(update={"end_date": review_end})
        kept.append(updated)

    return _dedupe_employment_history(kept, spans=spans)


def _optional_text_compatible(a: str | None, b: str | None) -> bool:
    ka = _key(a)
    kb = _key(b)
    if ka is None or kb is None:
        return True
    return ka == kb


def _prefer_text(a: str | None, b: str | None) -> str | None:
    sa = (a or "").strip() or None
    sb = (b or "").strip() or None
    if sa is None:
        return sb
    if sb is None:
        return sa
    return sa if len(sa) >= len(sb) else sb


def _prefer_date(a: str | None, b: str | None) -> str | None:
    na = (a or "").strip() or None
    nb = (b or "").strip() or None
    if na is None:
        return nb
    if nb is None:
        return na
    if na == nb:
        return na
    score_a = sum(ch.isdigit() for ch in na) + na.count("-") + na.count(".")
    score_b = sum(ch.isdigit() for ch in nb) + nb.count("-") + nb.count(".")
    return nb if score_b > score_a else na


def _merge_source_refs(
    left: list[SourceRef], right: list[SourceRef]
) -> list[SourceRef]:
    seen: set[tuple[str, int | None, str]] = set()
    out: list[SourceRef] = []
    for ref in [*(left or []), *(right or [])]:
        key = (
            (ref.document_id or "").strip(),
            ref.page_no,
            (ref.quote_text or "").strip(),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
    return out


def _education_rows_compatible(
    left: EducationCandidate, right: EducationCandidate
) -> bool:
    if not _key(left.school_name) or not _key(right.school_name):
        return False
    if _key(left.school_name) != _key(right.school_name):
        return False
    if not _optional_text_compatible(left.degree, right.degree):
        return False
    if not _optional_text_compatible(left.major, right.major):
        return False
    if not dates_compatible(left.start_date, right.start_date):
        return False
    if not dates_compatible(left.end_date, right.end_date):
        return False
    return True


def _merge_education_pair(
    left: EducationCandidate, right: EducationCandidate
) -> EducationCandidate:
    return left.model_copy(
        update={
            "major": left.major or right.major,
            "degree": left.degree or right.degree,
            "start_date": _prefer_date(left.start_date, right.start_date),
            "end_date": _prefer_date(left.end_date, right.end_date),
            "status": left.status or right.status,
            "confidence": max(left.confidence or 0.0, right.confidence or 0.0)
            or left.confidence
            or right.confidence,
            "source_refs": _merge_source_refs(left.source_refs, right.source_refs),
        }
    )


_MAJOR_REJECT_RE = re.compile(
    r"자격증|자격면허|발급기관|근무경력|재직|프로젝트|수행내역|고객사|"
    r"기사$|산업인력|산업입력|회사|직장|발주"
)


def _split_edu_cert_collapsed(
    line: str, *, page_section: str
) -> list[tuple[str, str]]:
    """Split KOSA-style mixed lines into edu/cert/other spans."""
    raw: list[tuple[int, int, str]] = []
    for match in _EDUCATION_SECTION_RE.finditer(line):
        raw.append((match.start(), match.end(), "education"))
    for match in _CERT_SECTION_RE.finditer(line):
        raw.append((match.start(), match.end(), "certification"))
    for match in _EMPLOYMENT_SECTION_RE.finditer(line):
        raw.append((match.start(), match.end(), "other"))
    for match in _PROJECT_SECTION_RE.finditer(line):
        raw.append((match.start(), match.end(), "other"))
    if not raw:
        return [(page_section, line)]
    raw.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    markers: list[tuple[int, int, str]] = []
    for start, end, section in raw:
        if markers and start < markers[-1][1]:
            continue
        markers.append((start, end, section))
    spans: list[tuple[str, str]] = []
    if markers[0][0] > 0:
        spans.append((page_section, line[: markers[0][0]].strip()))
    for index, (start, _end, section) in enumerate(markers):
        cut = markers[index + 1][0] if index + 1 < len(markers) else len(line)
        piece = line[start:cut].strip()
        if piece:
            spans.append((section, piece))
    return [(section, text) for section, text in spans if text]


def _iter_edu_cert_section_lines(
    page_texts: dict[tuple[str, int], str] | None,
) -> Iterable[tuple[str, str]]:
    """Yield (section, line); sticky never crosses document boundaries."""
    if not page_texts:
        return
    sticky = "unknown"
    prev_doc: str | None = None
    ordered = sorted(
        page_texts.items(),
        key=lambda item: (str(item[0][0]), int(item[0][1])),
    )
    for (doc_id, _page_no), text in ordered:
        doc_key = str(doc_id)
        if prev_doc != doc_key:
            sticky = "unknown"
            prev_doc = doc_key
        for raw_line in str(text or "").splitlines() or [str(text or "")]:
            line = raw_line.strip()
            if not line:
                continue
            for section_hint, span_text in _split_edu_cert_collapsed(
                line, page_section=sticky
            ):
                if _EDUCATION_SECTION_RE.search(span_text):
                    sticky = "education"
                    section = "education"
                elif _CERT_SECTION_RE.search(span_text):
                    sticky = "certification"
                    section = "certification"
                elif (
                    _EMPLOYMENT_SECTION_RE.search(span_text)
                    or _PROJECT_SECTION_RE.search(span_text)
                ):
                    sticky = "other"
                    section = "other"
                else:
                    section = (
                        section_hint if section_hint != "unknown" else sticky
                    )
                yield section, span_text


def _looks_like_major(value: str) -> bool:
    text = " ".join(value.split()).strip(" -/~\t|/·•")
    if not text or len(text) > 30:
        return False
    if _DATE_TOKEN_RE.search(text) or _MAJOR_REJECT_RE.search(text):
        return False
    if len(text.split()) > 4:
        return False
    return True


def _extract_education_fields_from_line(
    line: str, *, school: str, allow_major: bool
) -> dict[str, str]:
    """Pull major/dates/degree only from a line that already contains school."""
    if not _line_has_company(line, school):
        return {}
    out: dict[str, str] = {}
    ranges = _extract_range_dates(line)
    if ranges:
        start, end = ranges[0]
        if start:
            out["start_date"] = start
        if end and not _is_ongoing_end(end):
            out["end_date"] = end
    # Degree tokens commonly appear as short trailing labels.
    for degree in ("학사", "석사", "박사", "전문학사", "고졸"):
        if degree in line:
            out["degree"] = degree
            break
    if not allow_major:
        return out
    # Major: token between school and first date, or after school before degree.
    school_match = re.search(re.escape(school.strip()), line)
    if school_match:
        after = line[school_match.end() :]
        after = _DATE_RANGE_RE.sub(" ", after)
        after = _DATE_TOKEN_RE.sub(" ", after)
        for degree in ("학사", "석사", "박사", "전문학사", "고졸"):
            after = after.replace(degree, " ")
        after = re.sub(r"[|/·•,，]+", " ", after)
        major = " ".join(after.split()).strip(" -/~\t")
        if _looks_like_major(major):
            out["major"] = major
    return out


def _enrich_education_from_pages(
    row: EducationCandidate,
    page_texts: dict[tuple[str, int], str] | None,
) -> EducationCandidate:
    """Fill missing education fields only from clearly linked table lines."""
    school = (row.school_name or "").strip()
    if not school or not page_texts:
        return row
    updates: dict[str, object] = {}
    for section, line in _iter_edu_cert_section_lines(page_texts):
        if section in {"certification", "other"}:
            continue
        if not _line_has_company(line, school):
            continue
        # Major only from explicit education spans — never absorb cert/other
        # table residue from unknown/mixed regions.
        allow_major = section == "education"
        if section != "education" and not (
            _EDUCATION_SECTION_RE.search(line) or _DATE_RANGE_RE.search(line)
        ):
            continue
        extracted = _extract_education_fields_from_line(
            line, school=school, allow_major=allow_major
        )
        for field in ("major", "degree", "start_date", "end_date"):
            current = getattr(row, field)
            incoming = extracted.get(field)
            if not incoming:
                continue
            if current is None or not str(current).strip():
                updates[field] = incoming
            elif field in {"start_date", "end_date"}:
                if not dates_compatible(current, incoming):
                    # Conflict → leave original; REVIEW happens later in diff.
                    continue
                updates[field] = _prefer_date(str(current), incoming)
            elif _key(str(current)) != _key(incoming):
                continue
        if updates:
            break
    if not updates:
        return row
    return row.model_copy(update=updates)


def _guard_education(
    candidate: ProfileCandidateDocument,
    *,
    page_texts: dict[tuple[str, int], str] | None,
) -> list[EducationCandidate]:
    rows = list(candidate.education or [])
    if not rows:
        return rows
    # Deduplicate clear same-school rows (missing start alone must not block).
    merged: list[EducationCandidate] = []
    for row in rows:
        if not _key(row.school_name):
            merged.append(row)
            continue
        placed = False
        for index, prev in enumerate(merged):
            if not _education_rows_compatible(prev, row):
                continue
            merged[index] = _merge_education_pair(prev, row)
            placed = True
            break
        if not placed:
            merged.append(row)
    return [
        _enrich_education_from_pages(row, page_texts) for row in merged
    ]


def _cert_ocr_canonical_name(name: str) -> str:
    text = (name or "").strip()
    for bad, good in _CERT_OCR_CANONICAL:
        if _key(text) == _key(bad):
            return good
        text = text.replace(bad, good)
    return text


def _cert_match_key(name: str | None) -> str | None:
    if not name or not name.strip():
        return None
    return _key(_cert_ocr_canonical_name(name))


def _certification_body_lines(page: str) -> Iterable[str]:
    """Page-local certificate cells; a short standalone 자격 label is valid.

    Do not carry authority onto subsequent pages or treat page-wide residual
    text as a certificate row.
    """
    raw = re.sub(r"(?m)^\s*자격[ \t]*[:：]?[ \t]*$", "자격증", str(page or ""))
    for section, line in _iter_edu_cert_section_lines({("", 1): raw}):
        if section != "certification":
            continue
        # Remove leading column labels, not arbitrary words within a name.
        body = re.sub(
            r"^(?:(?:자격증|자격면허|자격\s*사항|자격명|취득일|발급기관|면허)"
            r"(?=\s|[:：|]|$)[\s:：|]*)+",
            "",
            line,
        ).strip()
        if not body or re.fullmatch(
            r"(?:이미지|사진|첨부|별첨|image|photo|page\s*\d+|\d+\s*/\s*\d+|\d+)",
            body,
            re.IGNORECASE,
        ):
            continue
        yield body


def _certification_body_supports_name(body: str, name: str) -> bool:
    # A literal name cell or a name followed by its own date is stronger than
    # a substring in a project/description or an arbitrary source_ref.
    if _key(body) == _key(name):
        return True
    return any(
        _cert_name_bound_to_acquired_on_line(body, name=name, acquired=match.group(0))
        for match in _DATE_TOKEN_RE.finditer(body)
    )


def _page_has_certification_table_body(
    page: str, names: Iterable[str] = ()
) -> bool:
    """Require an identifiable certificate row inside the page's section."""
    names = tuple(names)
    return any(
        any(_certification_body_supports_name(body, name) for name in names)
        or (
            _line_is_cert_name_only(body)
            and _CERT_NAME_SHAPE_RE.search(body)
            and re.search(r"(?:기사|기술사|기능사|프로그래머|관리사|감리사)$", body)
        )
        or (
            bool(_CERT_NAME_SHAPE_RE.search(body))
            and bool(_DATE_TOKEN_RE.search(body))
        )
        for body in _certification_body_lines(page)
    )


def _has_literal_certification_body(
    name: str, page_texts: dict[tuple[str, int], str]
) -> bool:
    return any(
        _certification_body_supports_name(body, name)
        for page in page_texts.values()
        for body in _certification_body_lines(page)
    )


def _reject_education_matching_certifications(
    education: list[EducationCandidate],
    certifications: list[CertificationCandidate],
    *,
    page_texts: dict[tuple[str, int], str],
    document_type_by_id: dict[str, str] | None,
) -> list[EducationCandidate]:
    """Remove only bare duplicate education rows with literal cert evidence."""
    cert_keys = {
        key
        for row in certifications
        if row.certification_name
        and _has_literal_certification_body(row.certification_name, page_texts)
        and (key := _cert_match_key(row.certification_name)) is not None
    }
    if not cert_keys:
        return education
    kept: list[EducationCandidate] = []
    for row in education:
        school_key = _cert_match_key(row.school_name)
        if (
            school_key is not None
            and school_key in cert_keys
            and row.school_name
            and not any((row.major, row.degree, row.start_date, row.end_date, row.status))
            and not _v25_explicit_section_name(
                row.school_name,
                section="education",
                page_texts=page_texts,
                document_type_by_id=document_type_by_id,
            )
        ):
            continue
        kept.append(row)
    return kept


def _is_known_ocr_cert_pair(a: str | None, b: str | None) -> bool:
    ka = _cert_match_key(a)
    kb = _cert_match_key(b)
    if ka is None or kb is None or ka != kb:
        return False
    return _key(a) != _key(b)


def _line_has_compatible_date(line: str, acquired: str | None) -> bool:
    if not (acquired or "").strip():
        return False
    target = _normalize_date_token(acquired)
    if not target:
        return False
    for match in _DATE_TOKEN_RE.finditer(line):
        token = _normalize_date_token(match.group(0))
        if token and dates_compatible(target, token):
            return True
    return False


def _cert_literal_name_in_line(line: str, name: str | None) -> bool:
    """Literal spelling only — OCR aliases are never used for page evidence."""
    if not name or not name.strip():
        return False
    return _line_has_company(line, name.strip())


def _cert_name_bound_to_acquired_on_line(
    line: str, *, name: str, acquired: str
) -> bool:
    """True when literal name owns a compatible acquired date on this line.

    Collapsed KOSA rows often pack ``NameA DateA NameB DateB`` into one line.
    Each date is bound only to the text segment since the previous date, so
    NameA cannot claim DateB.
    """
    target = _normalize_date_token(acquired)
    if not target or not name.strip():
        return False
    date_matches = list(_DATE_TOKEN_RE.finditer(line))
    if not date_matches:
        return False
    prev_end = 0
    bound_hits = 0
    for match in date_matches:
        prefix = line[prev_end : match.start()]
        token = _normalize_date_token(match.group(0))
        prev_end = match.end()
        if not token or not dates_compatible(target, token):
            continue
        if _cert_literal_name_in_line(prefix, name):
            bound_hits += 1
    # Ambiguous: same name appears with multiple distinct owning dates.
    return bound_hits == 1


def _line_is_cert_header_only(line: str) -> bool:
    return bool(_CERT_HEADER_ONLY_RE.match(line.strip()))


def _line_is_single_date(line: str) -> str | None:
    """Return normalized date when the line is exactly one date token."""
    text = line.strip()
    matches = list(_DATE_TOKEN_RE.finditer(text))
    if len(matches) != 1:
        return None
    residual = _DATE_TOKEN_RE.sub("", text)
    residual = re.sub(r"[\s./\-~\—–·•|/]+", "", residual)
    if residual:
        return None
    return _normalize_date_token(matches[0].group(0))


def _line_is_cert_name_only(line: str) -> bool:
    """True for a cert-title-only cell (no dates / section headers)."""
    text = line.strip()
    if not text or _line_is_cert_header_only(text):
        return False
    if _DATE_TOKEN_RE.search(text) or _DATE_RANGE_RE.search(text):
        return False
    if not _CERT_NAME_SHAPE_RE.search(text):
        return False
    return len(text) <= 40


def _pair_local_adjacent_cert_cells(
    cells: list[str],
) -> list[tuple[str, str]]:
    """Collect clear Name→next-Date adjacent pairs inside a mixed cell block.

    Only the immediate next cell may supply the acquired date. A date whose
    previous cell is not a cert-title cell is ignored (no neighbor/prev-cert
    borrowing, no education-date attachment).
    """
    pairs: list[tuple[str, str]] = []
    for index in range(len(cells) - 1):
        name_cell = cells[index]
        date_token = _line_is_single_date(cells[index + 1])
        if not date_token or not _line_is_cert_name_only(name_cell):
            continue
        pairs.append((name_cell, date_token))
    return pairs


def _pair_cert_names_and_dates_in_block(
    lines: list[str],
) -> list[tuple[str, str]] | None:
    """Pair cert-name cells to acquired dates inside one certification block.

    Recognition order:
    - interleaved: Name, Date, Name, Date, ... (entire block)
    - columnar: Name×N then Date×N (entire block)
    - local adjacent: Name cell immediately followed by a date cell, even when
      the surrounding DOCX certification table mixes other values
    Returns None when no unambiguous pairs exist.
    """
    cells = [
        line.strip()
        for line in lines
        if line.strip() and not _line_is_cert_header_only(line)
    ]
    if not cells:
        return None

    # Interleaved Name/Date pairs.
    interleaved: list[tuple[str, str]] = []
    index = 0
    interleaved_ok = True
    while index < len(cells):
        if index + 1 >= len(cells):
            interleaved_ok = False
            break
        name_cell = cells[index]
        date_cell = cells[index + 1]
        date_token = _line_is_single_date(date_cell)
        if not (_line_is_cert_name_only(name_cell) and date_token):
            interleaved_ok = False
            break
        interleaved.append((name_cell, date_token))
        index += 2
    if interleaved_ok and interleaved and index == len(cells):
        return interleaved

    # Columnar dump: all names, then the same number of dates.
    names = [cell for cell in cells if _line_is_cert_name_only(cell)]
    dates = [_line_is_single_date(cell) for cell in cells]
    date_tokens = [token for token in dates if token is not None]
    if (
        names
        and len(names) == len(date_tokens)
        and len(names) + len(date_tokens) == len(cells)
        and all(_line_is_cert_name_only(cell) for cell in cells[: len(names)])
        and all(
            _line_is_single_date(cell) for cell in cells[len(names) :]
        )
    ):
        return list(zip(names, date_tokens, strict=True))

    local = _pair_local_adjacent_cert_cells(cells)
    return local or None


def _cert_name_bound_in_cert_block(
    lines: list[str], *, name: str, acquired: str
) -> bool:
    """True when block pairing uniquely binds literal name to acquired date."""
    target = _normalize_date_token(acquired)
    if not target or not name.strip():
        return False
    pairs = _pair_cert_names_and_dates_in_block(lines)
    if not pairs:
        return False
    hits = 0
    for pair_name, pair_date in pairs:
        if not _cert_literal_name_in_line(pair_name, name):
            continue
        if dates_compatible(target, pair_date):
            hits += 1
    return hits == 1


def _iter_certification_blocks(
    page_texts: dict[tuple[str, int], str] | None,
) -> Iterable[list[str]]:
    """Yield certification-section line blocks; never join across documents."""
    if not page_texts:
        return
    by_doc: dict[str, dict[tuple[str, int], str]] = {}
    for (doc_id, page_no), text in page_texts.items():
        by_doc.setdefault(str(doc_id), {})[(str(doc_id), int(page_no))] = text
    for doc_key in sorted(by_doc):
        block: list[str] = []
        for section, line in _iter_edu_cert_section_lines(by_doc[doc_key]):
            if section == "certification":
                block.append(line)
                continue
            if block:
                yield block
                block = []
        if block:
            yield block


def _cert_row_evidence(
    page_texts: dict[tuple[str, int], str] | None,
    *,
    name: str | None,
    acquired: str | None,
) -> bool:
    """True when source text binds this exact name to its acquired date.

    Prefer same-line ownership (KOSA collapsed rows). For DOCX mixed tables,
    certification-section cells may place names and dates on separate lines;
    those are paired only via unambiguous interleaved/columnar block shape.
    Education admission/graduation dates are never paired across lines.
    """
    if not page_texts or not name or not acquired:
        return False

    for block in _iter_certification_blocks(page_texts):
        for line in block:
            if _cert_name_bound_to_acquired_on_line(
                line, name=name, acquired=acquired
            ):
                return True
        if _cert_name_bound_in_cert_block(
            block, name=name, acquired=acquired
        ):
            return True

    # Same-line only outside certification sticky: cert rows sometimes remain
    # under education/unknown when a 자격증 header was not extracted. Never
    # multi-line pair here (avoids school period dates).
    if not _CERT_NAME_SHAPE_RE.search(name):
        return False
    for section, line in _iter_edu_cert_section_lines(page_texts):
        if section in {"certification", "other"}:
            continue
        if _cert_name_bound_to_acquired_on_line(
            line, name=name, acquired=acquired
        ):
            return True
    return False


def _issuer_on_cert_row(
    page_texts: dict[tuple[str, int], str] | None,
    *,
    name: str | None,
    issuer: str | None,
) -> bool:
    """Issuer must share a cert-context line with the literal certification name."""
    if not page_texts or not name or not issuer:
        return False
    for section, line in _iter_edu_cert_section_lines(page_texts):
        if section == "education":
            continue
        if not _cert_literal_name_in_line(line, name):
            continue
        if not _line_has_company(line, issuer.strip()):
            continue
        if section == "certification" or _CERT_SECTION_RE.search(line):
            return True
        # Name+issuer+date on one line without a header still counts.
        if _DATE_TOKEN_RE.search(line):
            return True
    return False


def _prefer_cert_name(a: str | None, b: str | None) -> str | None:
    sa = (a or "").strip() or None
    sb = (b or "").strip() or None
    if sa is None:
        return sb
    if sb is None:
        return sa
    canon_a = _cert_ocr_canonical_name(sa)
    canon_b = _cert_ocr_canonical_name(sb)
    # Prefer already-canonical Hangul spelling from DOCX over OCR corruption.
    if canon_a == sa and canon_b != sb:
        return sa
    if canon_b == sb and canon_a != sa:
        return sb
    return _prefer_text(sa, sb)


def _merge_cert_pair(
    left: CertificationCandidate, right: CertificationCandidate
) -> CertificationCandidate:
    name = _prefer_cert_name(left.certification_name, right.certification_name)
    # Do not invent issuers; prefer a non-empty value only when both agree or
    # one side is empty. Conflicting issuers are cleared for REVIEW safety.
    issuer_l = (left.issuer or "").strip() or None
    issuer_r = (right.issuer or "").strip() or None
    if issuer_l and issuer_r and _key(issuer_l) != _key(issuer_r):
        issuer: str | None = None
    else:
        issuer = issuer_l or issuer_r
    return left.model_copy(
        update={
            "certification_name": name,
            "issuer": issuer,
            "acquired_date": _prefer_date(left.acquired_date, right.acquired_date),
            "expiry_date": _prefer_date(left.expiry_date, right.expiry_date),
            "confidence": max(left.confidence or 0.0, right.confidence or 0.0)
            or left.confidence
            or right.confidence,
            "source_refs": _merge_source_refs(left.source_refs, right.source_refs),
        }
    )


def _certs_mergeable(
    left: CertificationCandidate,
    right: CertificationCandidate,
    *,
    page_texts: dict[tuple[str, int], str] | None,
) -> bool:
    """Merge only with dated rows + exact/OCR name rules + page evidence.

    OCR aliases are used only to compare candidate names. Page evidence for
    each side requires that side's literal spelling and acquired date on the
    same source row. Undated certifications never auto-merge.
    """
    left_date = (left.acquired_date or "").strip() or None
    right_date = (right.acquired_date or "").strip() or None
    if not left_date or not right_date:
        return False
    if _cert_match_key(left.certification_name) != _cert_match_key(
        right.certification_name
    ):
        return False
    if not dates_compatible(
        _normalize_date_token(left_date),
        _normalize_date_token(right_date),
    ):
        return False
    left_ev = _cert_row_evidence(
        page_texts,
        name=left.certification_name,
        acquired=left_date,
    )
    right_ev = _cert_row_evidence(
        page_texts,
        name=right.certification_name,
        acquired=right_date,
    )
    if _key(left.certification_name) == _key(right.certification_name):
        # Exact name + both dated: merge when evidenced, or when pages are
        # unavailable (issuer-only duplicates inside one extraction).
        if page_texts is None:
            return True
        return left_ev or right_ev
    if not _is_known_ocr_cert_pair(
        left.certification_name, right.certification_name
    ):
        return False
    # OCR pair: each spelling must appear with its date independently.
    return left_ev and right_ev


def _guard_certifications(
    candidate: ProfileCandidateDocument,
    *,
    page_texts: dict[tuple[str, int], str] | None,
) -> list[CertificationCandidate]:
    rows = list(candidate.certifications or [])
    if not rows:
        return rows
    school_keys = {
        key
        for edu in candidate.education or []
        if (key := _key(edu.school_name)) is not None
    }
    merged: list[CertificationCandidate] = []
    for row in rows:
        placed = False
        for index, prev in enumerate(merged):
            if not _certs_mergeable(prev, row, page_texts=page_texts):
                continue
            merged[index] = _merge_cert_pair(prev, row)
            placed = True
            break
        if not placed:
            merged.append(row)

    cleaned: list[CertificationCandidate] = []
    for row in merged:
        issuer = (row.issuer or "").strip() or None
        if issuer and _key(issuer) in school_keys:
            if not _issuer_on_cert_row(
                page_texts,
                name=row.certification_name,
                issuer=issuer,
            ):
                issuer = None
        # Never auto-generate standard issuers (e.g. 한국산업인력공단).
        cleaned.append(
            row
            if issuer == ((row.issuer or "").strip() or None)
            else row.model_copy(update={"issuer": issuer})
        )
    return cleaned



def _v25_explicit_section_name(
    name: str,
    *,
    section: str,
    page_texts: dict[tuple[str, int], str],
    document_type_by_id: dict[str, str] | None,
) -> bool:
    """Look for literal names inside an actual education/certification region.

    Evaluate pages separately so a certificate table on p1 cannot label a
    headerless project row on p3 as a certificate. Later pages with their own
    explicit section header are still eligible.
    """
    type_map = document_type_by_id or {}
    section_header = (
        _EDUCATION_SECTION_RE if section == "education" else _CERT_SECTION_RE
    )
    for (doc_id, page_no), text in page_texts.items():
        raw = str(text or "")
        prior = _default_page_section(type_map.get(str(doc_id)), int(page_no))
        if prior == "project" and not section_header.search(raw):
            continue
        for kind, line in _iter_edu_cert_section_lines(
            {(str(doc_id), int(page_no)): raw}
        ):
            if kind == section and _line_has_company(line, name):
                return True
    return False


def _v25_prune_cross_section_rows(
    candidate: ProfileCandidateDocument,
    *,
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
) -> ProfileCandidateDocument:
    """Conservative, opt-in source-section validation for v25 new runs.

    Project customers are not employers; employer table rows are not
    projects; project technology mentions are not certificates. If source
    table authority is missing, retain candidates for human review.
    """
    if not page_texts:
        return candidate
    spans = list(_iter_context_spans(page_texts, document_type_by_id))
    has_employer_table = any(
        _EMPLOYMENT_SECTION_RE.search(str(page))
        for page in page_texts.values()
    )
    has_education_table = any(
        _EDUCATION_SECTION_RE.search(str(page))
        for page in page_texts.values()
    )
    # Header-only "자격증" pages (common on image PPT slides) must not alone
    # activate certification-table authority; that previously dropped
    # evidence-backed certs when names also appeared in project spans.
    cert_names = tuple(
        row.certification_name
        for row in candidate.certifications
        if row.certification_name
    )
    has_certification_table = any(
        _page_has_certification_table_body(str(page), cert_names)
        for page in page_texts.values()
    )
    project_spans = [
        span for span in spans
        if _classify_span(span.text, section=span.section, doc_type=span.doc_type) == "project"
    ]
    employer_spans = [
        span for span in spans
        if _classify_span(span.text, section=span.section, doc_type=span.doc_type) == "employment"
    ]

    def is_project_table_misread_as_employment(row: EmploymentCandidate) -> bool:
        """Drop only a proven v25 project-row column shift, not bad date guesses.

        In project participation tables, an LLM can map 사업명 → start_date
        and 담당업무(PM/PL) → end_date while using 소속회사 as company_name.
        Both date columns must be plainly non-dates and the source reference
        must point to a page with the explicit project participation table.
        """
        start = (row.start_date or "").strip()
        end = (row.end_date or "").strip()
        if not start or not end or len(start) < 8:
            return False
        if not re.search(r"[가-힣A-Za-z]", start):
            return False
        if not _PROJECT_ROLE_AS_END_RE.search(end):
            return False
        try:
            parse_partial_date(start)
            return False
        except ValueError:
            pass
        if is_ongoing_end_marker(end):
            return False
        try:
            parse_partial_date(end)
            return False
        except ValueError:
            pass
        company = (row.company_name or "").strip()
        if not company:
            return False
        for ref in row.source_refs or []:
            if not ref.document_id or ref.page_no is None:
                continue
            page = (page_texts or {}).get((str(ref.document_id), ref.page_no))
            table_header = (
                _PROJECT_PARTICIPATION_TABLE_RE.search(page) if page else None
            )
            # The company must occur AFTER the project heading, not merely in
            # an earlier legitimate employer table on the same source page.
            if table_header and _line_has_company(
                page[table_header.end():], company
            ):
                return True
        return False

    employment: list[EmploymentCandidate] = []
    for row in candidate.employment_history or []:
        if is_project_table_misread_as_employment(row):
            continue
        company = (row.company_name or "").strip()
        # No start + only project-row mentions is the characteristic v24
        # customer-as-employer leak. Real/ambiguous employer mentions win.
        has_project = bool(company) and any(
            _line_has_company(span.text, company) for span in project_spans
        )
        has_employer = bool(company) and any(
            _line_has_company(span.text, company) for span in employer_spans
        )
        has_unknown = bool(company) and any(
            _line_has_company(span.text, company)
            for span in spans
            if _classify_span(span.text, section=span.section, doc_type=span.doc_type) == "ambiguous"
        )
        if (
            has_employer_table
            and company
            and not row.start_date
            and has_project
            and not has_employer
            and not has_unknown
        ):
            continue
        employment.append(row)

    education: list[EducationCandidate] = []
    for row in candidate.education or []:
        school = (row.school_name or "").strip()
        if not school or not has_education_table:
            education.append(row)
            continue
        if _v25_explicit_section_name(
            school,
            section="education",
            page_texts=page_texts,
            document_type_by_id=document_type_by_id,
        ):
            education.append(row)
            continue
        # Not mentioned in the source, or mentioned only as a project/company
        # with no education ref: clear fabricated school candidates.
        literally_present = any(
            _line_has_company(str(page), school)
            for page in page_texts.values()
        )
        if not row.source_refs and (
            not literally_present
            or any(_line_has_company(span.text, school) for span in project_spans)
        ):
            continue
        education.append(row)

    certifications: list[CertificationCandidate] = []
    for row in candidate.certifications or []:
        name = (row.certification_name or "").strip()
        if not name or not has_certification_table:
            certifications.append(row)
            continue
        if _has_literal_certification_body(name, page_texts) or _v25_explicit_section_name(
            name,
            section="certification",
            page_texts=page_texts,
            document_type_by_id=document_type_by_id,
        ):
            certifications.append(row)
            continue
        if any(_line_has_company(span.text, name) for span in project_spans):
            # A project-only reference is not proof of certification.
            continue
        certifications.append(row)

    projects: list[ProjectCandidate] = []
    for project in candidate.projects or []:
        name = (project.project_name or "").strip()
        customer = (project.customer_name or "").strip()
        # Strong evidence only: same entity+period as a REAL employer, project
        # named exactly that employer, and ALL project quotes are employer-row
        # phrases (e.g. "BI/DW PL 및 개발"), not independent project rows.
        mirrors_employer = bool(name and project.start_date) and any(
            _company_match_key(name) == _company_match_key(emp.company_name)
            and emp.start_date
            and dates_compatible(project.start_date, emp.start_date)
            and (not project.end_date or not emp.end_date
                 or dates_compatible(project.end_date, emp.end_date))
            for emp in employment
        )
        refs = list(project.source_refs or [])
        employer_quotes_only = bool(refs) and all(
            bool((ref.quote_text or "").strip())
            and any(
                _fold(ref.quote_text).casefold()
                in _fold(span.text).casefold()
                for span in employer_spans
            )
            for ref in refs
        )
        if (
            has_employer_table
            and name
            and _company_match_key(name)
            and _company_match_key(name) == _company_match_key(customer)
            and mirrors_employer
            and employer_quotes_only
        ):
            continue
        projects.append(project)

    if (
        employment == list(candidate.employment_history or [])
        and education == list(candidate.education or [])
        and certifications == list(candidate.certifications or [])
        and projects == list(candidate.projects or [])
    ):
        return candidate
    return candidate.model_copy(
        update={
            "employment_history": employment,
            "education": education,
            "certifications": certifications,
            "projects": projects,
        }
    )




def _verified_kosa_p1_employment_project_mirrors(
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
) -> set[tuple[str, str, str, str]]:
    """Exact (duty, employer, start, end) signatures from verified KOSA p1.

    The V38 work crop is *not* a project table. An LLM may still emit its
    IT컨설팅/IT마케팅 responsibilities as project titles; only a match on
    all four observed values permits discarding that false project.
    """
    if not page_texts:
        return set()
    doc_ids = {str(doc_id) for doc_id, _ in page_texts}
    if len(doc_ids) != 1:
        return set()
    doc_id = next(iter(doc_ids))
    if (document_type_by_id or {}).get(doc_id, "").strip().upper() != "DOC-KOSA":
        return set()
    from app.modules.analysis.vlm_table_banding import (
        split_verified_kosa_p1_sections,
    )

    sections = split_verified_kosa_p1_sections(page_texts.get((doc_id, 1), ""))
    if sections is None:
        return set()

    mirrors: set[tuple[str, str, str, str]] = set()
    for line in sections[0].splitlines()[1:]:
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 3:
            continue  # An absent duty never proves a false project.
        company, period, duties = cells
        duty_title = duties.split(">", 1)[0].strip()
        employer = _company_match_key(company)
        dates = _extract_range_dates(period)
        if not duty_title or not employer or len(dates) != 1:
            continue
        start, end = dates[0]
        start_key, end_key = _normalize_date_token(start), _normalize_date_token(end)
        if start_key and end_key:
            mirrors.add((_key(duty_title), employer, start_key, end_key))
    return mirrors


def _guard_kosa_p1_employment_mirror_projects(
    projects: list[ProjectCandidate],
    *,
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
) -> list[ProjectCandidate]:
    mirrors = _verified_kosa_p1_employment_project_mirrors(
        page_texts, document_type_by_id
    )
    if not mirrors:
        return projects

    # A genuine technical-history row on p1 or p2+ overrides any coincidence
    # with an employer's duty title and dates; do not delete supported work.
    spans = list(_iter_context_spans(page_texts, document_type_by_id))
    retained: list[ProjectCandidate] = []
    for project in projects:
        name = _key(project.project_name)
        employer = _company_match_key(project.customer_name)
        start = _normalize_date_token(project.start_date)
        end = _normalize_date_token(project.end_date)
        key = (name, employer, start, end)
        if not all(key) or key not in mirrors:
            retained.append(project)
            continue

        independently_supported = any(
            span.section == "project"
            and _line_has_company(span.text, project.project_name or "")
            and any(
                _normalize_date_token(s) == start
                and _normalize_date_token(e) == end
                for s, e in _extract_range_dates(span.text)
            )
            for span in spans
        )
        if independently_supported:
            retained.append(project)
    return retained

def apply_candidate_quality_guards(
    candidate: ProfileCandidateDocument,
    *,
    confirmed_person_name: str | None = None,
    page_texts: dict[tuple[str, int], str] | None = None,
    document_type_by_id: dict[str, str] | None = None,
    strict_section_authority: bool = False,
) -> ProfileCandidateDocument:
    """Drop unambiguous field leakage and header/customer-only pseudo-projects.

    This intentionally does NOT perform broad fuzzy matching, contact
    discovery, employment-type classification, or project-title guessing.
    """
    profile = candidate.profile
    cleared: set[str] = set()
    updates: dict[str, object] = {}

    email = profile.email
    if email is not None and not _EMAIL_RE.fullmatch(email.strip()):
        updates["email"] = None
        cleared.add("email")

    employment_type = profile.employment_type
    if (
        employment_type is not None
        and _CAREER_DURATION_RE.fullmatch(employment_type.strip())
    ):
        updates["employment_type"] = None
        cleared.add("employment_type")

    if cleared:
        updates["source_refs"] = {
            key: refs
            for key, refs in profile.source_refs.items()
            if key not in cleared
        }
        profile = profile.model_copy(update=updates)

    person_keys = {
        person_name_match_key(name)
        for name in (profile.name, confirmed_person_name)
        if is_korean_person_name(name)
    }
    customer_keys = {
        key
        for project in candidate.projects
        if (key := _key(project.customer_name)) is not None
    }
    kept_projects: list[ProjectCandidate] = []
    for project in candidate.projects:
        name = project.project_name
        # Person's own name is a document/header identity, not a project.
        if (
            person_keys
            and is_korean_person_name(name)
            and person_name_match_key(name) in person_keys
        ):
            continue

        # A bare customer organization label repeated in a project's customer
        # field is not itself a project; retain rows with independent details.
        if (
            _key(name) in customer_keys
            and _no_independent_project_details(project)
        ):
            continue
        kept_projects.append(project)

    kept_projects = _guard_kosa_p1_employment_mirror_projects(
        kept_projects,
        page_texts=page_texts,
        document_type_by_id=document_type_by_id,
    )

    kept_employment = _guard_employment_history(
        candidate,
        page_texts=page_texts,
        document_type_by_id=document_type_by_id,
    )
    kept_education = _guard_education(candidate, page_texts=page_texts)
    # Cert guard may clear school-polluted issuers using education school names
    # from the post-dedup education list.
    cert_input = candidate.model_copy(update={"education": kept_education})
    kept_certifications = _guard_certifications(
        cert_input, page_texts=page_texts
    )

    if strict_section_authority:
        guarded = _v25_prune_cross_section_rows(
            candidate.model_copy(update={
                "projects": kept_projects,
                "employment_history": kept_employment,
                "education": kept_education,
                "certifications": kept_certifications,
            }),
            page_texts=page_texts,
            document_type_by_id=document_type_by_id,
        )
        kept_projects = guarded.projects
        kept_employment = guarded.employment_history
        kept_education = guarded.education
        kept_certifications = guarded.certifications

    # Only the opt-in source-authority path may remove a duplicate school.
    if strict_section_authority and page_texts:
        kept_education = _reject_education_matching_certifications(
            kept_education,
            kept_certifications,
            page_texts=page_texts,
            document_type_by_id=document_type_by_id,
        )

    if (
        profile is candidate.profile
        and len(kept_projects) == len(candidate.projects)
        and kept_employment == list(candidate.employment_history or [])
        and kept_education == list(candidate.education or [])
        and kept_certifications == list(candidate.certifications or [])
    ):
        return candidate
    return candidate.model_copy(
        update={
            "profile": profile,
            "projects": kept_projects,
            "employment_history": kept_employment,
            "education": kept_education,
            "certifications": kept_certifications,
        }
    )
