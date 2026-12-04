"""V42-D3 native row inventory tests (synthetic OOXML, no private fixtures)."""
from io import BytesIO
from xml.sax.saxutils import escape
import zipfile

import pytest

from app.modules.analysis.docx_native_project_inventory import (
    extract_native_project_tables,
)


NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def cell(value="", *, span=1, merge=None):
    props = f'<w:gridSpan w:val="{span}"/>' if span != 1 else ""
    if merge is not None:
        props += f'<w:vMerge w:val="{merge}"/>' if merge else '<w:vMerge/>'
    return (
        f'<w:tc><w:tcPr>{props}</w:tcPr><w:p><w:r>'
        f'<w:t>{escape(value)}</w:t></w:r></w:p></w:tc>'
    )


def row(*cells):
    return '<w:tr>' + ''.join(cells) + '</w:tr>'


def table(width, *rows):
    return (
        '<w:tbl><w:tblGrid>' + '<w:gridCol/>' * width + '</w:tblGrid>'
        + ''.join(rows) + '</w:tbl>'
    )


def docx(*tables):
    buf = BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('word/document.xml', (
            f'<w:document xmlns:w="{NS}"><w:body>'
            + ''.join(tables) + '</w:body></w:document>'
        ))
    return buf.getvalue()


HEADER = row(*(cell(x) for x in ('사업명', '기간', '역할', '담당업무 상세', '발주처')))


def data(title, period, duty='검증 업무'):
    return row(*(cell(x) for x in (title, period, '개발', duty, '고객')))


def test_two_row_skill_inventory_and_date_anomalies():
    labels = ('프로젝트명', '참여 기간', '고 객 사', '근무회사', '역 할')
    first = row(*(cell(x, merge='restart') for x in labels), cell('개발환경', span=2))
    second = row(*(cell(merge='') for _ in labels), cell('OS'), cell('업무 내용'))
    def project(title, period):
        return row(*(cell(x) for x in (title, period, '고객', '회사', 'TA/SE', 'Linux', '업무')))
    result, = extract_native_project_tables(docx(table(7, first, second,
        project('2020.12.2020.5', '2020.12.1 2021.05.31'),
        project('실제 프로젝트', '2020.05.29~'),
    )))
    assert result.complete
    a, b = result.rows
    assert (a.table_index, a.row_index, b.row_index) == (0, 2, 3)
    assert a.project_name_raw == '2020.12.2020.5'
    assert a.title_requires_review and not a.period_requires_review
    assert (a.start_date, a.end_date) == ('2020.12', '2021.05')
    assert a.duty_raw == '업무' and a.company_raw == '회사'
    assert not b.title_requires_review and b.period_requires_review
    assert (b.start_date, b.end_date) == ('2020.05', None)
    assert b.period_raw == '2020.05.29~'


def test_legacy_career_table_and_employment_exclusion():
    employment = table(4, row(*(cell(x) for x in ('회사명', '기간', '직위', '담당업무'))),
                       row(*(cell(x) for x in ('회사', '2020.01~2021.01', '사원', '업무'))))
    result, = extract_native_project_tables(docx(employment, table(5, HEADER,
        data('프로젝트 1', '2022.04 ~ 2022.12'),
        data('프로젝트 2', '2023.01 ~ 2023.05'),
    )))
    assert result.table_index == 1 and result.complete
    assert [r.project_name_raw for r in result.rows] == ['프로젝트 1', '프로젝트 2']
    assert all(not r.period_requires_review for r in result.rows)


@pytest.mark.parametrize(('period', 'start', 'end', 'review'), [
    ('2021.01~2021.02', '2021.01', '2021.02', False),
    ('2021/01/31 2021/02/28', '2021.01', '2021.02', False),
    ('2021-01-31～2021-02-28', '2021.01', '2021.02', False),
    ('2021.02.30~2021.03.01', None, None, True),
    ('2021.13~2022.01', None, None, True),
    ('2022.01~2021.12', None, None, True),
    ('2021.01~현재', None, None, True),
    ('2021.01', '2021.01', None, True),
    ('2021.01.2022.02', None, None, True),
    ('', None, None, True),
])
def test_date_preservation(period, start, end, review):
    result, = extract_native_project_tables(docx(table(5, HEADER, data('실제 사업', period))))
    item, = result.rows
    assert item.period_raw == period
    assert (item.start_date, item.end_date, item.period_requires_review) == (start, end, review)


def test_continuation_and_merged_data_do_not_invent_identity():
    continuation = row(cell(merge=''), cell('2020.01~2020.02'), cell('개발'), cell('업무'), cell('고객'))
    merged = row(cell('합쳐진 값', span=2), cell('개발'), cell('업무'), cell('고객'))
    result, = extract_native_project_tables(docx(table(5, HEADER, data('정상 사업', '2020.01~2020.02'), continuation, merged)))
    assert not result.complete
    assert result.rejected_row_indexes == (2, 3)
    assert len(result.rows) == 1


def test_ambiguous_or_invalid_grid_is_not_recognized():
    duplicate = row(*(cell(x) for x in ('사업명', '프로젝트명', '기간', '역할', '담당업무', '고객사')))
    assert extract_native_project_tables(docx(table(6, duplicate, row(*(cell('x') for _ in range(6)))))) == ()
    assert extract_native_project_tables(docx(table(5, HEADER, row(cell('broken'))))) == ()
    assert extract_native_project_tables(b'not a zip') == ()
