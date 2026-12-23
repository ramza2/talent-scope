"""ModelOps token-count based phase budgets (no local token estimators)."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass

from app.ai.providers.model_capabilities import ModelCapabilities
from app.ai.providers.token_count import TokenCountResult


@dataclass(frozen=True)
class PromptChatBudget:
    """Exact prompt + ratio reserves checked against context_window."""

    context_window: int
    prompt_tokens: int
    output_reserve_tokens: int
    safety_margin_tokens: int
    max_completion_tokens: int
    fits: bool
    deployment_id: str | None
    route_id: str | None
    routing_version: int | None
    enable_thinking: bool | None


def _validate_ratios(*, output_ratio: float, safety_ratio: float) -> None:
    out_r = float(output_ratio)
    safety_r = float(safety_ratio)
    if not (0.0 < out_r < 1.0):
        raise ValueError("output_ratio must be in (0, 1)")
    if not (0.0 <= safety_r < 1.0):
        raise ValueError("safety_ratio must be in [0, 1)")
    if out_r + safety_r >= 1.0:
        raise ValueError("output_ratio + safety_ratio must be < 1")


def verified_kosa_core_output_ratio(
    configured_ratio: float,
    *,
    page_texts: dict[tuple[str, int], str] | None,
    document_type_by_id: dict[str, str] | None,
    enable_thinking: bool | None,
) -> float:
    """Give only verified KOSA p1 work tables the measured CORE output room.

    A real qwen3-14b V25 CORE-only probe recovered all seven employers
    when its output reserve was 7/16 of the reported context window;
    the lower default ratio repeatedly truncated. This fraction does not
    hardcode a model context window or change global service configuration.
    The override requires exactly one DOC-KOSA, a structurally verified
    employer p1 table (including independently validated lower projects),
    and explicitly disabled thinking. All other
    document flows retain their configured ratio.
    """
    if enable_thinking is not False or not page_texts:
        return float(configured_ratio)
    doc_ids = {str(document_id) for document_id, _ in page_texts}
    if len(doc_ids) != 1:
        return float(configured_ratio)
    doc_id = next(iter(doc_ids))
    doc_type = (document_type_by_id or {}).get(doc_id, "")
    if doc_type.strip().upper() != "DOC-KOSA":
        return float(configured_ratio)

    from app.modules.analysis.vlm_table_banding import (
        split_verified_kosa_p1_sections,
    )

    p1_text = page_texts.get((doc_id, 1), "")
    if split_verified_kosa_p1_sections(p1_text) is None:
        return float(configured_ratio)
    return max(float(configured_ratio), 7.0 / 16.0)


def compute_prompt_chat_budget(
    count: TokenCountResult,
    *,
    output_reserve_ratio: float,
    safety_margin_ratio: float,
    enable_thinking: bool | None,
) -> PromptChatBudget:
    """Budget Chat completion from exact token-count + ratio reserves.

    Requires:
    ``prompt_tokens + output_reserve + safety_margin <= context_window``.
    Thinking ON uses the same enable_thinking flag as Chat; thinking tokens
    consume the completion reserve (max_completion_tokens).
    """
    window = int(count.context_window)
    prompt_tokens = int(count.prompt_tokens)
    if window <= 0 or prompt_tokens <= 0:
        raise ValueError("token-count window/prompt_tokens must be positive")
    _validate_ratios(
        output_ratio=output_reserve_ratio, safety_ratio=safety_margin_ratio
    )
    output_reserve = max(
        1, int(math.floor(window * float(output_reserve_ratio)))
    )
    safety_margin = max(
        1, int(math.floor(window * float(safety_margin_ratio)))
    )
    fits = (prompt_tokens + output_reserve + safety_margin) <= window
    # When fitting, request the full ratio reserve. When not, report a
    # residual completion room for diagnostics only (caller must split).
    residual = window - prompt_tokens - safety_margin
    max_completion = output_reserve if fits else max(0, residual)
    return PromptChatBudget(
        context_window=window,
        prompt_tokens=prompt_tokens,
        output_reserve_tokens=output_reserve,
        safety_margin_tokens=safety_margin,
        max_completion_tokens=max_completion,
        fits=fits,
        deployment_id=count.deployment_id,
        route_id=count.route_id,
        routing_version=count.routing_version,
        enable_thinking=enable_thinking,
    )


def token_count_route_changed(
    previous: TokenCountResult | ModelCapabilities | PromptChatBudget | None,
    current: TokenCountResult | ModelCapabilities | PromptChatBudget,
) -> bool:
    """True when observed ModelOps route identity fields differ."""
    if previous is None:
        return True
    return (
        previous.deployment_id != current.deployment_id
        or getattr(previous, "route_id", None)
        != getattr(current, "route_id", None)
        or previous.routing_version != current.routing_version
        or previous.context_window != current.context_window
    )


_DOCUMENT_SPLIT_RE = re.compile(
    r"(?=\[DOCUMENT(?:\s+[^\]]+)?\]\n)"
)
_PAGE_SPLIT_RE = re.compile(r"(?=\[PAGE\s+\d+\]\n)")
_LEADING_PAGE_MARKER_RE = re.compile(r"^(\[PAGE\s+\d+\]\n)")


def split_document_blocks(document_blocks: str) -> list[str]:
    """Split prompt source into per-document blocks (preserves headers)."""
    text = document_blocks or ""
    if not text.strip():
        return []
    parts = [p for p in _DOCUMENT_SPLIT_RE.split(text) if p and p.strip()]
    if len(parts) <= 1:
        return [text] if text.strip() else []
    return parts


def split_block_by_pages(document_block: str) -> list[str]:
    """Split one document block into page-range chunks sharing the header."""
    text = document_block or ""
    if not text.strip():
        return []
    marker = "content:\n"
    idx = text.find(marker)
    if idx < 0:
        return [text]
    header = text[: idx + len(marker)]
    body = text[idx + len(marker) :]
    pages = [p for p in _PAGE_SPLIT_RE.split(body) if p and p.strip()]
    if len(pages) <= 1:
        return [text]
    return [f"{header}{page}" for page in pages]


_DENSE_RECALL_DATE_RE = re.compile(
    r"(?:19|20)\d{2}[./-](?:0?[1-9]|1[0-2])"
)


def _split_structured_kosa_project_table_page(
    page_block: str, *, max_windows: int
) -> list[str] | None:
    """Bounded complete-row windows for validated 7-column KOSA tables.

    Each row is self-contained (title, period, customer, company, role).
    Never infer/rewrite cells or split inside one row; reject collapsed OCR.
    """
    if max_windows < 2:
        return None
    marker = "content:\n"
    idx = page_block.find(marker)
    if idx < 0:
        return None
    header = page_block[: idx + len(marker)]
    if not re.search(r"(?m)^document_type:[ \t]*DOC-KOSA[ \t]*$", header):
        return None
    remainder = page_block[idx + len(marker) :]
    page_match = _LEADING_PAGE_MARKER_RE.match(remainder)
    if page_match is None:
        return None
    page_marker = page_match.group(1)
    body = remainder[page_match.end() :]
    lines = body.splitlines(keepends=True)
    trailing = ""
    while lines and not lines[-1].strip():
        trailing = lines.pop() + trailing
    if not 12 <= len(lines) <= 48:
        return None

    for line in lines:
        if not line.strip() or "|" not in line:
            return None
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if (
            len(cells) != 7
            or not cells[1]
            or not cells[3]
            or len(_DENSE_RECALL_DATE_RE.findall(cells[2])) != 2
            or not any(sep in cells[2] for sep in ("~", "～"))
        ):
            return None

    desired_windows = min(max_windows, math.ceil(len(lines) / 5))
    rows_per_window = math.ceil(len(lines) / desired_windows)
    prefix = header + page_marker
    windows = [
        prefix + "".join(lines[start : start + rows_per_window])
        + (trailing if start + rows_per_window >= len(lines) else "")
        for start in range(0, len(lines), rows_per_window)
    ]
    return windows if len(windows) >= 2 else None


def _split_dense_project_recall_page(page_block: str) -> list[str]:
    """Split only line-dense project pages into two overlapping windows.

    Keep whole source lines, the original document header and page marker
    in both windows. Overlap protects projects whose cells cross the midpoint.
    Source facts are never inferred or reconstructed.
    """
    content_marker = "content:\n"
    index = page_block.find(content_marker)
    if index < 0:
        return [page_block]
    header = page_block[: index + len(content_marker)]
    remainder = page_block[index + len(content_marker) :]
    page_match = _LEADING_PAGE_MARKER_RE.match(remainder)
    if page_match is None:
        return [page_block]
    page_marker = page_match.group(1)
    body = remainder[page_match.end() :]
    lines = body.splitlines(keepends=True)

    # DOCX-style cell-per-line pages are vulnerable to row omissions; a few
    # long KOSA lines cannot be split safely without field boundaries.
    if (
        len(body) < 900
        or len(lines) < 60
        or len(_DENSE_RECALL_DATE_RE.findall(body)) < 20
    ):
        return [page_block]

    midpoint = len(lines) // 2
    overlap_lines = max(10, min(24, len(lines) // 6))
    left_end = midpoint + overlap_lines
    right_start = midpoint - overlap_lines
    if right_start <= 0 or left_end >= len(lines):
        return [page_block]
    first_body = "".join(lines[:left_end])
    second_body = "".join(lines[right_start:])
    if max(len(first_body), len(second_body)) * 100 >= len(body) * 85:
        return [page_block]
    prefix = header + page_marker
    return [prefix + first_body, prefix + second_body]


def plan_project_recall_page_chunks(
    document_blocks: str,
    *,
    max_chunks: int,
    max_pages: int = 12,
) -> list[str] | None:
    """Opt-in bounded page-level PROJECT recall on rich multi-page sources.

    Never infer rows or drop source pages. Every chunk keeps its document
    header/page marker. Only line-dense pages may gain one overlapping
    window within the existing call cap; other pages stay intact.
    The caller token-budgets and validates each project extraction.
    """
    if max_chunks < 3 or max_pages < 3:
        return None
    pages = [
        page
        for document in split_document_blocks(document_blocks)
        for page in split_block_by_pages(document)
    ]
    if not 3 <= len(pages) <= min(max_chunks, max_pages):
        return None
    if not all(re.search(r"\[PAGE\s+\d+\]\n", page) for page in pages):
        return None

    remaining_extra = max_chunks - len(pages)

    # Reserve extra calls for validated KOSA table rows before optional dense
    # line overlap; a single 17-row page can silently lose earlier projects.
    structured_windows: dict[int, list[str]] = {}
    for index, page in enumerate(pages):
        if remaining_extra <= 0:
            break
        windows = _split_structured_kosa_project_table_page(
            page, max_windows=remaining_extra + 1
        )
        if windows is not None:
            structured_windows[index] = windows
            remaining_extra -= len(windows) - 1

    planned: list[str] = []
    for index, page in enumerate(pages):
        if index in structured_windows:
            windows = structured_windows[index]
        else:
            windows = (
                _split_dense_project_recall_page(page)
                if remaining_extra > 0
                else [page]
            )
            remaining_extra -= len(windows) - 1
        planned.extend(windows)
    return planned


def split_text_into_bounded_chunks(text: str, *, max_chars: int) -> list[str]:
    """Structural body split only — fitness must be rechecked via token-count."""
    raw = text or ""
    if max_chars <= 0:
        return [raw] if raw else []
    if len(raw) <= max_chars:
        return [raw] if raw else []
    return [raw[i : i + max_chars] for i in range(0, len(raw), max_chars)]


def split_page_block_text(
    document_block: str, *, max_body_chars: int
) -> list[str]:
    """Re-split a single-page block into smaller body chunks.

    Preserves the document header and the original ``[PAGE n]`` marker on
    every subchunk. Never invents page numbers — only reuses a leading
    marker already present in the source body.
    """
    text = document_block or ""
    marker = "content:\n"
    idx = text.find(marker)
    if idx < 0:
        return split_text_into_bounded_chunks(text, max_chars=max_body_chars)
    header = text[: idx + len(marker)]
    body = text[idx + len(marker) :]
    page_marker = ""
    page_match = _LEADING_PAGE_MARKER_RE.match(body)
    if page_match:
        page_marker = page_match.group(1)
        page_body = body[len(page_marker) :]
    else:
        page_body = body
    if len(page_body) <= max_body_chars:
        return [text]
    pieces = split_text_into_bounded_chunks(page_body, max_chars=max_body_chars)
    return [f"{header}{page_marker}{piece}" for piece in pieces]


def plan_phase_source_chunks(
    document_blocks: str,
    *,
    budget_for_blocks,
) -> list[str]:
    """Plan CORE/PROJECT chunks down to document/page level only.

    ``budget_for_blocks(blocks) -> PromptChatBudget`` must use /v1/token-count
    for fit. Over-budget pages are returned as-is so the extract path can
    deepen body subchunks under phase split depth/call caps — the planner
    must not recursively fan out unbounded token-count calls.
    """
    root_budget = budget_for_blocks(document_blocks)
    if root_budget.fits:
        return [document_blocks]

    chunks: list[str] = []
    for doc_block in split_document_blocks(document_blocks) or [document_blocks]:
        doc_budget = budget_for_blocks(doc_block)
        if doc_budget.fits:
            chunks.append(doc_block)
            continue
        page_chunks = split_block_by_pages(doc_block)
        if len(page_chunks) <= 1:
            # Single page/body still over budget — defer deep split to extract.
            chunks.append(doc_block)
            continue
        # Page is the planner leaf; body deepening is extract-bounded.
        chunks.extend(page_chunks)
    return chunks or [document_blocks]


def plan_core_length_risk_presplit(
    document_blocks: str,
    *,
    budget_for_blocks,
    max_chunks: int,
) -> list[str] | None:
    """Refine a fitting multi-doc/page CORE chunk into verified-fit leaves.

    Intended for the ``root_over_budget`` planner path: a document (or
    multi-doc block) may still fit by ``/v1/token-count`` while spanning
    multiple original page boundaries, so a single Chat often truncates on
    length. When every structural leaf also fits and the leaf count fits
    ``max_chunks``, return those leaves.

    Returns ``None`` when pre-split must not run:
    - the chunk itself does not fit
    - fewer than two document/page units
    - any leaf would require body-char splitting or fails verified fit
    - packing to ``max_chunks`` cannot keep every leaf fitting
    - ``max_chunks < 2`` (caller lacks call budget for a split)

    Never estimates tokens locally and never forces unconditional splits.
    """
    if max_chunks < 2:
        return None
    text = document_blocks or ""
    if not text.strip():
        return None
    try:
        root_budget = budget_for_blocks(text)
    except Exception:
        return None
    if not root_budget.fits:
        return None

    docs = split_document_blocks(text) or [text]
    leaves: list[str] = []
    if len(docs) > 1:
        for doc in docs:
            try:
                doc_budget = budget_for_blocks(doc)
            except Exception:
                return None
            if doc_budget.fits:
                leaves.append(doc)
                continue
            pages = split_block_by_pages(doc)
            if len(pages) <= 1:
                # Would need body deepening — not a safe pre-Chat split.
                return None
            for page in pages:
                try:
                    page_budget = budget_for_blocks(page)
                except Exception:
                    return None
                if not page_budget.fits:
                    return None
                leaves.append(page)
    else:
        pages = split_block_by_pages(docs[0])
        if len(pages) <= 1:
            return None
        for page in pages:
            try:
                page_budget = budget_for_blocks(page)
            except Exception:
                return None
            if not page_budget.fits:
                return None
            leaves.append(page)

    if len(leaves) < 2:
        return None
    if len(leaves) > max_chunks:
        try:
            leaves = pack_phase_source_chunks(
                leaves,
                max_chunks=max_chunks,
                budget_for_blocks=budget_for_blocks,
            )
        except Exception:
            return None
    if len(leaves) < 2 or len(leaves) > max_chunks:
        return None
    for leaf in leaves:
        try:
            if not budget_for_blocks(leaf).fits:
                return None
        except Exception:
            return None
    return leaves


def merge_adjacent_source_chunks(left: str, right: str) -> str:
    """Merge adjacent prompt blocks, collapsing same-document page headers."""
    a = left or ""
    b = right or ""
    if not a.strip():
        return b
    if not b.strip():
        return a
    marker = "content:\n"
    ai = a.find(marker)
    bi = b.find(marker)
    if ai >= 0 and bi >= 0:
        header_a = a[: ai + len(marker)]
        header_b = b[: bi + len(marker)]
        if header_a == header_b:
            body_b = b[bi + len(marker) :]
            sep = "" if a.endswith("\n") or body_b.startswith("\n") else "\n"
            return f"{a}{sep}{body_b}"
    sep = "" if a.endswith("\n") or b.startswith("\n") else "\n"
    return f"{a}{sep}{b}"


def pack_phase_source_chunks(
    chunks: list[str],
    *,
    max_chunks: int,
    budget_for_blocks,
) -> list[str]:
    """Pack adjacent chunks so count ≤ max_chunks when token budget allows.

    Used by CORE adaptive planning so page-heavy splits cannot exceed the
    LLM call cap. Over-budget packed groups are still emitted as one chunk
    (extract path deepens); packing never invents content.
    """
    if max_chunks <= 0:
        return list(chunks) if chunks else []
    items = [c for c in chunks if c and str(c).strip()]
    if len(items) <= max_chunks:
        return items

    out: list[str] = []
    i = 0
    n = len(items)
    while i < n:
        slots_left = max_chunks - len(out)
        items_left = n - i
        if slots_left <= 0:
            break
        # Ensure remaining items can fit into remaining slots after this group.
        min_take = max(1, items_left - (slots_left - 1))
        take = min_take
        combined = items[i]
        for k in range(1, take):
            combined = merge_adjacent_source_chunks(combined, items[i + k])
        # Grow while still fitting and while we do not starve later slots.
        while take < items_left:
            # Keep at least one slot per remaining item after this group.
            if slots_left > 1 and (items_left - (take + 1)) > (slots_left - 1):
                break
            trial = merge_adjacent_source_chunks(combined, items[i + take])
            try:
                fits = bool(budget_for_blocks(trial).fits)
            except Exception:
                fits = False
            if not fits:
                break
            combined = trial
            take += 1
        out.append(combined)
        i += take
    return out or items


# Backward-compatible alias used by the PROJECT adaptive path.
plan_project_source_chunks = plan_phase_source_chunks


def isolated_core_risk(budget: PromptChatBudget) -> bool:
    """Conservative planning trigger only. Never infer token counts from characters."""
    # Keep all verified reserves. A 1:1 prompt/output target is a planning
    # heuristic for dense inputs, never a prediction of the model's output.
    input_limit = budget.context_window - budget.safety_margin_tokens - budget.output_reserve_tokens
    target = min(input_limit, budget.max_completion_tokens)
    return not budget.fits or budget.prompt_tokens > target


def _isolated_core_children(text, body_allowed):
    docs = split_document_blocks(text)
    if len(docs) > 1:
        return docs, True
    pages = split_block_by_pages(text)
    if len(pages) > 1:
        return pages, True
    header, sep, body = text.partition("content:\n")
    if not sep or not body_allowed:
        return [], False
    header += sep
    match = _LEADING_PAGE_MARKER_RE.match(body)
    if match:
        header += match.group()
        body = body[match.end():]
    # No synthetic page numbers or arbitrary cuts through a source row.
    lo, hi = len(body) - len(body.lstrip()), len(body.rstrip())
    cuts = [m.end() for m in re.finditer("\n", body) if lo < m.end() < hi]
    if not cuts:
        return [], False
    cut = min(cuts, key=lambda i: abs(len(body) - 2 * i))
    return [header + body[:cut], header + body[cut:]], False


def plan_isolated_core(
    blocks: str,
    root: PromptChatBudget,
    *,
    measure: Callable[[str], PromptChatBudget],
    max_calls: int,
    max_depth: int,
) -> list[tuple[str, int]]:
    """Plan all leaves before chat. Retain headers, page markers and complete lines.

    No speculative chat, weakened reserve, or fallback on a failed measurement.
    Return (text, depth) in source order. Planning snapshots never authorize sending.
    """
    if max_calls < 1 or max_depth < 0 or not blocks.strip():
        raise ValueError("CORE_PLAN_LIMIT")
    # One immutable source per plan. Reuse exact planning measurements only.
    seen = {blocks: root}

    def budget(text):
        if text not in seen:
            seen[text] = measure(text)
        return seen[text]

    pending = [(blocks, 0, True)]
    leaves = []
    while pending:
        text, depth, allow_body = pending.pop()
        current = budget(text)
        if isolated_core_risk(current) and depth < max_depth:
            parts, structural = _isolated_core_children(text, allow_body or not current.fits)
            slots = max_calls - len(leaves) - len(pending)
            if parts and len(parts) <= slots:
                # One preventive body cut per page. Further cuts require a real overflow.
                pending.extend((part, depth + 1, structural) for part in reversed(parts))
                continue
        if not current.fits or len(leaves) >= max_calls:
            raise ValueError("CORE_PLAN_EXHAUSTED")
        leaves.append((text, depth))
    return leaves


class IsolatedCorePlanError(ValueError):
    """A complete, safe pre-chat plan could not be established."""


@dataclass(frozen=True)
class IsolatedCoreLeaf:
    blocks: str
    depth: int
    budget: PromptChatBudget
    completion_tokens: int


def isolated_core_completion_tokens(budget: PromptChatBudget) -> int | None:
    """Reserve at least the configured output and the exact prompt token count.

    The 1:1 target is the existing preventive heuristic, not an output-length
    prediction. R6 allocates verified residual context *before* sending rather
    than falling back to the lower ratio cap or retrying a truncated response.
    The configured reserve and safety margin never decrease.
    """
    if not budget.fits:
        return None
    target = max(budget.output_reserve_tokens, budget.prompt_tokens)
    residual = budget.context_window - budget.prompt_tokens - budget.safety_margin_tokens
    if target > residual:
        return None
    return target


def _same_isolated_core_budget_contract(
    first: PromptChatBudget, second: PromptChatBudget,
) -> bool:
    return (
        not token_count_route_changed(first, second)
        and first.enable_thinking == second.enable_thinking
        and first.output_reserve_tokens == second.output_reserve_tokens
        and first.safety_margin_tokens == second.safety_margin_tokens
    )


def recheck_isolated_core_completion(
    planned: PromptChatBudget, fresh: PromptChatBudget,
) -> int:
    """Fresh count must still match the all-source plan; no fallback or replay."""
    if (
        not _same_isolated_core_budget_contract(planned, fresh)
        or planned.prompt_tokens != fresh.prompt_tokens
    ):
        raise IsolatedCorePlanError("CORE_PLAN_DRIFT")
    limit = isolated_core_completion_tokens(fresh)
    if limit is None or limit != isolated_core_completion_tokens(planned):
        raise IsolatedCorePlanError("CORE_PLAN_OUTPUT_UNVERIFIED")
    return limit


def plan_isolated_core_r6(
    blocks: str,
    root: PromptChatBudget,
    *,
    measure: Callable[[str], PromptChatBudget],
    max_calls: int,
    max_depth: int,
) -> list[IsolatedCoreLeaf]:
    """Plan every intact source leaf before any Chat, or fail the whole plan.

    R2 could admit a leaf with residual length risk after one preventive split.
    R6 continues splitting only at document/page/full-line boundaries and only
    within the existing depth/call limits. Fixed prompt overhead, missing safe
    boundaries or exhausted slots are a HOLD, not a reason to lower reserves.
    """
    if max_calls < 1 or max_depth < 0 or not blocks.strip():
        raise IsolatedCorePlanError("CORE_PLAN_LIMIT")
    pending = [(blocks, 0, root)]
    leaves: list[IsolatedCoreLeaf] = []
    seen = {blocks: root}

    def budget(text: str) -> PromptChatBudget:
        if text not in seen:
            seen[text] = measure(text)
        current = seen[text]
        if not _same_isolated_core_budget_contract(root, current):
            raise IsolatedCorePlanError("CORE_PLAN_DRIFT")
        return current

    while pending:
        text, depth, current = pending.pop()
        limit = isolated_core_completion_tokens(current)
        if limit is not None:
            leaves.append(IsolatedCoreLeaf(text, depth, current, limit))
            continue
        if depth >= max_depth:
            raise IsolatedCorePlanError("CORE_PLAN_DEPTH_EXHAUSTED")
        parts, _ = _isolated_core_children(text, True)
        if not parts or len(parts) < 2 or any(part == text for part in parts):
            raise IsolatedCorePlanError("CORE_PLAN_NO_SAFE_BOUNDARY")
        slots = max_calls - len(leaves) - len(pending)
        if len(parts) > slots:
            raise IsolatedCorePlanError("CORE_PLAN_CALLS_EXHAUSTED")
        children = [(part, depth + 1, budget(part)) for part in parts]
        pending.extend(reversed(children))

    if not leaves or len(leaves) > max_calls:
        raise IsolatedCorePlanError("CORE_PLAN_CALLS_EXHAUSTED")
    return leaves
