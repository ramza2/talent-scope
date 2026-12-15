"""V48-B2: supplement v26 candidates from verified native PPTX cells.

Only the original claimed page text and actual prompt scope can authorize
a recovered name. No confirmed profile facts are used as candidate inputs.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping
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


def supplement_native_certifications(
    candidate: ProfileCandidateDocument,
    native: tuple[NativeCertification, ...],
    *,
    max_source_refs: int,
) -> tuple[ProfileCandidateDocument, frozenset[int]]:
    """Return candidate and indexes of rows actually supported by native cells.

    Preserve unrelated LLM rows and all existing metadata. Multiple native
    occurrences or multiple LLM rows with the same key are ambiguous: do not
    guess identity or append another candidate. No fuzzy aliases or renewal
    inference. Existing Guard is applied before this supplement.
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
    for key, rows in by_key.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        matches = [
            i for i, cert in enumerate(certs)
            if certification_name_key(cert.certification_name or "") == key
        ]
        if len(matches) > 1:
            continue
        ref = SourceRef(
            document_id=row.document_id, page_no=row.page_no,
            quote_text=row.quote_text,
        )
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

    if certs == candidate.certifications:
        return candidate, frozenset(touched)
    return candidate.model_copy(update={"certifications": certs}), frozenset(touched)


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
