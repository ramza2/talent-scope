"""V43-C: conservative native-row relation grounding and bounded execution."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import re
from typing import Any

from app.ai.schemas.profile_candidate import (
    CodeRefCandidate, ProfileCandidateDocument, SourceRef,
)
from app.modules.analysis.compact_v8 import (
    _leaf_tech_unique_literals,
    _JOB_SEMANTIC_GUARD_CODES,
    _ROOT_RELATION_EXTRA_JOB_CODES,
    _ROOT_RELATION_EXTRA_EXP_CODES,
    _PROJECT_EXP_SEMANTIC_PATTERNS,
    drop_project_jobs_without_semantic_evidence,
    drop_project_jobs_without_literal_pm_pl_evidence,
    drop_project_expertise_without_semantic_evidence,
)
from app.modules.analysis.docx_native_project_authority import (
    BoundProjectRow, NativeDocxProjectAuthority, _quote,
)
from app.modules.analysis.docx_native_row_relations import (
    RELATION_FIELDS, MAX_QUOTE_CHARS, RowClassification,
    RowRelationProtocolError, recover_relation_response, row_id,
    serialize_relation_batch,
)
from app.modules.analysis.docx_native_project_inventory import NativeProjectRow

_FIELD_TYPES = dict(zip(RELATION_FIELDS, ("JOB", "TECH", "EXP", "BIZ", "CUSTOMER_TYPE"), strict=True))
_JOB_GUARDED = _JOB_SEMANTIC_GUARD_CODES | _ROOT_RELATION_EXTRA_JOB_CODES | {
    "JOB-MGT-PM", "JOB-MGT-PL",
}
_EXP_GUARDED = frozenset(_PROJECT_EXP_SEMANTIC_PATTERNS) | _ROOT_RELATION_EXTRA_EXP_CODES


def _matches(text: str, literal: str) -> list[re.Match[str]]:
    """Boundary-safe literal matching, without normalizing original quote bytes."""
    if len(literal.strip()) < 2:
        return []
    left = r"(?<![A-Za-z0-9])" if literal[0].isascii() and literal[0].isalnum() else ""
    right = r"(?![A-Za-z0-9])" if literal[-1].isascii() and literal[-1].isalnum() else ""
    # Short ASCII aliases need their original casing (AD is not 'ad').
    flags = 0 if literal.isascii() and len(literal) <= 2 else re.IGNORECASE
    return list(re.finditer(left + re.escape(literal) + right, text, flags))


def _cells(bound: BoundProjectRow, field: str) -> tuple[str, ...]:
    row = bound.row
    if field == "skills":
        # Customer/company/period/title alone do not establish technology use.
        excluded = {row.customer_raw, row.company_raw, row.period_raw, row.project_name_raw}
        values = (row.role_raw, row.duty_raw, *(c for c in row.source_cells if c not in excluded))
    elif field == "customer_types":
        values = (row.customer_raw,)
    elif field == "jobs":
        values = (row.role_raw, row.duty_raw)
    else:
        values = (row.project_name_raw, row.role_raw, row.duty_raw)
    return tuple(dict.fromkeys(c for c in values if c))


def _ground(
    authority: NativeDocxProjectAuthority, bound: BoundProjectRow,
    quote: str, *, cells: tuple[str, ...], max_quote_chars: int,
) -> SourceRef | None:
    """Resolve an exact source quote on one of this row's verified pages.

    Whitespace-only rendering differences are allowed; no synthetic evidence.
    Reject ambiguous page occurrences and embedded short ASCII substrings.
    """
    quote = quote.strip()
    if not 2 <= len(quote) <= max_quote_chars:
        return None
    if not any(
        (q := _quote(cell, quote)) is not None and _matches(cell, q)
        for cell in cells
    ):
        return None
    refs = []
    for page in sorted({ref.page_no for ref in bound.refs if ref.page_no is not None}):
        original = authority.original_pages.get(page, "")
        q = _quote(original, quote)
        if (q and len(q) <= max_quote_chars and _matches(original, q)
                and q in authority.prompt_pages.get(page, "")):
            refs.append(SourceRef(document_id=authority.document_id, page_no=page, quote_text=q))
    return refs[0] if len(refs) == 1 else None


def _catalog_literals(
    codes: Sequence[Any], aliases: Mapping[str, list[str]],
) -> dict[str, tuple[str, ...]]:
    owners: dict[tuple[str, str], set[str]] = {}
    values: dict[str, tuple[str, ...]] = {}
    for row in codes:
        literals = tuple(dict.fromkeys(
            s.strip() for s in (row.name, *aliases.get(row.code, []))
            if isinstance(s, str) and len(s.strip()) >= 2
        ))
        values[row.code] = literals
        for literal in literals:
            owners.setdefault((row.code_type, literal.casefold()), set()).add(row.code)
    return {
        row.code: tuple(lit for lit in values[row.code]
                        if owners[(row.code_type, lit.casefold())] == {row.code})
        for row in codes
    }


def assemble_row_relations(
    authority: NativeDocxProjectAuthority, proposals: Sequence[RowClassification],
    *, catalog: Mapping[str, tuple[str, bool]], codes: Sequence[Any],
    aliases: dict[str, list[str]], max_quote_chars: int = MAX_QUOTE_CHARS,
    page_texts: dict[tuple[str, int], str] | None,
    allowed_documents: dict[str, set[int]],
) -> ProfileCandidateDocument:
    """Native roots are constructed once; model output can only add relations."""
    expected = tuple(row_id(b.row) for b in authority.rows)
    if tuple(p.row_id for p in proposals) != expected:
        raise RowRelationProtocolError("classification inventory mismatch")
    limit = min(MAX_QUOTE_CHARS, max_quote_chars)
    active = [c for c in codes if catalog.get(c.code) == (c.code_type, True)
              and getattr(c, "is_active", False)]
    literals = _catalog_literals(active, aliases)
    # Keep actual leaf technologies; a catalog grouping node is not a skill.
    tech_parents = {c.parent_code for c in active
                    if c.code_type == "TECH" and getattr(c, "parent_code", None)}
    tech_literals = {
        code: [name for name in names
               if " ".join(name.casefold().split()) not in {"rag", "llm", "vlm", "ai agent"}]
        for code, names in _leaf_tech_unique_literals(active, aliases).items()
        if code not in tech_parents
    }
    base = authority.assemble(ProfileCandidateDocument())
    projects = []
    for bound, proposal, project in zip(authority.rows, proposals, base.projects, strict=True):
        if len(proposal.relations) != len(RELATION_FIELDS):
            raise RowRelationProtocolError("classification group mismatch")
        fields: dict[str, list[CodeRefCandidate]] = {}
        for field, group in zip(RELATION_FIELDS, proposal.relations, strict=True):
            cells = _cells(bound, field)
            accepted: dict[str, CodeRefCandidate] = {}
            grounded: list[CodeRefCandidate] = []
            # Technology is deterministic: model proposals cannot bypass literal proof.
            if field == "skills":
                for code, names in tech_literals.items():
                    for cell in cells:
                        for name in names:
                            hits = _matches(cell, name)
                            if not hits:
                                continue
                            # Prefer the complete row cell to disambiguate identical
                            # technology tokens on a page shared by several projects.
                            ref = _ground(authority, bound, cell, cells=cells, max_quote_chars=limit)
                            if ref is None:
                                ref = _ground(authority, bound, hits[0].group(), cells=cells, max_quote_chars=limit)
                            if ref is not None:
                                accepted[code] = CodeRefCandidate(code=code, source_refs=[ref])
                                break
                        if code in accepted:
                            break
            else:
                for rel in group:
                    if catalog.get(rel.code) != (_FIELD_TYPES[field], True) or rel.code not in literals:
                        continue
                    guarded = ((field == "jobs" and rel.code in _JOB_GUARDED)
                               or (field == "expertise" and rel.code in _EXP_GUARDED))
                    if not guarded and not any(_matches(rel.quote, name) for name in literals[rel.code]):
                        continue
                    # PM/PL must come from the role or duty, not an unrelated title.
                    ref = _ground(authority, bound, rel.quote, cells=cells, max_quote_chars=limit)
                    if ref is not None:
                        # Preserve alternative quotes until each proposal passes
                        # semantic guards independently. Never use last-write-wins.
                        grounded.append(CodeRefCandidate(code=rel.code, source_refs=[ref]))
            fields[field] = list(accepted.values()) if field == "skills" else grounded
        projects.append(project.model_copy(update=fields))
    result = base.model_copy(update={"projects": projects})
    # Reuse V25's semantic and literal PM/PL safeguards, including stricter
    # page ownership for DATA/DEV relations. Do not introduce new inferred codes.
    result = drop_project_jobs_without_semantic_evidence(
        result, enhanced_project_relation_semantics=True,
        page_texts=page_texts, allowed_documents=allowed_documents,
    )
    result = drop_project_expertise_without_semantic_evidence(
        result, enhanced_project_relation_semantics=True,
        page_texts=page_texts, allowed_documents=allowed_documents,
    )
    result = drop_project_jobs_without_literal_pm_pl_evidence(result)
    # Only individually validated relations reach deduplication. Keep the first
    # verified quote for each code (one suffices); bad duplicates cannot erase
    # good evidence or hitchhike on another proposal's semantic validation.
    deduplicated = []
    for project in result.projects:
        updates = {}
        for field in RELATION_FIELDS:
            unique = {}
            for relation in getattr(project, field):
                unique.setdefault(relation.code, relation)
            updates[field] = list(unique.values())
        deduplicated.append(project.model_copy(update=updates))
    result = result.model_copy(update={"projects": deduplicated})
    if not authority.preserves_roots(result):
        raise RowRelationProtocolError("native roots changed during classification")
    return result


def classify_native_batches(
    batches: Sequence[tuple[NativeProjectRow, ...]],
    *, call: Callable[[str, int], object],
    on_diagnostics: Callable[[int, dict[str, int]], None] | None = None,
) -> tuple[RowClassification, ...]:
    """One call per planned batch; recover only complete attributable JSON.

    Provider, invalid envelope and wholly ambiguous identity failures remain
    fatal. Recoverable response defects never trigger retry or fallback.
    """
    proposals: list[RowClassification] = []
    for index, batch in enumerate(batches):
        raw = call(serialize_relation_batch(batch), index)
        recovered = recover_relation_response(
            raw, expected_ids=tuple(row_id(r) for r in batch),
        )
        if on_diagnostics is not None:
            on_diagnostics(index, recovered.diagnostics)
        proposals.extend(recovered.classifications)
    return tuple(proposals)
