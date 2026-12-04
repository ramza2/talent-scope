"""V43-C native row grounding and service route regression, no live AI/DB."""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.ai.schemas.profile_candidate import SourceRef
from app.modules.analysis.docx_native_project_inventory import NativeProjectRow
from app.modules.analysis.docx_native_project_authority import (
    BoundProjectRow, NativeDocxProjectAuthority,
)
from app.modules.analysis.docx_native_relation_grounding import (
    assemble_row_relations, classify_native_batches,
)
from app.modules.analysis.docx_native_row_relations import (
    RELATIONS_SYSTEM_PROMPT, RELATION_FIELDS, RowRelationProtocolError,
    parse_relation_response, recover_relation_response, plan_relation_batches, row_id,
)


DOC = "00000000-0000-0000-0000-000000000043"


def make_authority(*, original=None, prompt=None):
    rows = (
        NativeProjectRow(
            6, 2, "합성 공공행정 정보시스템 운영", "2020.01~2021.01", "공공기관A",
            "회사A", "PL", "정보시스템 운영 Oracle 관리",
            "2020.01", "2021.01", False, False,
            ("합성 공공행정 정보시스템 운영", "2020.01~2021.01", "공공기관A",
             "회사A", "PL", "정보시스템 운영 Oracle 관리"),
        ),
        NativeProjectRow(
            6, 3, "합성 장비 유지보수", "2021.02~2022.03", "Oracle 고객사",
            "회사B", "PMO", "Linux 설치 ROAD 점검",
            "2021.02", "2022.03", False, False,
            ("합성 장비 유지보수", "2021.02~2022.03", "Oracle 고객사",
             "회사B", "PMO", "Linux 설치 ROAD 점검"),
        ),
    )
    pages = {i: "\n".join(r.source_cells) for i, r in enumerate(rows, start=1)}
    original = pages if original is None else original
    prompt = original if prompt is None else prompt
    return NativeDocxProjectAuthority(
        DOC, tuple(BoundProjectRow(r, (SourceRef(
            document_id=DOC, page_no=i, quote_text=r.project_name_raw,
        ),)) for i, r in enumerate(rows, start=1)), original, prompt,
    )


def code(value, kind, name, *, active=True, parent=None):
    return SimpleNamespace(code=value, code_type=kind, name=name,
                           is_active=active, parent_code=parent)


CODES = [
    code("JOB-MGT-PL", "JOB", "PL"),
    code("JOB-MGT-PM", "JOB", "PM"),
    code("JOB-DEV-BE", "JOB", "백엔드개발자"),
    code("EXP-INFRA", "EXP", "인프라"),
    code("EXP-SEC-BUILD", "EXP", "보안 구축"),
    code("TECH-DB-ORACLE", "TECH", "Oracle", parent="TECH-DB"),
    code("TECH-OS-LINUX", "TECH", "Linux", parent="TECH-OS"),
    code("TECH-SEC-AD", "TECH", "AD", parent="TECH-SEC"),
    code("TECH-OTHER", "TECH", "ROAD", active=False, parent="TECH"),
    code("CUSTOMER-PUBLIC", "CUSTOMER_TYPE", "공공기관"),
    code("BIZ-GOV", "BIZ", "공공행정"),
]


def rel(code, quote):
    return {"code": code, "quote": quote}


def answer(key, **fields):
    return {"id": key, **{field: [] for field in RELATION_FIELDS}, **fields}


def assemble(authority, *, rows=None, codes=None, aliases=None, catalog=None, limit=400):
    ids = tuple(row_id(b.row) for b in authority.rows)
    codes = CODES if codes is None else codes
    catalog = {c.code: (c.code_type, c.is_active) for c in codes} if catalog is None else catalog
    raw = {"rows": rows if rows is not None else [answer(key) for key in ids]}
    return assemble_row_relations(
        authority, parse_relation_response(raw, expected_ids=ids),
        catalog=catalog, codes=codes, aliases=aliases or {},
        page_texts={(DOC, page): text for page, text in authority.prompt_pages.items()},
        allowed_documents={DOC: set(authority.prompt_pages)},
        max_quote_chars=limit,
    )


def test_grounded_classification_keeps_roots_and_all_five_fields():
    authority = make_authority()
    rows = [
        answer("T6:R2",
               jobs=[rel("JOB-MGT-PL", "PL")],
               expertise=[rel("EXP-INFRA", "정보시스템 운영 Oracle 관리")],
               business_domains=[rel("BIZ-GOV", "공공행정")],
               customer_types=[rel("CUSTOMER-PUBLIC", "공공기관")]),
        answer("T6:R3"),
    ]
    candidate = assemble(authority, rows=rows)
    assert authority.preserves_roots(candidate)
    a, b = candidate.projects
    assert [r.code for r in a.jobs] == ["JOB-MGT-PL"]
    assert [r.code for r in a.expertise] == ["EXP-INFRA"]
    assert [r.code for r in a.skills] == ["TECH-DB-ORACLE"]
    assert [r.code for r in b.skills] == ["TECH-OS-LINUX"]
    assert [r.code for r in a.customer_types] == ["CUSTOMER-PUBLIC"]
    assert [r.code for r in a.business_domains] == ["BIZ-GOV"]
    for project in candidate.projects:
        for field in RELATION_FIELDS:
            for relation in getattr(project, field):
                for ref in relation.source_refs:
                    assert ref.document_id == DOC
                    assert ref.page_no in {r.page_no for r in project.source_refs}
                    assert ref.quote_text in authority.original_pages[ref.page_no]


def test_wrong_row_type_code_semantics_and_embedded_pm_are_rejected():
    authority = make_authority()
    rows = [
        answer("T6:R2", jobs=[
            rel("JOB-MGT-PM", "PM"),
            rel("JOB-DEV-BE", "Oracle 관리"),
            rel("EXP-INFRA", "PL"),
            rel("JOB-UNKNOWN", "PL"),
        ], expertise=[rel("EXP-SEC-BUILD", "정보시스템 운영 Oracle 관리")],
           skills=[rel("TECH-OS-LINUX", "Linux 설치")]),
        answer("T6:R3", jobs=[rel("JOB-MGT-PM", "PM"), rel("JOB-MGT-PL", "PL")],
               skills=[rel("TECH-DB-ORACLE", "Oracle 고객사")]),
    ]
    candidate = assemble(authority, rows=rows)
    assert authority.preserves_roots(candidate)
    assert not candidate.projects[0].jobs
    assert not candidate.projects[0].expertise
    assert not candidate.projects[1].jobs
    assert [r.code for r in candidate.projects[0].skills] == ["TECH-DB-ORACLE"]
    assert [r.code for r in candidate.projects[1].skills] == ["TECH-OS-LINUX"]


def test_inactive_snapshot_mismatch_and_ambiguous_aliases_are_rejected():
    authority = make_authority()
    codes = CODES + [code("TECH-OTHER-ORACLE", "TECH", "Oracle", parent="TECH-OTHER")]
    candidate = assemble(authority, codes=codes)
    assert not candidate.projects[0].skills
    snapshot = {c.code: (c.code_type, c.is_active) for c in CODES}
    snapshot["TECH-DB-ORACLE"] = ("TECH", False)
    candidate = assemble(authority, catalog=snapshot)
    assert not candidate.projects[0].skills
    assert [r.code for r in candidate.projects[1].skills] == ["TECH-OS-LINUX"]


def test_tech_group_is_not_a_leaf_skill():
    authority = make_authority()
    codes = CODES + [code("TECH-GROUP", "TECH", "관리", parent="TECH")]
    codes.append(code("TECH-CHILD", "TECH", "SyntheticChild", parent="TECH-GROUP"))
    candidate = assemble(authority, codes=codes)
    assert [r.code for r in candidate.projects[0].skills] == ["TECH-DB-ORACLE"]


def test_exact_original_quote_reanchored_and_prompt_scope_required():
    authority = make_authority()
    original = dict(authority.original_pages)
    original[1] = original[1].replace("Oracle 관리", "Ora\ncle 관리")
    candidate = assemble(replace(authority, original_pages=original, prompt_pages=original))
    assert "Ora\ncle 관리" in candidate.projects[0].skills[0].source_refs[0].quote_text
    prompt = {**original, 1: original[1].replace("Ora\ncle 관리", "")}
    candidate = assemble(replace(authority, original_pages=original, prompt_pages=prompt))
    assert not candidate.projects[0].skills


def test_ambiguous_page_occurrence_fails_closed():
    authority = make_authority()
    pages = dict(authority.original_pages)
    pages[1] += "\n정보시스템 운영 Oracle 관리"
    candidate = assemble(replace(authority, original_pages=pages, prompt_pages=pages))
    assert not candidate.projects[0].skills


def test_batch_failure_never_calls_remaining_batches():
    authority = make_authority()
    batches = plan_relation_batches((b.row for b in authority.rows), max_rows=1)
    calls = []

    def call(payload, index):
        calls.append(index)
        return {"rows": []}

    with pytest.raises(RowRelationProtocolError):
        classify_native_batches(batches, call=call)
    assert calls == [0]


# Reuse the existing V42 scripted provider and service fixture. No live AI.
def service_fixture(monkeypatch, chat, *, flag=True, bind=True):
    from test_project_partial_v42_service import (
        _build_service, _ScriptedLLM, _DOC_ID, _page_texts,
    )
    from app.modules.analysis.project_partial import ProjectPartialRecovery

    llm = _ScriptedLLM(chat)
    run, tracker, reached, service, _ = _build_service(
        monkeypatch, llm, partial_recovery=ProjectPartialRecovery(),
    )
    service.settings.analysis_docx_native_relations_enabled = flag
    service.repo.list_aliases_for_codes.return_value = {}
    pages = {i: _page_texts()[(_DOC_ID, i)] for i in range(1, 7)}
    bounds = []
    for i in range(1, 6):
        title = f"프로젝트-{i}"
        period = f"201{i}.01~201{i}.12"
        row = NativeProjectRow(
            6, i + 1, title, period, f"고객-{i}", "", "PL", "PL 역할 요약",
            f"201{i}.01", f"201{i}.12", False, False,
            (title, period, f"고객-{i}", "PL", "PL 역할 요약"),
        )
        bounds.append(BoundProjectRow(row, (SourceRef(
            document_id=_DOC_ID, page_no=i, quote_text=title,
        ),)))
    authority = NativeDocxProjectAuthority(_DOC_ID, tuple(bounds), pages, pages)
    original = service._extract_staged_compact_candidate

    def wrapped(**kwargs):
        return original(**kwargs, native_docx_authority=authority if bind else None)

    service._extract_staged_compact_candidate = wrapped
    return run, tracker, reached, service, llm, authority


def response_for_prompt(user_prompt):
    payload = json.loads(user_prompt.split("Project row JSON (data):\n", 1)[1].split("\nReturn only", 1)[0])
    return {"rows": [answer(r["id"], jobs=[rel("JOB-MGT-PL", "PL 역할 요약")]) for r in payload["rows"]]}


def chat_ok(*, system_prompt, user_prompt, log_context, max_completion_tokens):
    from test_project_partial_v42_service import _core_payload
    if log_context["phase"] == "core":
        return _core_payload()
    assert system_prompt == RELATIONS_SYSTEM_PROMPT
    assert max_completion_tokens > 0
    return response_for_prompt(user_prompt)


def test_enabled_service_uses_two_row_batches_and_preserves_core(monkeypatch):
    run, tracker, reached, _, llm, authority = service_fixture(monkeypatch, chat_ok)
    candidate = run()
    project_calls = [c for c in llm.chat_calls if c["phase"] == "projects"]
    assert len(project_calls) == 2
    assert authority.preserves_roots(candidate)
    assert all([r.code for r in p.jobs] == ["JOB-MGT-PL"] for p in candidate.projects)
    assert candidate.profile.name == "홍길동"
    assert not tracker.partial
    assert reached["root_rel"] >= 1 and reached["v39_docx"] == reached["kosa"] == 0


@pytest.mark.parametrize("flag,bind", [(False, True), (True, False)])
def test_flag_off_or_unbound_keeps_legacy_projects(monkeypatch, flag, bind):
    from test_project_partial_v42_service import _core_payload, _project_payload

    def chat(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        if log_context["phase"] == "core":
            return _core_payload()
        assert system_prompt != RELATIONS_SYSTEM_PROMPT
        i = log_context["chunk_index"] + 1
        return _project_payload(f"프로젝트-{i}", page_no=i)

    run, _, _, _, llm, authority = service_fixture(monkeypatch, chat, flag=flag, bind=bind)
    candidate = run()
    assert len([c for c in llm.chat_calls if c["phase"] == "projects"]) == 6
    if bind:
        assert authority.preserves_roots(candidate)


def test_token_plan_splits_only_at_row_boundaries(monkeypatch):
    from test_project_partial_v42_service import _count
    run, _, _, _, llm, authority = service_fixture(monkeypatch, chat_ok)
    original_count = llm.count_prompt_tokens

    def count(*, system_prompt, user_prompt, log_context=None):
        if system_prompt == RELATIONS_SYSTEM_PROMPT:
            payload = json.loads(user_prompt.split("Project row JSON (data):\n", 1)[1].split("\nReturn only", 1)[0])
            return _count(9000 if len(payload["rows"]) > 2 else 500)
        return original_count(system_prompt=system_prompt, user_prompt=user_prompt, log_context=log_context)

    llm.count_prompt_tokens = count
    candidate = run()
    assert authority.preserves_roots(candidate)
    assert len([c for c in llm.chat_calls if c["phase"] == "projects"]) == 3


@pytest.mark.parametrize("failure", ["malformed", "length", "provider"])
def test_native_failure_does_not_fall_back_or_repeat_chat(monkeypatch, failure):
    from app.ai.providers.errors import AIProviderError
    from app.modules.analysis.service import InsufficientCandidateError
    from test_project_partial_v42_service import _core_payload, _trunc

    def chat(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        if log_context["phase"] == "core":
            return _core_payload()
        assert system_prompt == RELATIONS_SYSTEM_PROMPT
        if failure == "malformed":
            return {"rows": []}
        if failure == "length":
            raise _trunc()
        raise AIProviderError("synthetic outage")

    run, tracker, _, _, llm, _ = service_fixture(monkeypatch, chat)
    with pytest.raises(InsufficientCandidateError):
        run()
    assert len([c for c in llm.chat_calls if c["phase"] == "projects"]) == 1
    assert not tracker.partial


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_code_semantic_checks_each_quote_before_deduplication(reverse):
    authority = make_authority()
    # Both quotes are literal row evidence, but only one proves INFRA expertise.
    values = [rel("EXP-INFRA", "정보시스템 운영 Oracle 관리"),
              rel("EXP-INFRA", "Oracle 관리")]
    if reverse:
        values.reverse()
    recovered = recover_relation_response(
        {"rows": [answer("T6:R2", expertise=values), answer("T6:R3")]},
        expected_ids=("T6:R2", "T6:R3"),
    )
    candidate = assemble_row_relations(
        authority, recovered.classifications,
        catalog={c.code: (c.code_type, c.is_active) for c in CODES},
        codes=CODES, aliases={},
        page_texts={(DOC, page): text for page, text in authority.prompt_pages.items()},
        allowed_documents={DOC: set(authority.prompt_pages)},
    )
    assert authority.preserves_roots(candidate)
    assert recovered.diagnostics == {"duplicate_relation_code": 1}
    expertise = candidate.projects[0].expertise
    assert [r.code for r in expertise] == ["EXP-INFRA"]
    assert [r.quote_text for r in expertise[0].source_refs] == ["정보시스템 운영 Oracle 관리"]


def test_recovered_batch_continues_only_planned_calls_and_reports_counts():
    authority = make_authority()
    batches = plan_relation_batches((b.row for b in authority.rows), max_rows=1)
    calls = []
    diagnostics = []

    def call(payload, index):
        calls.append(index)
        key = json.loads(payload)["rows"][0]["id"]
        return {"rows": [answer(key, jobs=[rel("JOB-MGT-PL", ""), rel("JOB-MGT-PL", "PL")])]
                if index == 0 else [answer(key)]}

    proposals = classify_native_batches(
        batches, call=call, on_diagnostics=lambda i, counts: diagnostics.append((i, counts)),
    )
    assert calls == [0, 1]
    assert tuple(p.row_id for p in proposals) == ("T6:R2", "T6:R3")
    assert diagnostics == [(0, {"invalid_relation_quote": 1}), (1, {})]
    assert len(proposals[0].relations[0]) == 1


def test_missing_row_still_gets_native_root_and_deterministic_tech():
    authority = make_authority()
    recovered = recover_relation_response(
        {"rows": [answer("T6:R2", jobs=[rel("JOB-MGT-PL", "PL")])]},
        expected_ids=("T6:R2", "T6:R3"),
    )
    candidate = assemble_row_relations(
        authority, recovered.classifications,
        catalog={c.code: (c.code_type, c.is_active) for c in CODES},
        codes=CODES, aliases={},
        page_texts={(DOC, page): text for page, text in authority.prompt_pages.items()},
        allowed_documents={DOC: set(authority.prompt_pages)},
    )
    assert recovered.diagnostics == {"missing_row": 1}
    assert authority.preserves_roots(candidate)
    assert not candidate.projects[1].jobs
    assert [r.code for r in candidate.projects[1].skills] == ["TECH-OS-LINUX"]


def test_service_recovers_bad_relation_without_reextracting_core(monkeypatch, caplog):
    def chat(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        raw = chat_ok(
            system_prompt=system_prompt, user_prompt=user_prompt,
            log_context=log_context, max_completion_tokens=max_completion_tokens,
        )
        if log_context["phase"] == "projects" and log_context["chunk_index"] == 0:
            values = raw["rows"][0]["jobs"]
            values.extend([values[0].copy(), rel("JOB-MGT-PL", ""),
                           rel("JOB-MGT-PL", "PL 역할 요약")])
            raw["rows"].pop()
        return raw

    run, tracker, reached, _, llm, authority = service_fixture(monkeypatch, chat)
    with caplog.at_level("INFO"):
        candidate = run()
    assert authority.preserves_roots(candidate)
    assert candidate.profile.name == "홍길동"
    assert [r.code for r in candidate.projects[0].jobs] == ["JOB-MGT-PL"]
    assert not candidate.projects[3].jobs
    assert [r.code for r in candidate.projects[4].jobs] == ["JOB-MGT-PL"]
    assert len([c for c in llm.chat_calls if c["phase"] == "projects"]) == 2
    assert reached["v39_docx"] == reached["kosa"] == 0
    assert not tracker.partial  # not the V42 short-page recovery mechanism
    assert "response_status=RECOVERED_RESPONSE" in caplog.text
    assert "duplicate_relation_code" in caplog.text
    assert "invalid_relation_quote" in caplog.text
    assert "missing_row" in caplog.text
