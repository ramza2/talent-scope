"""V48-B2: native recovery + existing Diff / Evidence validation, offline."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from app.ai.schemas.profile_candidate import (
    CertificationCandidate, EducationCandidate, ProfileCandidateDocument, SourceRef,
)
from app.modules.analysis.diff_engine import build_diffs
from app.modules.analysis.native_certification_recovery import (
    guard_native_certification_new_diffs,
    load_native_certifications,
    supplement_native_certifications,
)
from app.modules.analysis.source_builder import (
    AnalysisSourceBundle, DocumentSnapshot, DocumentSourceBlock, PageSnapshot,
)
from app.modules.evidence.materializer import _validate_source_ref
from app.storage.memory import MemoryObjectStorage

# Shared synthetic-only fixture from B1.
from tests.test_pptx_native_certifications import (
    DOC, NAMES, VALUE, cell, package, simple, slide, table,
)


def _fixture(raw=None, *, page=VALUE, extension="pptx"):
    store = MemoryObjectStorage()
    store.put_bytes("original", simple() if raw is None else raw)
    doc = DocumentSnapshot(
        id=UUID(DOC), original_filename="synthetic." + extension, extension=extension,
        mime_type=None, storage_key="original", preview_storage_key=None,
        document_type_code="DOC-OTHER", document_type_name=None,
        version_no=1, person_id=uuid4(),
        pages=[PageSnapshot(1, page, None, "TEXT_PARSER")],
    )
    return store, doc


def _recover(candidate, *, page=VALUE, prompt=None, raw=None, max_refs=5):
    store, doc = _fixture(raw, page=page)
    native = load_native_certifications(
        store, doc, page_texts={(DOC, 1): page if prompt is None else prompt},
        max_quote_chars=400,
    )
    return supplement_native_certifications(
        candidate, native, max_source_refs=max_refs,
        page_texts={(DOC, 1): page},
    )


def test_recover_missing_three_and_preserve_existing_metadata_and_education():
    candidate = ProfileCandidateDocument(
        certifications=[CertificationCandidate(
            certification_name="example  ocp 9i", issuer="Example issuer",
            acquired_date="2019-01", confidence=0.6,
        )],
        education=[EducationCandidate(school_name="합성대학교", degree="학사")],
    )
    before = candidate.to_storage_dict()
    out, indexes = _recover(candidate)
    assert {c.certification_name for c in out.certifications} == set(NAMES)
    assert indexes == frozenset(range(4))
    assert len(out.certifications) == 4
    assert out.certifications[0].issuer == "Example issuer"
    assert out.certifications[0].acquired_date == "2019-01"
    assert out.certifications[0].confidence == 0.6
    assert out.education == candidate.education
    assert all(c.issuer is None and c.acquired_date is None and c.confidence is None
               for c in out.certifications[1:])
    assert candidate.to_storage_dict() == before
    assert _recover(out)[0].to_storage_dict() == out.to_storage_dict()


@pytest.mark.parametrize("prompt,page", [
    ("가상정보기사", VALUE),
    (VALUE, "가상정보기사"),
    ("", VALUE),
])
def test_no_partial_cell_recovery_from_truncated_or_missing_original_quote(prompt, page):
    candidate = ProfileCandidateDocument()
    assert _recover(candidate, page=page, prompt=prompt) == (candidate, frozenset())


def test_missing_original_and_non_pptx_are_noops():
    store, doc = _fixture(raw=b"broken")
    args = dict(page_texts={(DOC, 1): VALUE}, max_quote_chars=400)
    assert load_native_certifications(store, doc, **args) == ()
    assert load_native_certifications(MemoryObjectStorage(), doc, **args) == ()
    spy = MagicMock()
    doc.extension = "docx"
    assert load_native_certifications(spy, doc, **args) == ()
    spy.get.assert_not_called()


def test_distinct_renewals_and_separate_native_cells_are_not_guessed():
    raw = package({1: slide(table(
        [cell("자격증"), cell("DEMO ITIL")],
        [cell("자격증"), cell("DEMO ITIL")],
    ))})
    candidate = ProfileCandidateDocument()
    assert _recover(candidate, raw=raw, page="DEMO ITIL") == (candidate, frozenset())

    existing = ProfileCandidateDocument(certifications=[
        CertificationCandidate(certification_name=NAMES[0], acquired_date="2010-01"),
        CertificationCandidate(certification_name=NAMES[0], acquired_date="2020-01"),
    ])
    out, indexes = _recover(existing)
    assert out.certifications[:2] == existing.certifications
    assert len(out.certifications) == 5 and indexes == frozenset({2, 3, 4})


def test_distinct_names_and_existing_refs_not_overwritten():
    prior = SourceRef(document_id=DOC, page_no=2, quote_text="existing")
    candidate = ProfileCandidateDocument(certifications=[
        CertificationCandidate(certification_name="EXAMPLE OCP 10g"),
        CertificationCandidate(certification_name=NAMES[0], source_refs=[prior]),
    ])
    out, indexes = _recover(candidate, max_refs=1)
    assert out.certifications[:2] == candidate.certifications
    assert 1 not in indexes
    assert len(out.certifications) == 5


def test_diff_and_confirm_time_evidence_validation_use_exact_original_substring():
    out, indexes = _recover(ProfileCandidateDocument())
    specs = build_diffs(out, {})
    certs = [s for s in specs if s.entity_type == "CERTIFICATION"]
    assert len(certs) == 4
    assert all(s.change_type == "NEW" and s.review_status == "PENDING" for s in certs)
    assert indexes == frozenset(range(4))
    page = SimpleNamespace(id=uuid4(), extracted_text=VALUE, extraction_method="TEXT_PARSER")
    repo = MagicMock()
    repo.get_page.return_value = page
    for spec in certs:
        ref = spec.to_persist_dict()["new_value"]["source_refs"][0]
        assert ref["document_id"] == DOC and ref["page_no"] == 1
        validated = _validate_source_ref(
            repo, ref=ref, allowed_docs={UUID(DOC)}, page_cache={},
        )
        assert validated is not None
        assert validated["extraction_method"] == "TEXT_PARSER"
        assert VALUE[validated["char_start"]:validated["char_end"]] == ref["quote_text"]


def test_native_format_equivalent_confirmed_name_is_review_not_duplicate_new():
    out, indexes = _recover(ProfileCandidateDocument())
    target = uuid4()
    base = {"certifications": [{"id": str(target), "certification_name": "example  ocp 9i"}]}
    specs = build_diffs(out, base)
    guard_native_certification_new_diffs(specs, out, indexes, base)
    spec = next(s for s in specs if s.candidate_path == "certifications[1]")
    assert spec.change_type == "REVIEW" and spec.existing_target_id == target
    assert spec.review_status == "PENDING"
    assert sum(s.change_type == "NEW" for s in specs) == 3
    base["certifications"].append({"id": str(uuid4()), "certification_name": "Example OCP 9i"})
    specs = build_diffs(out, base)
    guard_native_certification_new_diffs(specs, out, indexes, base)
    spec = next(s for s in specs if s.candidate_path == "certifications[1]")
    assert spec.change_type == "REVIEW" and spec.existing_target_id is None
    assert len(spec.old_value) == 2


@pytest.mark.parametrize("version,extension,count,expected,duplicates", [
    ("profile-extract-v26", "pptx", 1, 4, 1),
    ("profile-extract-v25", "pptx", 1, 1, 1),
    ("profile-extract-v26", "docx", 1, 1, 1),
    ("profile-extract-v26", "pptx", 2, 1, 1),
    ("profile-extract-v26", "pptx", 1, 4, 3),
])
def test_run_analysis_recovers_before_diff_with_no_provider_or_db_io(
    version, extension, count, expected, duplicates,
):
    from app.core.config import Settings
    from app.modules.analysis.service import AnalysisService, _RunContext

    store, doc = _fixture(extension=extension)
    docs = (doc,) if count == 1 else (doc, replace(doc, id=uuid4()))
    svc = AnalysisService.__new__(AnalysisService)
    svc.settings = Settings(_env_file=None, analysis_docx_native_inventory_enabled=False)
    svc.storage = store
    svc.db = MagicMock()
    svc.repo = MagicMock()
    svc.repo.get_profile_revision_snapshot.return_value = {}
    svc._claim_and_snapshot = MagicMock(return_value=_RunContext(
        run_id=uuid4(), person_id=doc.person_id, base_profile_version=1,
        prompt_version=version, schema_version="profile-candidate-v1",
        documents=docs, catalog=(), code_catalog_text="",
    ))
    svc.source_builder = MagicMock()
    svc.source_builder.build.return_value = AnalysisSourceBundle(blocks=[
        DocumentSourceBlock(
            document_id=str(d.id), filename=d.original_filename,
            document_type=d.document_type_code, text="[PAGE 1]\n" + VALUE,
            page_count=1,
        )
        for d in docs
    ])
    # Fake staged LLM result: only one of four names survived.
    svc._extract_staged_compact_candidate = MagicMock(return_value=ProfileCandidateDocument(
        certifications=[
            CertificationCandidate(certification_name=NAMES[0])
            for _ in range(duplicates)
        ],
        education=[EducationCandidate(school_name="합성대학교", degree="학사")],
    ))
    svc._persist_reviewing = MagicMock(return_value="REVIEWING")
    svc._fail_run = MagicMock(side_effect=AssertionError("unexpected failure"))
    assert svc.run_analysis(uuid4()) == "REVIEWING"
    svc._extract_staged_compact_candidate.assert_called_once()
    svc._persist_reviewing.assert_called_once()
    result = svc._persist_reviewing.call_args.kwargs
    assert len(result["candidate"].certifications) == expected
    assert result["candidate"].education[0].school_name == "합성대학교"
    specs = [s for s in result["specs"] if s.entity_type == "CERTIFICATION"]
    assert len(specs) == expected
    if expected == 4:
        assert all(s.source_refs and s.review_status == "PENDING" for s in specs)
    svc._fail_run.assert_not_called()
    svc.db.commit.assert_not_called()


def test_v26_real_staged_core_projects_and_native_recovery(monkeypatch):
    """Actual compact extraction with a scripted LLM and real source builder."""
    from app.modules.analysis.service import _RunContext
    from app.modules.analysis.source_builder import AnalysisSourceBuilder
    from tests.test_project_partial_v42_service import _ScriptedLLM, _build_service

    page = "자 격 증\n" + VALUE + "\n수행프로젝트\n합성 시스템 운영"
    store, doc = _fixture(page=page)
    calls = []

    def chat_fn(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        phase = log_context["phase"]
        calls.append(phase)
        if phase == "core":
            return {
                "p": {"n": "합성사용자"},
                "c": [{"n": NAMES[0], "r": [{"d": "D1", "p": 1, "q": NAMES[0]}]}],
                "conf": 0.8,
            }
        assert phase == "projects"
        return {"pr": [{"n": "합성 시스템 운영",
                        "r": [{"d": "D1", "p": 1, "q": "합성 시스템 운영"}]}]}

    llm = _ScriptedLLM(chat_fn)
    _, _, _, svc, _ = _build_service(monkeypatch, llm, partial_recovery=None)
    svc.storage = store
    svc.source_builder = AnalysisSourceBuilder(store, settings=svc.settings, vlm=None)
    svc.repo.list_active_codes.return_value = []
    svc.repo.get_profile_revision_snapshot.return_value = {}
    run_id = uuid4()
    svc._claim_and_snapshot = MagicMock(return_value=_RunContext(
        run_id=run_id, person_id=doc.person_id, base_profile_version=1,
        prompt_version="profile-extract-v26", schema_version="profile-candidate-v1",
        documents=(doc,), catalog=(), code_catalog_text="",
    ))
    svc._persist_reviewing = MagicMock(return_value="REVIEWING")
    svc._fail_run = MagicMock(side_effect=AssertionError("unexpected failure"))
    assert svc.run_analysis(run_id) == "REVIEWING"
    assert "core" in calls and "projects" in calls
    svc._persist_reviewing.assert_called_once()
    result = svc._persist_reviewing.call_args.kwargs
    assert {c.certification_name for c in result["candidate"].certifications} == set(NAMES)
    assert len(result["candidate"].certifications) == 4
    assert not result["candidate"].education
    assert {s.new_value["certification_name"] for s in result["specs"]
            if s.entity_type == "CERTIFICATION" and s.change_type == "NEW"} == set(NAMES)
    assert all(s.source_refs for s in result["specs"] if s.entity_type == "CERTIFICATION")
    assert doc.pages[0].extracted_text == page
    svc._fail_run.assert_not_called()
    svc.db.commit.assert_not_called()


def _duplicate(name=NAMES[1], **kwargs):
    return CertificationCandidate(certification_name=name, **kwargs)


def test_native_duplicate_group_replays_observed_counts_and_reindexes():
    # Synthetic reproduction of counts only; no actual production candidate values.
    rows = [
        _duplicate("OTHER A"), _duplicate(), _duplicate("OTHER B"),
        _duplicate("example  ocp 9i"), _duplicate(),
    ]
    candidate = ProfileCandidateDocument(
        certifications=rows,
        education=[EducationCandidate(school_name="합성대학교")],
    )
    before = candidate.to_storage_dict()
    out, indexes = _recover(candidate)
    assert len(out.certifications) == 6
    assert indexes == frozenset({1, 3, 4, 5})
    assert out.certifications[0] == rows[0]
    assert out.certifications[2] == rows[2]
    assert {out.certifications[i].certification_name for i in indexes} == set(NAMES)
    assert out.certifications[1].source_refs == [
        SourceRef(document_id=DOC, page_no=1, quote_text=NAMES[1]),
    ]
    assert out.education == candidate.education
    assert candidate.to_storage_dict() == before
    assert _recover(out) == (out, indexes)


def test_native_duplicate_group_preserves_compatible_metadata_and_all_refs():
    broad = SourceRef(document_id=DOC, page_no=1, quote_text=VALUE)
    exact = SourceRef(document_id=DOC, page_no=1, quote_text=NAMES[1])
    candidate = ProfileCandidateDocument(certifications=[
        _duplicate(issuer="Example", acquired_date="2020.3.1",
                   confidence=0.0, source_refs=[broad]),
        _duplicate(issuer=" example ", acquired_date="2020-03-01",
                   expiry_date="2025-03", confidence=0.7, source_refs=[exact, broad]),
        _duplicate(),
    ])
    out, indexes = _recover(candidate)
    assert len(out.certifications) == 4 and indexes == frozenset(range(4))
    row = out.certifications[0]
    assert row.certification_name == NAMES[1]
    assert row.issuer == "Example" and row.acquired_date == "2020.3.1"
    assert row.expiry_date == "2025-03" and row.confidence == 0.7
    assert row.source_refs == [broad, exact]


@pytest.mark.parametrize("field,a,b", [
    ("issuer", "A", "B"),
    ("acquired_date", "2015-03", "2025-03"),
    ("expiry_date", "2020-01", "2021-01"),
    ("acquired_date", "2020", "2020-03"),
    ("acquired_date", "2020-02-30", "2020-02-30"),
    ("expiry_date", "2020-abc", "2020-abc"),
])
def test_native_duplicate_group_conflict_is_atomic(field, a, b):
    # Empty metadata must not bridge conflicting histories.
    rows = [_duplicate(**{field: a}), _duplicate(), _duplicate(**{field: b})]
    candidate = ProfileCandidateDocument(certifications=rows)
    out, indexes = _recover(candidate)
    assert out.certifications[:3] == rows
    assert indexes == frozenset({3, 4, 5})
    assert len(out.certifications) == 6


@pytest.mark.parametrize("ref", [
    SourceRef(document_id=DOC, page_no=2, quote_text=NAMES[1]),
    SourceRef(document_id=DOC, page_no=1, quote_text=NAMES[0]),
    SourceRef(document_id="other", page_no=1, quote_text=NAMES[1]),
    SourceRef(document_id=DOC, page_no=1, quote_text="not in source"),
    SourceRef(document_id=DOC, page_no=1, quote_text=None),
])
def test_native_duplicate_group_preserves_independent_or_unverified_refs(ref):
    rows = [_duplicate(source_refs=[ref]), _duplicate()]
    candidate = ProfileCandidateDocument(certifications=rows)
    out, indexes = _recover(candidate)
    assert out.certifications[:2] == rows
    assert indexes == frozenset({2, 3, 4})


def test_native_duplicate_group_repeated_page_anchor_is_not_guessed():
    rows = [_duplicate(), _duplicate()]
    candidate = ProfileCandidateDocument(certifications=rows)
    out, indexes = _recover(candidate, page=VALUE + "\n" + NAMES[1])
    assert out.certifications[:2] == rows
    assert indexes == frozenset({2, 3, 4})


def test_native_duplicate_group_multiple_cells_are_not_guessed():
    raw = package({1: slide(table(
        [cell("자격증"), cell(NAMES[1])],
        [cell("자격증"), cell(NAMES[1])],
    ))})
    candidate = ProfileCandidateDocument(certifications=[_duplicate(), _duplicate()])
    assert _recover(candidate, raw=raw, page=NAMES[1]) == (candidate, frozenset())


def test_native_duplicate_group_reference_budget_is_atomic():
    broad = SourceRef(document_id=DOC, page_no=1, quote_text=VALUE)
    rows = [_duplicate(source_refs=[broad]), _duplicate()]
    candidate = ProfileCandidateDocument(certifications=rows)
    out, indexes = _recover(candidate, max_refs=1)
    assert out.certifications[:2] == rows
    assert indexes == frozenset({2, 3, 4})


def test_native_duplicate_group_missing_page_scope_preserves_candidates():
    store, doc = _fixture()
    native = load_native_certifications(
        store, doc, page_texts={(DOC, 1): VALUE}, max_quote_chars=400,
    )
    rows = [_duplicate(), _duplicate()]
    out, indexes = supplement_native_certifications(
        ProfileCandidateDocument(certifications=rows), native, max_source_refs=5,
    )
    assert out.certifications[:2] == rows
    assert indexes == frozenset({2, 3, 4})


def test_native_duplicate_group_preserves_zero_confidence():
    out, _ = _recover(ProfileCandidateDocument(certifications=[
        _duplicate(confidence=0.0), _duplicate(),
    ]))
    assert out.certifications[0].confidence == 0.0
