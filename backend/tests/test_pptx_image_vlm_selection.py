"""V47-C2: synthetic preview PDFs; no live AI or storage."""
from __future__ import annotations

import io
from uuid import uuid4

import pymupdf
import pytest

from app.ai.providers.vlm import FakeVLMProvider
from app.core.config import Settings
from app.modules.analysis.source_builder import (
    AnalysisSourceBuilder, DocumentSnapshot, PageSnapshot,
)
from app.modules.document_processing.parsers.pdf import (
    PPTX_IMAGE_COVERAGE_KEY, extract_pdf_pages, pptx_image_coverage,
)
from app.storage.base import StoredObject

TITLE = "Synthetic certificate heading"
DENSE = "Native text " * 12
TRANSCRIBED = "Synthetic credential ABC"


def _preview(*specs):
    """Each spec is (text, rectangles); image data is generated in memory."""
    with pymupdf.open() as doc:
        image = pymupdf.Pixmap(pymupdf.csRGB, 8, 8, bytes([80, 100, 120]) * 64, False)
        for text, rects in specs:
            page = doc.new_page(width=600, height=400)
            for rect in rects:
                page.insert_image(pymupdf.Rect(*rect), stream=image.tobytes("png"),
                                  keep_proportion=False)
            page.insert_text((20, 25), text, fontsize=8)
        return doc.tobytes()


LARGE = (50, 50, 550, 350)  # 62.5%
SMALL = (20, 50, 70, 100)


class _Storage:
    def __init__(self, pdf):
        self.pdf = pdf
        self.calls = 0

    def get(self, key, *, byte_range=None):
        assert key == "preview"
        self.calls += 1
        if self.pdf is None:
            raise OSError("synthetic missing preview")
        return StoredObject(body=io.BytesIO(self.pdf), content_length=len(self.pdf))


def _snapshot(pdf, *, fresh=False, extension="pptx", preview=True):
    result = extract_pdf_pages(pdf, pptx_preview=fresh)
    return DocumentSnapshot(
        id=uuid4(), original_filename="synthetic." + extension, extension=extension,
        mime_type=None, storage_key="original", preview_storage_key="preview" if preview else None,
        document_type_code="DOC-OTHER", document_type_name=None, version_no=1,
        person_id=uuid4(), pages=[
            PageSnapshot(p.page_no, p.extracted_text, p.layout_json, p.extraction_method)
            for p in result.pages
        ],
    )


def _builder(pdf, *, budget=5, vlm=None):
    storage = _Storage(pdf)
    settings = Settings(
        _env_file=None, analysis_max_vlm_pages=budget,
        analysis_vlm_table_banding_enabled=False,
    )
    return AnalysisSourceBuilder(storage, settings=settings, vlm=vlm), storage


def test_pptx_new_extraction_only_marks_sparse_large_image_pages():
    pdf = _preview((TITLE, [LARGE]), (TITLE, [SMALL]), (TITLE, []), (DENSE, [LARGE]))
    ordinary = extract_pdf_pages(pdf)
    pptx = extract_pdf_pages(pdf, pptx_preview=True)
    assert [p.extracted_text for p in ordinary.pages] == [p.extracted_text for p in pptx.pages]
    assert all(p.layout_json is None for p in ordinary.pages)
    assert pptx.pages[0].layout_json[PPTX_IMAGE_COVERAGE_KEY] == pytest.approx(0.625)
    assert pptx.pages[0].layout_json["needs_vlm"] is True
    assert pptx.pages[1].layout_json["needs_vlm"] is False
    assert pptx.pages[2].layout_json[PPTX_IMAGE_COVERAGE_KEY] == 0
    assert pptx.pages[3].layout_json is None


def test_overlapping_images_and_rotation_do_not_inflate_coverage():
    rect = (20, 50, 320, 250)  # 25%, twice still 25%
    with pymupdf.open(stream=_preview((TITLE, [rect, rect])), filetype="pdf") as doc:
        assert pptx_image_coverage(doc[0]) == pytest.approx(0.25)
        doc[0].set_rotation(90)
        assert pptx_image_coverage(doc[0]) == pytest.approx(0.25)


@pytest.mark.parametrize("fresh", [False, True])
def test_pptx_vlm_selection_preserves_text_and_cas_snapshot(fresh):
    pdf = _preview((TITLE, [LARGE]), (TITLE, [SMALL]), (TITLE, []), (DENSE, [LARGE]))
    doc = _snapshot(pdf, fresh=fresh)
    original_layout = doc.pages[0].layout_json
    original_text = doc.pages[0].extracted_text
    vlm = FakeVLMProvider(TRANSCRIBED)
    builder, storage = _builder(pdf, vlm=vlm)
    bundle = builder.build([doc])
    assert bundle.blocks[0].error is None
    assert vlm.calls == bundle.total_vlm_pages == 1
    assert storage.calls == 1
    assert len(bundle.vlm_transcriptions) == 1
    item = bundle.vlm_transcriptions[0]
    assert item.page_no == 1 and item.extraction_method == "HYBRID"
    assert item.expected_layout_json == original_layout
    assert item.expected_extracted_text == original_text
    assert item.persisted_text == original_text.strip() + "\n" + TRANSCRIBED
    assert doc.pages[0].layout_json == original_layout
    assert doc.pages[0].extracted_text == original_text
    assert TRANSCRIBED in bundle.build_prompt_source(10000).page_texts[(str(doc.id), 1)]


def test_pptx_budget_and_completed_page_reuse():
    pdf = _preview(*[(TITLE, [LARGE])] * 4)
    doc = _snapshot(pdf)
    vlm = FakeVLMProvider(TRANSCRIBED)
    doc.pages[0].extraction_method = "HYBRID"
    builder, storage = _builder(pdf, budget=1, vlm=vlm)
    bundle = builder.build([doc])
    assert bundle.blocks[0].error is None
    assert vlm.calls == bundle.total_vlm_pages == 1
    assert [item.page_no for item in bundle.vlm_transcriptions] == [2]
    assert storage.calls == 1


@pytest.mark.parametrize("kind", ["pdf", "docx", "no_preview", "no_provider", "zero_budget"])
def test_unrelated_or_unavailable_pages_do_not_open_preview(kind):
    pdf = _preview((TITLE, [LARGE]))
    doc = _snapshot(pdf, extension=kind if kind in ("pdf", "docx") else "pptx",
                    preview=kind != "no_preview")
    vlm = FakeVLMProvider(TRANSCRIBED)
    builder, storage = _builder(pdf, budget=0 if kind == "zero_budget" else 5,
                                vlm=None if kind == "no_provider" else vlm)
    bundle = builder.build([doc])
    assert bundle.blocks[0].error is None
    assert vlm.calls == storage.calls == bundle.total_vlm_pages == 0
    assert TITLE in bundle.blocks[0].text


def test_missing_preview_is_attempted_once_and_keeps_original_text():
    pdf = _preview((TITLE, [LARGE]), (TITLE, [LARGE]))
    doc = _snapshot(pdf)
    vlm = FakeVLMProvider(TRANSCRIBED)
    builder, storage = _builder(None, vlm=vlm)
    bundle = builder.build([doc])
    assert bundle.blocks[0].error is None
    assert storage.calls == 1 and vlm.calls == 0
    assert bundle.blocks[0].text.count(TITLE) == 2
