"""V48-B1: synthetic OOXML only; no private source, DB or AI provider."""
from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

import pytest

from app.modules.analysis.pptx_native_certifications import (
    PptxCertificationExtractionError,
    certification_name_key,
    extract_pptx_native_certifications,
)

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC = "00000000-0000-4000-8000-000000000001"
NAMES = ["가상정보기사", "EXAMPLE OCP 9i", "TEST-UX CSA", "DEMO ITIL"]
VALUE = "가상정보기사, EXAMPLE OCP 9i\nTEST-UX CSA, DEMO ITIL"


def cell(text="", attrs=""):
    paras = "".join(
        f"<a:p><a:r><a:t>{escape(line)}</a:t></a:r></a:p>"
        for line in text.split("\n")
    )
    return f"<a:tc {attrs}><a:txBody>{paras}</a:txBody></a:tc>"


def table(*rows):
    width = len(rows[0])
    grid = "<a:tblGrid>" + "<a:gridCol w='100'/>" * width + "</a:tblGrid>"
    body = "".join("<a:tr h='100'>" + "".join(row) + "</a:tr>" for row in rows)
    return f"<p:graphicFrame><a:graphic><a:graphicData><a:tbl>{grid}{body}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"


def slide(*frames, attrs=""):
    return f'<p:sld xmlns:p="{P}" xmlns:a="{A}" {attrs}><p:cSld><p:spTree>{"".join(frames)}</p:spTree></p:cSld></p:sld>'


def package(slides, order=None, *, external=False, extra=None):
    order = list(slides) if order is None else order
    ids = "".join(f'<p:sldId id="{256+i}" r:id="rId{n}"/>' for i, n in enumerate(order))
    presentation = f'<p:presentation xmlns:p="{P}" xmlns:r="{R}"><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>'
    rels = "".join(
        f'<Relationship Id="rId{n}" Type="{R}/slide" Target="slides/slide{n}.xml"'
        + (' TargetMode="External"' if external else "") + "/>"
        for n in slides
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ppt/presentation.xml", presentation)
        z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships xmlns="{REL}">{rels}</Relationships>')
        for n, xml in slides.items():
            z.writestr(f"ppt/slides/slide{n}.xml", xml)
        for path, data in (extra or {}).items():
            z.writestr(path, data)
    return buf.getvalue()


def extract(raw, pages):
    return extract_pptx_native_certifications(raw, document_id=DOC, page_texts=pages)


def simple(value=VALUE, label="자 격 증"):
    return package({1: slide(table([cell(label), cell(value)]))})


def test_split_cell_preserves_native_names_and_literal_page_quotes():
    raw = package({1: slide(table(
        [cell("이름"), cell("합성사용자"), cell("직책"), cell("시험")],
        [cell("근무경력"), cell("3년"), cell("자 격 증"), cell(VALUE)],
    ))})
    page = "근무경력 3년 자 격 증\n가상정보기사, example  OCP\n9i\nTEST-UX CSA, DEMO ITIL"
    result = extract(raw, {1: page})
    assert [x.certification_name for x in result] == NAMES
    assert all(x.quote_text in page and x.document_id == DOC and x.page_no == 1 for x in result)
    assert result[1].quote_text == "example  OCP\n9i"
    assert [(x.table_index, x.row_index, x.label_column, x.value_column, x.item_index)
            for x in result] == [(1, 1, 2, 3, i) for i in range(4)]


def test_horizontal_merge_resolves_value_cell_without_borrowing_adjacent_field():
    raw = package({1: slide(table([
        cell("자 격 증", 'gridSpan="2"'), cell("", 'hMerge="1"'),
        cell(VALUE, 'gridSpan="2"'), cell("", 'hMerge="1"'),
        cell("직책"), cell("시험"),
    ]))})
    result = extract(raw, {1: VALUE + "\n시험"})
    assert [x.certification_name for x in result] == NAMES
    assert all(x.label_column == 0 and x.value_column == 2 for x in result)


@pytest.mark.parametrize("label", ["자격증", "자 격 사 항：", "CERTIFICATIONS:", "보유 자격증"])
def test_explicit_labels(label):
    assert [x.certification_name for x in extract(simple(label=label), {1: VALUE})] == NAMES


def test_presentation_order_not_numeric_filename_and_table_index():
    raw = package({1: slide(table([cell("비고"), cell("기술")])),
                   7: slide(table([cell("비고"), cell("기술")]),
                            table([cell("자격증"), cell(VALUE)]))}, order=[7, 1])
    result = extract(raw, {1: VALUE, 2: "기술"})
    assert len(result) == 4
    assert all(x.page_no == 1 and x.table_index == 2 for x in result)


@pytest.mark.parametrize("value", [
    "없음", "취득 예정", "DEMO ITIL, 미취득", "DEMO ITIL, 2020.01",
    "발급기관", "시험 준비 중", "교육 수료", "N/A",
    "DEMO ITIL / TEST-UX CSA", "DEMO ITIL, 비고",
])
def test_ambiguous_value_cell_is_not_partially_recovered(value):
    assert extract(simple(value), {1: value}) == ()


@pytest.mark.parametrize("label", ["보유기술", "프로젝트 자격증", "자격증 교육", "자격증명", "학력"])
def test_non_authoritative_label(label):
    assert extract(simple(label=label), {1: VALUE}) == ()


def test_project_table_does_not_supply_person_certifications():
    raw = package({1: slide(table(
        [cell("사업명"), cell("담당업무"), cell("비고")],
        [cell("자격증"), cell("DEMO ITIL"), cell("기술")],
    ))})
    assert extract(raw, {1: "사업명 담당업무 비고 자격증 DEMO ITIL 기술"}) == ()


@pytest.mark.parametrize("row", [
    [cell("자격증", 'gridSpan="2"'), cell(VALUE)],
    [cell("자격증", 'rowSpan="2"'), cell(VALUE)],
    [cell("자격증"), cell(VALUE, 'hMerge="1"')],
    [cell("자격증", 'gridSpan="2"'), cell("unexpected", 'hMerge="1"'), cell(VALUE)],
    [cell("자격증"), cell(VALUE, 'vMerge="1"')],
])
def test_invalid_or_vertical_merge_is_not_guessed(row):
    assert extract(package({1: slide(table(row))}), {1: VALUE}) == ()


def test_missing_or_wrong_page_quote_fails_entire_cell():
    raw = package({1: slide(table([cell("자격증"), cell(VALUE)])), 2: slide()})
    assert extract(raw, {1: VALUE.replace("DEMO ITIL", "DEMO ITIL2"), 2: VALUE}) == ()
    assert extract(raw, {1: "", 2: VALUE}) == ()


def test_same_name_in_independent_cells_keeps_both_source_locations():
    raw = package({1: slide(table(
        [cell("자격증"), cell("DEMO ITIL")],
        [cell("자격증"), cell("DEMO ITIL")],
    ))})
    result = extract(raw, {1: "DEMO ITIL"})
    assert len(result) == 2
    assert [x.row_index for x in result] == [0, 1]


def test_soft_line_break_and_run_boundaries():
    value = '<a:tc><a:txBody><a:p><a:r><a:t>TEST-UX </a:t></a:r><a:r><a:t>CSA</a:t></a:r><a:br/><a:r><a:t>DEMO ITIL</a:t></a:r></a:p></a:txBody></a:tc>'
    raw = package({1: slide(table([cell("자격증"), value]))})
    assert [x.certification_name for x in extract(raw, {1: VALUE})] == NAMES[2:]


@pytest.mark.parametrize("pages", [{}, {2: VALUE}, {1: VALUE, 2: VALUE}, {True: VALUE}])
def test_slide_page_mismatch_rejected(pages):
    with pytest.raises(PptxCertificationExtractionError, match="SLIDE_PAGE_MISMATCH"):
        extract(simple(), pages)


def test_hidden_slide_and_external_slide_rejected():
    with pytest.raises(PptxCertificationExtractionError, match="HIDDEN_OR_INVALID_SLIDE"):
        extract(package({1: slide(attrs='show="0"')}), {1: VALUE})
    with pytest.raises(PptxCertificationExtractionError, match="INVALID_SLIDE_TARGET"):
        extract(package({1: slide()}, external=True), {1: VALUE})


def test_duplicate_slide_and_invalid_package_rejected():
    with pytest.raises(PptxCertificationExtractionError, match="INVALID_SLIDE_ORDER"):
        extract(package({1: slide()}, order=[1, 1]), {1: VALUE, 2: VALUE})
    with pytest.raises(PptxCertificationExtractionError, match="INVALID_PACKAGE"):
        extract(b"not a zip", {1: VALUE})


def test_dtd_rejected_without_expansion():
    raw = package({1: '<!DOCTYPE x [<!ENTITY e "test">]>' + slide()})
    with pytest.raises(PptxCertificationExtractionError, match="UNSAFE_XML"):
        extract(raw, {1: VALUE})


def test_name_key_does_not_collapse_distinct_credential_versions_or_punctuation():
    assert certification_name_key("ＥＸＡＭＰＬＥ  OCP 9i") == "example ocp 9i"
    assert certification_name_key("EXAMPLE OCP 9i") != certification_name_key("EXAMPLE OCP 10g")
    assert certification_name_key("TEST-UX CSA") != certification_name_key("TEST UX CSA")
