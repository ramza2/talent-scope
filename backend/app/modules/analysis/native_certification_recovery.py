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
from typing import Any
from uuid import UUID

from app.ai.schemas.profile_candidate import (
    CertificationCandidate,
    ProfileCandidateDocument,
    SourceRef,
)
from app.modules.analysis.confirm_dates import parse_partial_date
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

# Server-owned marker in Diff.new_value, not a field accepted from the LLM
# candidate schema or a user's decided_value. No migration is required.
NATIVE_CERTIFICATION_REVIEW_ONLY = "native_certification_review_only"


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


def is_native_certification_review_only(diff: Any) -> bool:
    """A protected Diff is informational until resolved outside AI Confirm."""
    value = getattr(diff, "new_value", None)
    return (
        diff.entity_type == "CERTIFICATION"
        and isinstance(value, dict)
        and value.get(NATIVE_CERTIFICATION_REVIEW_ONLY) is True
    )


def _native_target_metadata_compatible(
    candidate: CertificationCandidate, existing: Mapping[str, Any],
) -> bool:
    """Do not bind a formatting-only match to a competing acquisition."""
    left_issuer = certification_name_key(candidate.issuer or "")
    right_issuer = certification_name_key(str(existing.get("issuer") or ""))
    if left_issuer and right_issuer and left_issuer != right_issuer:
        return False
    for field in ("acquired_date", "expiry_date"):
        left, right = getattr(candidate, field), existing.get(field)
        if not str(left or "").strip() or not str(right or "").strip():
            continue
        try:
            # Deliberately conservative: unlike fuzzy similarity, different
            # precision does not establish identity for a name-only fallback.
            if parse_partial_date(left) != parse_partial_date(right):
                return False
        except ValueError:
            return False
    return True


def guard_native_certification_new_diffs(
    specs: list[DiffSpec],
    candidate: ProfileCandidateDocument,
    native_indexes: frozenset[int],
    base_snapshot: dict,
    *,
    native: tuple[NativeCertification, ...] = (),
) -> None:
    """Protect native-scoped ambiguous candidate/target groups before review.

    A remaining same-name group may contain genuine renewals or conflicting
    extraction. Keep every candidate, but replace its possibly mutating field
    diffs with one review-only root per candidate. REVIEW by itself is not a
    safety boundary: Confirm otherwise creates rows for targetless REVIEW.
    Non-native names and ordinary unique exact matches retain their behavior.
    """
    certs = candidate.certifications
    keys = {
        certification_name_key(row.certification_name)
        for row in native
    } | {
        certification_name_key(certs[i].certification_name or "")
        for i in native_indexes
    }
    keys.discard("")
    groups: dict[str, list[int]] = defaultdict(list)
    for i, row in enumerate(certs):
        key = certification_name_key(row.certification_name or "")
        if key in keys:
            groups[key].append(i)

    existing = base_snapshot.get("certifications") or []
    blocked: dict[str, DiffSpec] = {}
    for key, indexes in groups.items():
        matches = [
            row for row in existing
            if isinstance(row, dict) and certification_name_key(
                str(row.get("certification_name") or "")
            ) == key
        ]
        ambiguous = len(indexes) > 1 or len(matches) > 1

        for i in indexes:
            row = certs[i]
            path = f"certifications[{i}]"
            root_specs = [
                spec for spec in specs
                if spec.entity_type == "CERTIFICATION"
                and spec.candidate_path == path
                and spec.field_name is None
            ]
            # Name-only fallback from V48, but do not invent an association
            # when the row is not native-supported or the metadata conflicts.
            if not ambiguous and len(matches) == 1:
                for spec in root_specs:
                    if spec.change_type not in {"NEW", "REVIEW"}:
                        continue
                    if spec.existing_target_id is not None:
                        continue
                    if (
                        i not in native_indexes
                        or not _native_target_metadata_compatible(row, matches[0])
                    ):
                        ambiguous = True
                        break
                    try:
                        target_id = UUID(str(matches[0].get("id")))
                    except (TypeError, ValueError):
                        ambiguous = True
                        break
                    spec.change_type = "REVIEW"
                    spec.old_value = matches[0]
                    spec.existing_target_id = target_id

            if ambiguous:
                refs = [ref.model_dump(mode="json") for ref in row.source_refs]
                blocked[path] = DiffSpec(
                    entity_type="CERTIFICATION",
                    candidate_path=path,
                    change_type="REVIEW",
                    old_value=matches[0] if len(matches) == 1 else matches or None,
                    new_value={
                        **row.model_dump(mode="json"),
                        NATIVE_CERTIFICATION_REVIEW_ONLY: True,
                    },
                    confidence=row.confidence,
                    source_refs=refs,
                )

    if not blocked:
        return
    # Remove all root/field diffs for the protected candidate, including SAME:
    # otherwise Confirm/Evidence can still associate a competing candidate.
    output: list[DiffSpec] = []
    emitted: set[str] = set()
    for spec in specs:
        path = (spec.candidate_path or "").split(".", 1)[0]
        if spec.entity_type == "CERTIFICATION" and path in blocked:
            if path not in emitted:
                output.append(blocked[path])
                emitted.add(path)
        else:
            output.append(spec)
    output.extend(spec for path, spec in blocked.items() if path not in emitted)
    specs[:] = output
    logger.info("analysis native pptx certification review_only=%s", len(blocked))
