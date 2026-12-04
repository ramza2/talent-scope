"""V42-D4 synthetic source-authority regression (no AI/DB)."""
from io import BytesIO
from xml.sax.saxutils import escape
import zipfile

from app.ai.schemas.profile_candidate import ProfileCandidateDocument
from app.modules.analysis.docx_native_project_authority import (
    bind_native_docx_project_authority,
)


DOC = "00000000-0000-0000-0000-000000000001"
NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
HEADER = ("프로젝트명", "참여 기간", "고객사", "역할", "업무 내용")
ROWS = [
    ("2020.12.2020.5", "2020.12.1 2021.05.31", "고객A", "TA/SE", "Linux 운영"),
    ("결제 운영 시스템", "2020.05.29~", "고객B", "SE", "Oracle 관리"),
    ("통합 정보자원 구축 프로젝트 (노후 장비 교체 사업)", "2019.07.01~2020.03.20", "고객C", "TA", "VMware 이관"),
]
PAGES = {
    1: "경력 요약\n결제 운영 시스템\n2020.05.29~",
    2: "SKILL INVENTORY\n프로젝트명\n참여 기간\n고객사\n역할\n업무 내용\n"
       "2020.12.2020.5\n2020.12.1\n2021.05.31\n고객A\nTA/SE\nLinux 운영\n"
       "결제 운영 시스템\n2020.05.29~\n고객B\nSE\nOracle 관리\n"
       "통합 정보자원 구축 프로젝트\n2019.07.01~2020.03.20\n고객C\nTA\nVMware 이관",
    3: "(노후 장비 교체 사업)\n추가 업무",
}


def docx(rows=ROWS):
    def cell(value):
        return f"<w:tc><w:p><w:r><w:t>{escape(value)}</w:t></w:r></w:p></w:tc>"
    def row(values):
        return "<w:tr>" + "".join(cell(v) for v in values) + "</w:tr>"
    xml = (f'<w:document xmlns:w="{NS}"><w:body><w:tbl><w:tblGrid>'
           + "<w:gridCol/>" * 5 + "</w:tblGrid>"
           + row(HEADER) + "".join(row(r) for r in rows)
           + "</w:tbl></w:body></w:document>")
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return stream.getvalue()


def bind(pages=PAGES, *, prompt=None, rows=ROWS):
    return bind_native_docx_project_authority(
        docx(rows), document_id=DOC, original_pages=pages,
        prompt_pages=pages if prompt is None else prompt,
    )


def ref(quote, page=2):
    return {"document_id": DOC, "page_no": page, "quote_text": quote}


def test_authority_all_rows_split_title_and_literal_quotes():
    authority = bind()
    assert authority is not None
    assert len(authority.rows) == 3
    assert authority.review_indexes() == {0, 1}
    assert [r.page_no for r in authority.rows[2].refs] == [2, 3]
    assert authority.rows[1].refs[0].page_no == 2
    for row in authority.rows:
        for source in row.refs:
            assert source.quote_text in PAGES[source.page_no]
    meta = authority.metadata()
    assert meta["row_count"] == 3 and meta["review_row_count"] == 2
    assert meta["rows"][1]["period_raw"] == "2020.05.29~"


def test_source_roots_replace_hallucinated_projects_and_preserve_core():
    authority = bind()
    assert authority is not None
    extracted = ProfileCandidateDocument.model_validate({
        "profile": {"name": "Synthetic Person"},
        "projects": [
            {"project_name": "허위 사업", "customer_name": "고객A",
             "start_date": "2020.12", "end_date": "2021.05",
             "source_refs": [ref("Linux 운영")]},
            {"project_name": "결제 운영 시스템", "customer_name": "고객B",
             "start_date": "2020-05-29", "end_date": None,
             "responsibilities": "LLM이 생성한 업무",
             "skills": [
                 {"code": "TECH-ORACLE", "source_refs": [ref("Oracle 관리")]},
                 {"code": "TECH-LINUX", "source_refs": [ref("Linux 운영")]},
                 {"code": "TECH-FAKE", "source_refs": [ref("원문 없는 기술")]},
             ]},
        ],
    })
    assembled = authority.assemble(extracted)
    assert assembled.profile == extracted.profile
    assert authority.preserves_roots(assembled)
    assert [p.project_name for p in assembled.projects] == [r[0] for r in ROWS]
    assert assembled.projects[1].responsibilities == "Oracle 관리"
    assert assembled.projects[1].end_date is None
    assert [r.code for r in assembled.projects[1].skills] == ["TECH-ORACLE"]
    changed = assembled.model_copy(update={"projects": assembled.projects[:-1]})
    assert not authority.preserves_roots(changed)


def test_no_llm_projects_still_builds_native_rows_without_relations():
    authority = bind()
    assert authority is not None
    assembled = authority.assemble(ProfileCandidateDocument())
    assert authority.preserves_roots(assembled)
    assert len(assembled.projects) == 3
    assert all(not p.jobs and not p.skills for p in assembled.projects)


def test_ambiguous_missing_or_out_of_scope_evidence_declines_authority():
    assert bind({**PAGES, 3: "다른 내용"}) is None
    assert bind({**PAGES, 2: PAGES[2].replace("SKILL INVENTORY", "경력 기술")}) is None
    assert bind(prompt={1: PAGES[1], 2: PAGES[2]}) is None
    assert bind(prompt={**PAGES, 3: "잘린 프롬프트"}) is None
    assert bind({**PAGES, 2: PAGES[2] + "\n결제 운영 시스템\n2020.05.29~"}) is None
    assert bind(rows=ROWS + [ROWS[1]]) is None


def test_multiple_llm_identity_matches_do_not_transfer_relations():
    authority = bind()
    assert authority is not None
    project = {
        "project_name": ROWS[1][0], "customer_name": ROWS[1][2],
        "start_date": "2020.05",
        "skills": [{"code": "TECH-ORACLE", "source_refs": [ref("Oracle 관리")]}],
    }
    assembled = authority.assemble(ProfileCandidateDocument.model_validate({
        "projects": [project, project],
    }))
    assert authority.preserves_roots(assembled)
    assert assembled.projects[1].skills == []
