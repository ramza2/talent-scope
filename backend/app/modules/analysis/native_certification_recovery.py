"""V48-B2: supplement v26 candidates from verified native PPTX cells.

Only the original claimed page text and actual prompt scope can authorize
a recovered name. No confirmed profile facts are used as candidate inputs.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from uuid import UUID

from app.ai.schemas.profile_candidate import (
    CertificationCandidate,
    ProfileCandidateDocument,
    SourceRef,
)
from app.modules.analysis.diff_engine import DiffSpec
from app.modules.analysis.pptx_native_certifications import (
    NativeCertification,
    certification_name_key,
    extract_pptx_native_certifications,
)
from app.modules.analysis.source_builder import DocumentSnapshot
from app.storage.base import ObjectStorage

logger = logging.getLogger(__name__)
_MAX_ORIGINAL_BYTES = 32 * 1024 * 1024


def load_native_certifications(
    storage: ObjectStorage,
    document: DocumentSnapshot,
    *,
    page_texts: Mapping[tuple[str, int], str],
    max_quote_chars: int,
) -> tuple[NativeCertification, ...]:
    """Read one bounded original; fail closed to the normal LLM candidate."""
    if (
        (document.extension or "").lower().strip() != "pptx"
        or not document.storage_key
        or not document.pages
        or max_quote_chars <= 0
    ):
        return ()
    original = {p.page_no: p.extracted_text or "" for p in document.pages}
    if len(original) != len(document.pages):
        return ()
    doc_id = str(document.id)
    try:
        obj = storage.get(document.storage_key)
        try:
            data = bytearray()
            for chunk in obj.iter_chunks():
                if len(data) + len(chunk) > _MAX_ORIGINAL_BYTES:
                    return ()
                data.extend(chunk)
        finally:
            obj.close()
        rows = extract_pptx_native_certifications(
            bytes(data), document_id=doc_id, page_texts=original,
        )
    except Exception as exc:
        # Never emit source text, storage key or exception message.
        logger.warning(
            "analysis native pptx certification unavailable error_type=%s",
            type(exc).__name__,
        )
        return ()
    # Do not recover from a page outside the prompt or a truncated quote.
    # Keep whole-cell atomicity even after applying the prompt scope.
    groups: dict[tuple[int, int, int, int], list[NativeCertification]] = defaultdict(list)
    for row in rows:
        groups[(row.page_no, row.table_index, row.row_index, row.value_column)].append(row)
    return tuple(
        row
        for cell in groups.values()
        if all(
            len(row.quote_text) <= max_quote_chars
            and row.quote_text in page_texts.get((doc_id, row.page_no), "")
            for row in cell
        )
        for row in cell
    )


def _date_identity(value: str) -> tuple[int, int | None, int | None] | None:
    """Compare calendar dates without inferring missing precision or accepting junk."""
    match = re.fullmatch(r"(\d{4})(?:[-./](\d{1,2})(?:[-./](\d{1,2}))?)?", value)
    if not match:
        return None
    year, month, day = (int(part) if part is not None else None for part in match.groups())
    try:
        date(year, month if month is not None else 1, day if day is not None else 1)
    except ValueError:
        return None
    return year, month, day


def _merge_native_group(
    group: list[CertificationCandidate],
    row: NativeCertification,
    ref: SourceRef,
    *,
    page_texts: Mapping[tuple[str, int], str] | None,
    max_source_refs: int,
) -> CertificationCandidate | None:
    """Merge only a whole group anchored to one literal source occurrence."""
    page = (page_texts or {}).get((row.document_id, row.page_no), "")
    pattern = r"(?<!\w)" + r"\s+".join(
        re.escape(word) for word in row.certification_name.split()
    ) + r"(?!\w)"
    anchors = list(re.finditer(pattern, page, re.IGNORECASE))
    if len(anchors) != 1 or anchors[0].group() != row.quote_text:
        return None
    start, end = anchors[0].span()

    refs: list[SourceRef] = []
    for candidate in group:
        for prior in candidate.source_refs:
            quote = (prior.quote_text or "").strip()
            if (prior.document_id != row.document_id or prior.page_no != row.page_no
                    or not quote):
                return None
            offset = page.find(quote)
            if offset < 0 or not (offset <= start and end <= offset + len(quote)):
                return None
            if prior not in refs:
                refs.append(prior)
    if ref not in refs:
        refs.append(ref)
    if len(refs) > max_source_refs:
        return None

    updates: dict[str, object] = {
        "certification_name": row.certification_name,
        "source_refs": refs,
        "confidence": max((c.confidence for c in group if c.confidence is not None), default=None),
    }
    for field in ("issuer", "acquired_date", "expiry_date"):
        values = [value for c in group if (value := getattr(c, field)) and value.strip()]
        if not values:
            continue
        if field == "issuer":
            keys = {certification_name_key(value) for value in values}
        else:
            keys = {_date_identity(value.strip()) for value in values}
        # Whole-group agreement: an undated row cannot bridge conflicting dates.
        if len(keys) != 1 or None in keys:
            return None
        updates[field] = values[0]
    return group[0].model_copy(update=updates)


def supplement_native_certifications(
    candidate: ProfileCandidateDocument,
    native: tuple[NativeCertification, ...],
    *,
    max_source_refs: int,
    page_texts: Mapping[tuple[str, int], str] | None = None,
) -> tuple[ProfileCandidateDocument, frozenset[int]]:
    """Recover missing names and merge only unambiguous native-backed duplicates.

    Preserve unrelated rows and conflicting or independently evidenced histories.
    For duplicate groups, page_texts must be the original claimed parser text.
    Return indexes in the final candidate, after all removals and additions.
    """
    if not native or max_source_refs < 1:
        return candidate, frozenset()
    by_key: dict[str, list[NativeCertification]] = defaultdict(list)
    for row in native:
        key = certification_name_key(row.certification_name)
        if key:
            by_key[key].append(row)

    certs = list(candidate.certifications)
    touched: set[int] = set()
    removed: set[int] = set()
    for key, rows in by_key.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        matches = [
            i for i, cert in enumerate(certs)
            if certification_name_key(cert.certification_name or "") == key
        ]
        ref = SourceRef(
            document_id=row.document_id, page_no=row.page_no,
            quote_text=row.quote_text,
        )
        if len(matches) > 1:
            merged = _merge_native_group(
                [certs[i] for i in matches], row, ref,
                page_texts=page_texts, max_source_refs=max_source_refs,
            )
            if merged is not None:
                certs[matches[0]] = merged
                touched.add(matches[0])
                removed.update(matches[1:])
            continue
        if not matches:
            touched.add(len(certs))
            certs.append(CertificationCandidate(
                certification_name=row.certification_name,
                source_refs=[ref],
            ))
            continue

        idx = matches[0]
        current = certs[idx]
        refs = list(current.source_refs)
        # Do not displace another valid source ref merely to attach this one.
        if ref not in refs:
            if len(refs) >= max_source_refs:
                continue
            refs.append(ref)
        certs[idx] = current.model_copy(update={
            "certification_name": row.certification_name,
            "source_refs": refs,
        })
        touched.add(idx)

    final: list[CertificationCandidate] = []
    final_indexes: set[int] = set()
    for idx, cert in enumerate(certs):
        if idx in removed:
            continue
        if idx in touched:
            final_indexes.add(len(final))
        final.append(cert)
    if removed:
        logger.info("analysis native pptx certification duplicates merged=%s", len(removed))
    if final == candidate.certifications:
        return candidate, frozenset(final_indexes)
    return candidate.model_copy(update={"certifications": final}), frozenset(final_indexes)


def guard_native_certification_new_diffs(
    specs: list[DiffSpec],
    candidate: ProfileCandidateDocument,
    native_indexes: frozenset[int],
    base_snapshot: dict,
) -> None:
    """Avoid NEW for a native-backed name with a formatting-equivalent target.

    Keep the ordinary exact-key Diff behavior for all other rows. Do not
    choose between competing confirmed renewals/issuers; route them to review.
    """
    paths = {
        f"certifications[{i}]": certification_name_key(
            candidate.certifications[i].certification_name or ""
        )
        for i in native_indexes
    }
    existing = base_snapshot.get("certifications") or []
    for spec in specs:
        if (
            spec.entity_type != "CERTIFICATION"
            or spec.change_type != "NEW"
            or spec.field_name is not None
            or spec.candidate_path not in paths
        ):
            continue
        key = paths[spec.candidate_path]
        matches = [
            row for row in existing
            if isinstance(row, dict) and key and certification_name_key(
                str(row.get("certification_name") or "")
            ) == key
        ]
        if not matches:
            continue
        spec.change_type = "REVIEW"
        spec.old_value = matches[0] if len(matches) == 1 else matches
        if len(matches) == 1:
            try:
                spec.existing_target_id = UUID(str(matches[0].get("id")))
            except (TypeError, ValueError):
                spec.existing_target_id = None
