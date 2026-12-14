"""CORE education / certification quality guards (dedupe, OCR, issuer)."""

from __future__ import annotations

from app.ai.schemas.profile_candidate import (
    CertificationCandidate,
    EducationCandidate,
    EmploymentCandidate,
    ProfileCandidate,
    ProfileCandidateDocument,
    ProjectCandidate,
    SourceRef,
)
from app.modules.analysis.candidate_quality_guards import (
    apply_candidate_quality_guards,
)
from app.modules.analysis.compact_v8 import merge_core_chunk_candidates

_DOCX = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_KOSA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def _page_texts_hallym() -> dict[tuple[str, int], str]:
    return {
        (_DOCX, 1): (
            "학력\n"
            "한림대학교 유전공학 1994.03.02 ~ 1999.02.20 학사\n"
            "자격증\n"
            "정보처리기사 2006.12.18\n"
            "전자계산기조직응용기사 2008.06.02\n"
        ),
        (_KOSA, 1): (
            "학력\n"
            "한림대학교 / 유전공학 / 1994.03.02~1999.02.20 / 학사\n"
            "자격증\n"
            "경보처리기사 2006.12.18\n"
            "전자계산기조작용용기사 2008.06.02\n"
            "발급기관 한국산업입력공단\n"
        ),
    }


def test_kosa_duplicate_education_merges_and_fills_major_period() -> None:
    page_texts = _page_texts_hallym()
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(
                school_name="한림대학교",
                degree="학사",
                source_refs=[
                    SourceRef(document_id=_KOSA, page_no=1, quote_text="한림대학교")
                ],
            ),
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03.02",
                end_date="1999.02.20",
                source_refs=[
                    SourceRef(document_id=_DOCX, page_no=1, quote_text="유전공학")
                ],
            ),
        ]
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert len(result.education) == 1
    edu = result.education[0]
    assert edu.school_name == "한림대학교"
    assert edu.major == "유전공학"
    assert edu.degree == "학사"
    assert edu.start_date == "1994.03.02"
    assert edu.end_date == "1999.02.20"
    assert {r.document_id for r in edu.source_refs} == {_DOCX, _KOSA}


def test_same_school_distinct_degree_or_major_preserved() -> None:
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03",
                end_date="1999.02",
            ),
            EducationCandidate(
                school_name="한림대학교",
                major="컴퓨터공학",
                degree="석사",
                start_date="2000.03",
                end_date="2002.02",
            ),
        ]
    )
    result = apply_candidate_quality_guards(candidate, page_texts=_page_texts_hallym())
    assert len(result.education) == 2
    assert {e.degree for e in result.education} == {"학사", "석사"}
    assert {e.major for e in result.education} == {"유전공학", "컴퓨터공학"}


def test_docx_kosa_cert_ocr_variants_merge_with_evidence() -> None:
    page_texts = _page_texts_hallym()
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03.02",
                end_date="1999.02.20",
            )
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                issuer="한림대학교",
                source_refs=[
                    SourceRef(document_id=_DOCX, page_no=1, quote_text="정보처리기사")
                ],
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
                source_refs=[
                    SourceRef(document_id=_KOSA, page_no=1, quote_text="경보처리기사")
                ],
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2008.06.02",
            ),
            CertificationCandidate(
                certification_name="전자계산기조작용용기사",
                acquired_date="2008.06.02",
            ),
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    names = sorted(c.certification_name or "" for c in result.certifications)
    assert names == ["전자계산기조직응용기사", "정보처리기사"]
    by_name = {c.certification_name: c for c in result.certifications}
    assert by_name["정보처리기사"].acquired_date == "2006.12.18"
    assert by_name["전자계산기조직응용기사"].acquired_date == "2008.06.02"
    # School must not stick as issuer; do not invent 한국산업인력공단.
    assert by_name["정보처리기사"].issuer is None
    assert all(c.issuer != "한국산업인력공단" for c in result.certifications)
    assert all(c.issuer != "한국산업입력공단" for c in result.certifications)


def test_same_date_distinct_certifications_preserved() -> None:
    page_texts = {
        (_DOCX, 1): (
            "자격증\n"
            "정보처리기사 2006.12.18\n"
            "전자계산기조직응용기사 2006.12.18\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2006.12.18",
            ),
        ]
    )
    result = apply_candidate_quality_guards(candidate, page_texts=page_texts)
    assert len(result.certifications) == 2


def test_school_name_not_used_as_cert_issuer_without_row_evidence() -> None:
    page_texts = {
        (_DOCX, 1): (
            "학력\n"
            "한림대학교 유전공학 1994.03.02 ~ 1999.02.20 학사\n"
            "자격증\n"
            "정보처리기사 2006.12.18\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사")
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                issuer="한림대학교",
            )
        ],
    )
    result = apply_candidate_quality_guards(candidate, page_texts=page_texts)
    assert len(result.certifications) == 1
    assert result.certifications[0].issuer is None


def test_no_ungrounded_issuer_or_ocr_merge_without_pages() -> None:
    """Without page evidence, OCR variants must not collapse; no issuer invent."""
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
            ),
        ]
    )
    result = apply_candidate_quality_guards(candidate)
    assert len(result.certifications) == 2
    assert all(c.issuer is None for c in result.certifications)


def test_merge_core_education_missing_start_still_merges() -> None:
    a = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사")
        ]
    )
    b = ProfileCandidateDocument(
        education=[
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03.02",
                end_date="1999.02.20",
            )
        ]
    )
    merged = merge_core_chunk_candidates([a, b])
    assert len(merged.education) == 1
    assert merged.education[0].major == "유전공학"
    assert merged.education[0].start_date == "1994.03.02"


def test_employment_and_project_guards_unchanged_with_edu_cert() -> None:
    page_texts = {
        (_DOCX, 1): (
            "학력\n한림대학교 유전공학 1994.03.02 ~ 1999.02.20 학사\n"
            "근무경력\n피엔드티컨설팅(주) 2010.03 ~ 2014.09 과장\n"
        ),
        (_DOCX, 2): (
            "수행내역\n농지전산 고도화 한국농어촌공사 2020.01 ~ 2022.06\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        profile=ProfileCandidate(name="홍길동"),
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사"),
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03.02",
                end_date="1999.02.20",
            ),
        ],
        employment_history=[
            EmploymentCandidate(
                company_name="피엔드티컨설팅(주)",
                start_date="2010.03",
                end_date="2014.09",
            ),
            EmploymentCandidate(
                company_name="한국농어촌공사",
                start_date="2020.01",
                end_date="2022.06",
            ),
        ],
        projects=[
            ProjectCandidate(
                project_name="농지전산 고도화",
                customer_name="한국농어촌공사",
                start_date="2020.01",
                end_date="2022.06",
            )
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE"},
    )
    assert len(result.education) == 1
    assert result.education[0].major == "유전공학"
    assert [e.company_name for e in result.employment_history] == [
        "피엔드티컨설팅(주)"
    ]
    assert [p.project_name for p in result.projects] == ["농지전산 고도화"]


def test_ocr_alias_not_used_for_page_evidence() -> None:
    """DOCX-only literal spelling must not evidence a missing KOSA OCR name."""
    page_texts = {
        (_DOCX, 1): (
            "자격증\n"
            "정보처리기사 2006.12.18\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
            ),
        ]
    )
    result = apply_candidate_quality_guards(candidate, page_texts=page_texts)
    assert len(result.certifications) == 2


def test_undated_same_name_certs_not_merged_without_pages() -> None:
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(certification_name="정보처리기사"),
            CertificationCandidate(
                certification_name="정보처리기사", issuer="한림대학교"
            ),
        ]
    )
    result = apply_candidate_quality_guards(candidate)
    assert len(result.certifications) == 2


def test_edu_cert_sticky_does_not_cross_documents() -> None:
    from app.modules.analysis.candidate_quality_guards import (
        _iter_edu_cert_section_lines,
    )

    page_texts = {
        (_DOCX, 1): "자격증\n정보처리기사 2006.12.18\n",
        # No header — must not inherit DOCX certification sticky.
        (_KOSA, 1): "한림대학교 / 유전공학 / 1994.03.02~1999.02.20 / 학사\n",
    }
    sections = list(_iter_edu_cert_section_lines(page_texts))
    kosa_sections = [sec for sec, line in sections if "한림대학교" in line]
    assert kosa_sections == ["unknown"]


def test_kosa_collapsed_edu_cert_line_keeps_sections_separate() -> None:
    from app.modules.analysis.candidate_quality_guards import (
        _iter_edu_cert_section_lines,
    )

    page_texts = {
        (_KOSA, 1): (
            "학력 한림대학교 / 유전공학 / 1994.03.02~1999.02.20 / 학사 "
            "자격증 경보처리기사 2006.12.18 "
            "전자계산기조작용용기사 2008.06.02\n"
        ),
    }
    spans = list(_iter_edu_cert_section_lines(page_texts))
    edu_spans = [text for sec, text in spans if sec == "education"]
    cert_spans = [text for sec, text in spans if sec == "certification"]
    assert any("한림대학교" in text and "유전공학" in text for text in edu_spans)
    assert any("경보처리기사" in text for text in cert_spans)
    assert all("경보처리기사" not in text for text in edu_spans)


def test_collapsed_kosa_certs_do_not_claim_neighbor_dates() -> None:
    """Multi-cert one-liner: each name binds only to its own acquired date."""
    page_texts = {
        (_KOSA, 1): (
            "자격증 "
            "경보처리기사 2006.12.18 "
            "전자계산기조작용용기사 2008.06.02\n"
        ),
        (_DOCX, 1): (
            "자격증\n"
            "정보처리기사 2006.12.18\n"
            "전자계산기조직응용기사 2008.06.02\n"
        ),
    }
    # Cross-wired dates must not get OCR-merged via neighbor dates on the
    # collapsed KOSA line.
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2008.06.02",  # neighbor's date
            ),
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2008.06.02",
            ),
            CertificationCandidate(
                certification_name="전자계산기조작용용기사",
                acquired_date="2006.12.18",  # neighbor's date
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2006.12.18",
            ),
        ]
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert len(result.certifications) == 4


def test_collapsed_kosa_correct_date_binding_still_ocr_merges() -> None:
    """Same collapsed line still merges when each OCR name owns its date."""
    page_texts = {
        (_KOSA, 1): (
            "자격증 "
            "경보처리기사 2006.12.18 "
            "전자계산기조작용용기사 2008.06.02\n"
        ),
        (_DOCX, 1): (
            "자격증\n"
            "정보처리기사 2006.12.18\n"
            "전자계산기조직응용기사 2008.06.02\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2008.06.02",
            ),
            CertificationCandidate(
                certification_name="전자계산기조작용용기사",
                acquired_date="2008.06.02",
            ),
        ]
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    names = sorted(c.certification_name or "" for c in result.certifications)
    assert names == ["전자계산기조직응용기사", "정보처리기사"]


def test_education_major_not_absorbed_from_cert_residue() -> None:
    page_texts = {
        (_KOSA, 1): (
            "학력 한림대학교 / 유전공학 / 1994.03.02~1999.02.20 / 학사 "
            "자격증 정보처리기사 2006.12.18\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사")
        ]
    )
    result = apply_candidate_quality_guards(candidate, page_texts=page_texts)
    assert len(result.education) == 1
    assert result.education[0].major == "유전공학"
    assert "자격" not in (result.education[0].major or "")
    assert "정보처리" not in (result.education[0].major or "")


def _docx_mixed_columnar_cert_table() -> str:
    """DOCX p1 dump: cert names and acquired dates on separate cells/lines."""
    return (
        "학력\n"
        "한림대학교 유전공학 1994.03.02 ~ 1999.02.20 학사\n"
        "자격증\n"
        "정보처리기사\n"
        "전자계산기조직응용기사\n"
        "2006.12.18\n"
        "2008.06.02\n"
    )


def test_docx_mixed_table_columnar_cert_binding_merges_ocr() -> None:
    """DOCX name/date cells + KOSA OCR rows → 2 certifications."""
    page_texts = {
        (_DOCX, 1): _docx_mixed_columnar_cert_table(),
        (_KOSA, 1): (
            "학력\n"
            "한림대학교 / 유전공학 / 1994.03.02~1999.02.20 / 학사\n"
            "자격증\n"
            "경보처리기사 2006.12.18\n"
            "전자계산기조작용용기사 2008.06.02\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사"),
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03.02",
                end_date="1999.02.20",
            ),
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                issuer="한림대학교",
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2008.06.02",
            ),
            CertificationCandidate(
                certification_name="전자계산기조작용용기사",
                acquired_date="2008.06.02",
            ),
        ],
        employment_history=[
            EmploymentCandidate(
                company_name=f"회사{i}",
                start_date="2010.01",
                end_date="2011.01",
            )
            for i in range(7)
        ],
        projects=[
            ProjectCandidate(project_name=f"사업{i}", start_date="2020.01")
            for i in range(70)
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert len(result.education) == 1
    assert len(result.certifications) == 2
    assert len(result.employment_history) == 7
    assert len(result.projects) == 70
    names = sorted(c.certification_name or "" for c in result.certifications)
    assert names == ["전자계산기조직응용기사", "정보처리기사"]
    assert all(c.issuer != "한림대학교" for c in result.certifications)
    again = apply_candidate_quality_guards(
        result,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert again == result


def test_docx_mixed_table_does_not_bind_neighbor_or_education_dates() -> None:
    from app.modules.analysis.candidate_quality_guards import _cert_row_evidence

    page_texts = {(_DOCX, 1): _docx_mixed_columnar_cert_table()}
    assert _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="2006.12.18"
    )
    assert _cert_row_evidence(
        page_texts, name="전자계산기조직응용기사", acquired="2008.06.02"
    )
    # Neighbor cert date
    assert not _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="2008.06.02"
    )
    # Education admission / graduation dates
    assert not _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="1994.03.02"
    )
    assert not _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="1999.02.20"
    )


def test_docx_mixed_table_interleaved_name_date_cells() -> None:
    page_texts = {
        (_DOCX, 1): (
            "자격증\n"
            "정보처리기사\n"
            "2006.12.18\n"
            "전자계산기조직응용기사\n"
            "2008.06.02\n"
        ),
        (_KOSA, 1): (
            "자격증\n"
            "경보처리기사 2006.12.18\n"
            "전자계산기조작용용기사 2008.06.02\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2008.06.02",
            ),
            CertificationCandidate(
                certification_name="전자계산기조작용용기사",
                acquired_date="2008.06.02",
            ),
        ]
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert len(result.certifications) == 2


def _docx_mixed_60_cell_cert_table() -> str:
    """Reproduce DOCX p1 certification dump with ~60 mixed cells.

    Real layout places cert titles immediately before acquired-date cells
    among many unrelated values (lines ~29/30 and ~32/33).
    """
    cells: list[str] = ["자격증"]
    # Leading noise (labels / empty-ish placeholders / other table values).
    for index in range(27):
        cells.append(f"셀{index}")
    cells.extend(
        [
            "정보처리기사",  # ~line 29
            "2006.12.18",  # ~line 30
            "비고",
            "전자계산기조직응용기사",  # ~line 32
            "2008.06.02",  # ~line 33
        ]
    )
    # Trailing noise including standalone education-like dates (not after a cert).
    cells.extend(["1994.03.02", "1999.02.20"])
    while len(cells) < 60:
        cells.append(f"기타{len(cells)}")
    assert len(cells) == 60
    return (
        "학력\n"
        "한림대학교 유전공학 1994.03.02 ~ 1999.02.20 학사\n"
        + "\n".join(cells)
        + "\n"
    )


def test_docx_60_cell_local_adjacent_pairs_merge_ocr() -> None:
    """Mixed 60-cell DOCX block + KOSA OCR → certifications 4→2."""
    from app.modules.analysis.candidate_quality_guards import (
        _cert_row_evidence,
        _iter_certification_blocks,
        _pair_cert_names_and_dates_in_block,
    )

    page_texts = {
        (_DOCX, 1): _docx_mixed_60_cell_cert_table(),
        (_KOSA, 1): (
            "학력\n"
            "한림대학교 / 유전공학 / 1994.03.02~1999.02.20 / 학사\n"
            "자격증\n"
            "경보처리기사 2006.12.18\n"
            "전자계산기조작용용기사 2008.06.02\n"
            "발급기관 한국산업입력공단\n"
        ),
    }
    docx_blocks = list(
        _iter_certification_blocks({(_DOCX, 1): page_texts[(_DOCX, 1)]})
    )
    assert docx_blocks
    pairs = _pair_cert_names_and_dates_in_block(docx_blocks[0])
    assert pairs is not None
    assert ("정보처리기사", "2006.12.18") in pairs
    assert ("전자계산기조직응용기사", "2008.06.02") in pairs

    assert _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="2006.12.18"
    )
    assert _cert_row_evidence(
        page_texts, name="전자계산기조직응용기사", acquired="2008.06.02"
    )
    assert _cert_row_evidence(
        page_texts, name="경보처리기사", acquired="2006.12.18"
    )
    assert _cert_row_evidence(
        page_texts, name="전자계산기조작용용기사", acquired="2008.06.02"
    )
    # Neighbor / education dates must not bind.
    assert not _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="2008.06.02"
    )
    assert not _cert_row_evidence(
        page_texts, name="정보처리기사", acquired="1994.03.02"
    )
    assert not _cert_row_evidence(
        page_texts, name="전자계산기조직응용기사", acquired="1999.02.20"
    )

    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사"),
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                start_date="1994.03.02",
                end_date="1999.02.20",
            ),
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                issuer="한림대학교",
            ),
            CertificationCandidate(
                certification_name="경보처리기사",
                acquired_date="2006.12.18",
            ),
            CertificationCandidate(
                certification_name="전자계산기조직응용기사",
                acquired_date="2008.06.02",
            ),
            CertificationCandidate(
                certification_name="전자계산기조작용용기사",
                acquired_date="2008.06.02",
            ),
        ],
        employment_history=[
            EmploymentCandidate(
                company_name=f"회사{i}",
                start_date="2010.01",
                end_date="2011.01",
            )
            for i in range(7)
        ],
        projects=[
            ProjectCandidate(project_name=f"사업{i}", start_date="2020.01")
            for i in range(70)
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert len(result.education) == 1
    assert len(result.certifications) == 2
    assert len(result.employment_history) == 7
    assert len(result.projects) == 70
    assert sorted(c.certification_name or "" for c in result.certifications) == [
        "전자계산기조직응용기사",
        "정보처리기사",
    ]
    # Do not invent / auto-correct issuer (KOSA OCR 입력공단 stays out).
    assert all(
        c.issuer not in {"한림대학교", "한국산업인력공단", "한국산업입력공단"}
        for c in result.certifications
    )
    again = apply_candidate_quality_guards(
        result,
        page_texts=page_texts,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
    )
    assert again == result


def test_local_adjacent_pair_requires_immediate_cert_name_cell() -> None:
    from app.modules.analysis.candidate_quality_guards import (
        _pair_cert_names_and_dates_in_block,
    )

    # Date preceded by non-cert cell → no pair.
    assert (
        _pair_cert_names_and_dates_in_block(
            ["자격증", "비고", "2006.12.18", "정보처리기사"]
        )
        is None
    )
    # Name then non-date then date → not immediate → no pair for that name.
    pairs = _pair_cert_names_and_dates_in_block(
        ["자격증", "정보처리기사", "비고", "2006.12.18"]
    )
    assert pairs is None or ("정보처리기사", "2006.12.18") not in pairs


# ---------------------------------------------------------------------------
# V47-B1: education←certification misfile + evidence-backed cert retention
# ---------------------------------------------------------------------------

_SYNTH = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _v47b1_duplicate_misfile_pages() -> dict[tuple[str, int], str]:
    """Synthetic PPT-like pages: cert names on p1, header-only later pages."""
    return {
        (_SYNTH, 1): (
            "성명 SYNTH_PERSON\n"
            "자격\n"
            "정보처리기사\n"
            "ORACLE OCP 9i\n"
            "HP-UX CSA\n"
            "ITIL\n"
            "수행프로젝트\n"
            "보안관제 고도화 정보처리기사 활용\n"
        ),
        (_SYNTH, 5): "자격증\n이미지",
        (_SYNTH, 6): "자격증\n이미지",
        (_SYNTH, 7): "자격증\n이미지",
        (_SYNTH, 8): "자격증\n이미지",
    }


def _v47b1_duplicate_misfile_candidate() -> ProfileCandidateDocument:
    refs = [
        SourceRef(document_id=_SYNTH, page_no=1, quote_text="정보처리기사"),
        SourceRef(document_id=_SYNTH, page_no=1, quote_text="ORACLE OCP 9i"),
        SourceRef(document_id=_SYNTH, page_no=1, quote_text="HP-UX CSA"),
        SourceRef(document_id=_SYNTH, page_no=1, quote_text="ITIL"),
    ]
    names = ["정보처리기사", "ORACLE OCP 9i", "HP-UX CSA", "ITIL"]
    return ProfileCandidateDocument(
        education=[
            EducationCandidate(
                school_name=name,
                source_refs=[refs[i]],
            )
            for i, name in enumerate(names)
        ],
        certifications=[
            CertificationCandidate(
                certification_name=name,
                source_refs=[refs[i]],
            )
            for i, name in enumerate(names)
        ],
        projects=[
            ProjectCandidate(
                project_name="보안관제 고도화",
                start_date="2020.01",
                end_date="2021.12",
                source_refs=[
                    SourceRef(
                        document_id=_SYNTH,
                        page_no=1,
                        quote_text="보안관제 고도화",
                    )
                ],
            )
        ],
    )


def test_v47b1_four_cert_education_duplicates_reclassified() -> None:
    """CORE duplicate misfile: keep 4 certs, drop 4 education mirrors."""
    pages = _v47b1_duplicate_misfile_pages()
    candidate = _v47b1_duplicate_misfile_candidate()
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-OTHER"},
        strict_section_authority=True,
    )
    assert len(result.education) == 0
    assert len(result.certifications) == 4
    assert {c.certification_name for c in result.certifications} == {
        "정보처리기사",
        "ORACLE OCP 9i",
        "HP-UX CSA",
        "ITIL",
    }
    # Evidence preserved on certifications
    assert all(c.source_refs for c in result.certifications)
    # Idempotent
    again = apply_candidate_quality_guards(
        result,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-OTHER"},
        strict_section_authority=True,
    )
    assert again.education == result.education
    assert again.certifications == result.certifications


def test_v47b1_normal_education_and_cert_preserved() -> None:
    pages = {
        (_SYNTH, 1): (
            "학력\n한림대학교 유전공학 학사\n"
            "자격증\n정보처리기사 2006.12.18\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(
                school_name="한림대학교",
                major="유전공학",
                degree="학사",
                source_refs=[
                    SourceRef(document_id=_SYNTH, page_no=1, quote_text="한림대학교")
                ],
            )
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                source_refs=[
                    SourceRef(
                        document_id=_SYNTH, page_no=1, quote_text="정보처리기사"
                    )
                ],
            )
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-PROFILE"},
        strict_section_authority=True,
    )
    assert len(result.education) == 1
    assert result.education[0].school_name == "한림대학교"
    assert len(result.certifications) == 1
    assert result.certifications[0].certification_name == "정보처리기사"


def test_v47b1_mixed_real_school_plus_cert_misfiled_as_education() -> None:
    pages = {
        (_SYNTH, 1): (
            "학력\n한림대학교 유전공학 학사\n"
            "자격증\n정보처리기사\nITIL\n"
            "수행프로젝트\n클라우드 전환 ITIL 적용\n"
        ),
        (_SYNTH, 2): "자격증\n이미지",
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", major="유전공학", degree="학사"),
            EducationCandidate(
                school_name="정보처리기사",
                source_refs=[
                    SourceRef(document_id=_SYNTH, page_no=1, quote_text="정보처리기사")
                ],
            ),
            EducationCandidate(
                school_name="ITIL",
                source_refs=[
                    SourceRef(document_id=_SYNTH, page_no=1, quote_text="ITIL")
                ],
            ),
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                source_refs=[
                    SourceRef(document_id=_SYNTH, page_no=1, quote_text="정보처리기사")
                ],
            ),
            CertificationCandidate(
                certification_name="ITIL",
                source_refs=[
                    SourceRef(document_id=_SYNTH, page_no=1, quote_text="ITIL")
                ],
            ),
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-OTHER"},
        strict_section_authority=True,
    )
    assert [e.school_name for e in result.education] == ["한림대학교"]
    assert {c.certification_name for c in result.certifications} == {
        "정보처리기사",
        "ITIL",
    }


def test_v47b1_ambiguous_education_not_converted_without_cert_candidate() -> None:
    """Do not invent certifications from education when c[] is empty."""
    pages = {
        (_SYNTH, 1): "학력\n정보처리기사\n한림대학교 학사\n",
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="정보처리기사"),
            EducationCandidate(school_name="한림대학교", degree="학사"),
        ],
        certifications=[],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-OTHER"},
        strict_section_authority=True,
    )
    assert len(result.certifications) == 0
    assert {e.school_name for e in result.education} == {"정보처리기사", "한림대학교"}


def test_v47b1_insufficient_evidence_cert_still_dropped_in_project_only() -> None:
    """No source_refs + only project-span hit → still drop under cert table body."""
    pages = {
        (_SYNTH, 1): (
            "자격증\n"
            "정보처리기사 2006.12.18\n"
            "수행프로젝트\n"
            "ORACLE OCP 9i 마이그레이션\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                source_refs=[
                    SourceRef(
                        document_id=_SYNTH, page_no=1, quote_text="정보처리기사"
                    )
                ],
            ),
            # Appears only as project tech mention; no cert evidence refs.
            CertificationCandidate(certification_name="ORACLE OCP 9i"),
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-OTHER"},
        strict_section_authority=True,
    )
    names = {c.certification_name for c in result.certifications}
    assert "정보처리기사" in names
    assert "ORACLE OCP 9i" not in names


def test_v47b1_duplicate_cert_names_not_doubled() -> None:
    pages = _page_texts_hallym()
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                source_refs=[
                    SourceRef(document_id=_DOCX, page_no=1, quote_text="정보처리기사")
                ],
            ),
            CertificationCandidate(
                certification_name="정보처리기사",
                acquired_date="2006.12.18",
                source_refs=[
                    SourceRef(document_id=_KOSA, page_no=1, quote_text="경보처리기사")
                ],
            ),
        ],
        education=[
            EducationCandidate(school_name="정보처리기사"),
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_DOCX: "DOC-PROFILE", _KOSA: "DOC-KOSA"},
        strict_section_authority=True,
    )
    assert all(e.school_name != "정보처리기사" for e in result.education)
    assert len(result.certifications) == 1


def test_v47b1_employment_project_regression_with_misfile_fix() -> None:
    pages = {
        (_SYNTH, 1): (
            "학력\n한림대학교 학사\n"
            "자격증\n정보처리기사\n"
            "근무경력\n오픈링크 2018.01 ~ 2022.12\n"
            "수행프로젝트\n인프라 고도화 오픈링크 2020.01 ~ 2021.06\n"
        ),
    }
    candidate = ProfileCandidateDocument(
        education=[
            EducationCandidate(school_name="한림대학교", degree="학사"),
            EducationCandidate(school_name="정보처리기사"),
        ],
        certifications=[
            CertificationCandidate(
                certification_name="정보처리기사",
                source_refs=[
                    SourceRef(
                        document_id=_SYNTH, page_no=1, quote_text="정보처리기사"
                    )
                ],
            )
        ],
        employment_history=[
            EmploymentCandidate(
                company_name="오픈링크",
                start_date="2018.01",
                end_date="2022.12",
            )
        ],
        projects=[
            ProjectCandidate(
                project_name="인프라 고도화",
                customer_name="오픈링크",
                start_date="2020.01",
                end_date="2021.06",
            )
        ],
    )
    result = apply_candidate_quality_guards(
        candidate,
        page_texts=pages,
        document_type_by_id={_SYNTH: "DOC-OTHER"},
        strict_section_authority=True,
    )
    assert [e.school_name for e in result.education] == ["한림대학교"]
    assert [c.certification_name for c in result.certifications] == ["정보처리기사"]
    assert [e.company_name for e in result.employment_history] == ["오픈링크"]
    assert [p.project_name for p in result.projects] == ["인프라 고도화"]


def test_v47b1r1_header_only_page_has_no_table_authority() -> None:
    from app.modules.analysis.candidate_quality_guards import (
        _page_has_certification_table_body,
    )

    for text in ("자격증", "자격증\n이미지", "자격증\nPage 2", "자격증\n수행프로젝트\nITIL"):
        assert not _page_has_certification_table_body(text, ("ITIL",))
    assert _page_has_certification_table_body("자격\nITIL", ("ITIL",))
    assert _page_has_certification_table_body("자격증\n정보처리기사 2006.12.18")


def test_v47b1r1_project_only_reference_is_not_cert_evidence() -> None:
    pages = {
        (_SYNTH, 1): "자격증\n정보처리기사\n수행프로젝트\nITIL 적용",
    }
    candidate = ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(certification_name="정보처리기사"),
            CertificationCandidate(
                certification_name="ITIL",
                source_refs=[
                    SourceRef(document_id=_SYNTH, page_no=1, quote_text="ITIL 적용"),
                ],
            ),
        ],
    )
    result = apply_candidate_quality_guards(
        candidate, page_texts=pages, strict_section_authority=True,
    )
    assert [c.certification_name for c in result.certifications] == ["정보처리기사"]


def test_v47b1r1_same_name_with_independent_education_is_preserved() -> None:
    pages = {(_SYNTH, 1): "학력\nSYNTH ACADEMY\n자격증\nSYNTH ACADEMY"}
    candidate = ProfileCandidateDocument(
        education=[EducationCandidate(school_name="SYNTH ACADEMY")],
        certifications=[CertificationCandidate(certification_name="SYNTH ACADEMY")],
    )
    result = apply_candidate_quality_guards(
        candidate, page_texts=pages, strict_section_authority=True,
    )
    assert len(result.education) == len(result.certifications) == 1


def test_v47b1r1_missing_source_and_non_strict_mode_keep_duplicate() -> None:
    candidate = ProfileCandidateDocument(
        education=[EducationCandidate(school_name="ITIL")],
        certifications=[CertificationCandidate(certification_name="ITIL")],
    )
    for pages, strict in (
        (None, True),
        ({(_SYNTH, 1): "자격증\n이미지"}, True),
        ({(_SYNTH, 1): "자격증\nITIL"}, False),
    ):
        result = apply_candidate_quality_guards(
            candidate, page_texts=pages, strict_section_authority=strict,
        )
        assert len(result.education) == len(result.certifications) == 1
