"""PyMuPDF-based PDF page text extraction."""

from __future__ import annotations

import logging
import math

import pymupdf

from app.modules.document_processing.types import (
    MIN_TEXT_CHARS_FOR_READY_PAGE,
    ExtractedPage,
    ExtractionResult,
)

logger = logging.getLogger(__name__)


# Deliberately limited to sparse-text PPTX preview pages.
PPTX_VISUAL_TEXT_LIMIT = 100
PPTX_IMAGE_COVERAGE_THRESHOLD = 0.40
PPTX_IMAGE_COVERAGE_KEY = "pptx_image_coverage"
_MAX_IMAGE_RECTS = 256


def pptx_image_coverage(page: pymupdf.Page) -> float | None:
    """Union of clipped image bounding boxes / page area; no rendering or OCR.

    PyMuPDF image coordinates are unrotated. Bound the union computation;
    unknown geometry must never grant additional VLM authority.
    """
    try:
        bounds = page.rect * page.derotation_matrix
        area = bounds.get_area()
        if not math.isfinite(area) or area <= 0:
            return None
        images = page.get_image_info(hashes=False, xrefs=False)
        if len(images) > _MAX_IMAGE_RECTS:
            return None
        rects = []
        for item in images:
            rect = pymupdf.Rect(item["bbox"])
            if not all(math.isfinite(v) for v in rect):
                return None
            rect = rect & bounds
            if not rect.is_empty:
                rects.append(rect)
        # Sweep x slabs and merge y intervals: overlapping images count once.
        xs = sorted({x for rect in rects for x in (rect.x0, rect.x1)})
        covered = 0.0
        for left, right in zip(xs, xs[1:]):
            intervals = sorted(
                (rect.y0, rect.y1) for rect in rects
                if rect.x0 < right and rect.x1 > left
            )
            end = -math.inf
            height = 0.0
            for low, high in intervals:
                height += max(0.0, high - max(low, end))
                end = max(end, high)
            covered += (right - left) * height
        return min(1.0, max(0.0, covered / area))
    except Exception as exc:
        logger.info("pptx image geometry unavailable error_type=%s", type(exc).__name__)
        return None


def pptx_visual_needs_vlm(text: str, coverage: object) -> bool:
    return (
        len(text.strip()) < PPTX_VISUAL_TEXT_LIMIT
        and isinstance(coverage, (int, float))
        and not isinstance(coverage, bool)
        and math.isfinite(coverage)
        and PPTX_IMAGE_COVERAGE_THRESHOLD <= coverage <= 1.0
    )


def extract_pdf_pages(pdf_bytes: bytes, *, pptx_preview: bool = False) -> ExtractionResult:
    """Extract per-page text from a PDF. Does not call VLM/OCR."""
    pages: list[ExtractedPage] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for index in range(doc.page_count):
            page = doc.load_page(index)
            text = page.get_text("text") or ""
            stripped = text.strip()
            layout = None
            if len(stripped) < MIN_TEXT_CHARS_FOR_READY_PAGE:
                layout = {"needs_vlm": True, "text_chars": len(stripped)}
            if pptx_preview and MIN_TEXT_CHARS_FOR_READY_PAGE <= len(stripped) < PPTX_VISUAL_TEXT_LIMIT:
                coverage = pptx_image_coverage(page)
                if coverage is not None:
                    layout = {
                        **(layout or {}),
                        PPTX_IMAGE_COVERAGE_KEY: coverage,
                        "needs_vlm": pptx_visual_needs_vlm(stripped, coverage),
                        "text_chars": len(stripped),
                    }
            pages.append(
                ExtractedPage(
                    page_no=index + 1,
                    extracted_text=text if text else None,
                    extraction_method="TEXT_PARSER",
                    layout_json=layout,
                )
            )
        page_count = int(doc.page_count)
    return ExtractionResult(
        pages=pages,
        page_count=page_count,
        preview_pdf_bytes=None,
        uses_original_as_preview=True,
    )


def build_minimal_pdf_with_text(text: str = "TalentScope test page") -> bytes:
    """Utility for tests: single-page PDF with drawable text."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data
