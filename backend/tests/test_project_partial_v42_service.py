"""V42-B service-path partial recovery regression (mock LLM, no ops DB/AI)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://talentscope:talentscope@127.0.0.1:5432/talentscope",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("APP_SECRET_KEY", "test-secret")
os.environ["APP_ENV"] = "test"

_DOC_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_PAGE6_BODY = (
    "Short trailing DOCX page leaf for V42-B: no project clue remains here, "
    "only repeated finish_reason=length truncations on fir"
)
assert len(_PAGE6_BODY) == 124


def _trunc(*, completion_tokens: int = 2867):
    from app.ai.providers.errors import AIResponseTruncatedError

    return AIResponseTruncatedError(
        meta={"finish_reason": "length", "completion_tokens": completion_tokens}
    )


def _core_payload() -> dict:
    return {
        "p": {"n": "홍길동", "tg": "EXPERT", "ac": "ABC테크", "cdv": "10년"},
        "j": [{"v": "PL", "c": "JOB-MGT-PL", "t": "PRIMARY"}],
        "s": [
            {"v": "Python", "c": "TECH-LANG-PYTHON"},
            {"v": "AD", "c": "TECH-SEC-AD"},
        ],
        "x": [
            {"v": "사업관리", "c": "EXP-MGT"},
            {"v": "정보보안 운영", "c": "EXP-SEC-OPS"},
        ],
        "w": [{"co": "ABC테크", "ti": "책임", "s": "2018-01", "e": "2024-12"}],
        "e": [{"sc": "서울대", "mj": "컴공", "dg": "학사"}],
        "c": [{"n": "정보처리기사", "acq": "2010.12"}],
        "conf": 0.9,
    }


def _project_payload(name: str, *, page_no: int) -> dict:
    return {
        "pr": [
            {
                "n": name,
                "cust": f"고객-{page_no}",
                "s": f"201{page_no}-01",
                "e": f"201{page_no}-12",
                "resp": "PL",
                "r": [{"d": "D1", "p": page_no, "q": name}],
            }
        ]
    }


def _six_page_blocks() -> str:
    pages = []
    for page_no in range(1, 6):
        pages.append(
            f"[PAGE {page_no}]\n"
            f"프로젝트-{page_no} 수행 이력 고객-{page_no} "
            f"201{page_no}.01~201{page_no}.12 PL 역할 요약\n"
        )
    pages.append(f"[PAGE 6]\n{_PAGE6_BODY}")
    return (
        "[DOCUMENT]\n"
        f"document_id: {_DOC_ID}\n"
        "filename: synthetic.docx\n"
        "document_type: DOC-RESUME\n"
        "content:\n"
        + "".join(pages)
    )


def _page_texts() -> dict[tuple[str, int], str]:
    texts: dict[tuple[str, int], str] = {}
    for page_no in range(1, 6):
        texts[(_DOC_ID, page_no)] = (
            f"프로젝트-{page_no} 수행 이력 고객-{page_no} "
            f"201{page_no}.01~201{page_no}.12 PL 역할 요약"
        )
    texts[(_DOC_ID, 6)] = _PAGE6_BODY
    return texts


def _settings(**overrides):
    from app.core.config import Settings

    args = dict(
        llm_base_url="https://gateway.example.test",
        llm_api_key="k",
        llm_model="qwen3-14b",
        analysis_llm_enable_thinking=False,
        analysis_token_count_max_attempts=3,
        analysis_project_split_max_depth=3,
        analysis_project_split_max_calls=16,
        analysis_core_output_ratio=0.25,
        analysis_core_split_max_depth=3,
        analysis_core_split_max_calls=16,
        analysis_project_output_ratio=0.35,
        analysis_token_safety_ratio=0.05,
    )
    args.update(overrides)
    return Settings(**args)


def _caps(window: int = 10_000):
    from app.ai.providers.model_capabilities import ModelCapabilities

    return ModelCapabilities(
        model_id="qwen3-14b",
        context_window=window,
        supports_thinking=True,
        supports_tools=True,
        deployment_id="dep-1",
        route_id="route-1",
        routing_version=1,
        status="VERIFIED",
    )


def _count(prompt_tokens: int = 500, window: int = 10_000):
    from app.ai.providers.token_count import TokenCountResult

    return TokenCountResult(
        model="qwen3-14b",
        prompt_tokens=prompt_tokens,
        context_window=window,
        status="VERIFIED",
        deployment_id="dep-1",
        route_id="route-1",
        routing_version=1,
    )


class _ScriptedLLM:
    def __init__(self, chat_fn) -> None:
        self.chat_fn = chat_fn
        self.chat_calls: list[dict] = []
        self.count_calls = 0

    def count_prompt_tokens(self, *, system_prompt, user_prompt, log_context=None):
        self.count_calls += 1
        return _count()

    def complete_json(
        self,
        *,
        system_prompt,
        user_prompt,
        log_context=None,
        max_completion_tokens=None,
    ):
        ctx = dict(log_context or {})
        self.chat_calls.append(
            {
                "phase": ctx.get("phase"),
                "chunk_index": ctx.get("chunk_index"),
                "split_depth": ctx.get("split_depth"),
                "max_completion_tokens": max_completion_tokens,
                "user_prompt": user_prompt,
            }
        )
        return self.chat_fn(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            log_context=ctx,
            max_completion_tokens=max_completion_tokens,
        )


def _build_service(monkeypatch, llm, *, partial_recovery, prompt_version="profile-extract-v25"):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import app.modules.analysis.service as svc_mod
    from app.ai.prompts.profile_extract import resolve_profile_prompt
    from app.modules.analysis.project_partial import ProjectPartialRecovery
    from app.modules.analysis.service import AnalysisService
    from app.modules.analysis.source_builder import DocumentSnapshot, PageSnapshot

    settings = _settings()
    monkeypatch.setattr(svc_mod, "fetch_model_capabilities", lambda *_a, **_k: _caps())
    monkeypatch.setattr(svc_mod, "get_settings", lambda: settings)

    reached = {"v39_docx": 0, "root_rel": 0, "kosa": 0}
    real_docx = svc_mod.supplement_docx_career_table_projects
    real_root = svc_mod.supplement_root_job_exp_evidence_from_project_relations
    real_kosa = svc_mod.supplement_kosa_table_projects

    def wrap_docx(*args, **kwargs):
        reached["v39_docx"] += 1
        return real_docx(*args, **kwargs)

    def wrap_root(*args, **kwargs):
        reached["root_rel"] += 1
        return real_root(*args, **kwargs)

    def wrap_kosa(*args, **kwargs):
        reached["kosa"] += 1
        return real_kosa(*args, **kwargs)

    monkeypatch.setattr(svc_mod, "supplement_docx_career_table_projects", wrap_docx)
    monkeypatch.setattr(
        svc_mod, "supplement_root_job_exp_evidence_from_project_relations", wrap_root
    )
    monkeypatch.setattr(svc_mod, "supplement_kosa_table_projects", wrap_kosa)

    repo = MagicMock()
    repo.list_active_codes.return_value = [
        SimpleNamespace(
            code="JOB-MGT-PL", code_type="JOB", name="PL",
            is_active=True, parent_code=None,
        ),
        SimpleNamespace(
            code="TECH-LANG-PYTHON", code_type="TECH", name="Python",
            is_active=True, parent_code=None,
        ),
        SimpleNamespace(
            code="TECH-SEC-AD", code_type="TECH", name="AD",
            is_active=True, parent_code=None,
        ),
        SimpleNamespace(
            code="EXP-MGT", code_type="EXP", name="사업관리",
            is_active=True, parent_code=None,
        ),
        SimpleNamespace(
            code="EXP-SEC-OPS", code_type="EXP", name="정보보안 운영",
            is_active=True, parent_code=None,
        ),
    ]
    repo.list_aliases_for_codes.return_value = []

    service = AnalysisService.__new__(AnalysisService)
    service.repo = repo
    service.settings = settings
    service.llm = llm
    service.db = MagicMock()
    service.storage = MagicMock()

    tracker = partial_recovery if partial_recovery is not None else ProjectPartialRecovery()
    docs = (
        DocumentSnapshot(
            id=UUID(_DOC_ID),
            original_filename="synthetic.docx",
            extension="docx",
            mime_type=(
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document"
            ),
            storage_key="k1",
            preview_storage_key=None,
            document_type_code="DOC-RESUME",
            document_type_name="이력서",
            version_no=1,
            person_id=uuid4(),
            pages=[
                PageSnapshot(
                    page_no=page_no,
                    extracted_text=_page_texts()[(_DOC_ID, page_no)],
                    layout_json=None,
                )
                for page_no in range(1, 7)
            ],
        ),
    )
    blocks = _six_page_blocks()
    prompt = resolve_profile_prompt(prompt_version)
    assert prompt.project_page_recall_split is True

    def run():
        return service._extract_staged_compact_candidate(
            prompt=prompt,
            document_blocks=blocks,
            catalog_map={
                "JOB-MGT-PL": ("JOB", True),
                "TECH-LANG-PYTHON": ("TECH", True),
                "TECH-SEC-AD": ("TECH", True),
                "EXP-MGT": ("EXP", True),
                "EXP-SEC-OPS": ("EXP", True),
            },
            allowed_documents={_DOC_ID: {1, 2, 3, 4, 5, 6}},
            page_texts=_page_texts(),
            documents=docs,
            source_char_count=max(600, len(blocks)),
            base_log={"analysis_run_id": "v42b-synthetic", "document_count": 1},
            vlm_pages=0,
            partial_recovery=tracker,
        )

    return run, tracker, reached, service, llm


@pytest.mark.parametrize("prompt_version", ["profile-extract-v25", "profile-extract-v26"])
def test_six_page_short_leaf_keeps_prior_projects_and_reaches_v39(monkeypatch, prompt_version):
    from app.modules.analysis.project_partial import ProjectPartialRecovery

    per_chunk: dict[int, int] = {}

    def chat_fn(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        phase = log_context.get("phase")
        if phase == "core":
            return _core_payload()
        assert phase == "projects"
        idx = log_context.get("chunk_index")
        assert idx is not None
        per_chunk[idx] = per_chunk.get(idx, 0) + 1
        if idx == 5:
            raise _trunc(
                completion_tokens=2867 if per_chunk[idx] == 1 else 4618
            )
        assert 0 <= idx <= 4
        return _project_payload(f"프로젝트-{idx + 1}", page_no=idx + 1)

    llm = _ScriptedLLM(chat_fn)
    run, tracker, reached, _service, _llm = _build_service(
        monkeypatch, llm, partial_recovery=ProjectPartialRecovery(),
        prompt_version=prompt_version,
    )
    candidate = run()

    assert tracker.partial is True
    assert tracker.metadata() == {
        "reason": "PROJECT_SHORT_PAGE_LENGTH_EXHAUSTED",
        "failed_chunk_count": 1,
        "failed_page_chunk_index": 5,
        "requires_review": True,
    }
    assert tracker.has_evidenced_project(candidate)
    names = {project.project_name for project in candidate.projects}
    assert {"프로젝트-1", "프로젝트-2", "프로젝트-3", "프로젝트-4", "프로젝트-5"} <= names
    assert reached["v39_docx"] == 1
    assert reached["root_rel"] >= 1
    assert per_chunk.get(5) == 2
    project_calls = [c for c in llm.chat_calls if c["phase"] == "projects"]
    assert any(
        c["chunk_index"] == 5 and c["max_completion_tokens"] is not None
        and c["max_completion_tokens"] > 3500
        for c in project_calls
    )
    # Guard: successful path must not raise.
    assert candidate.profile.name == "홍길동"


def test_six_page_partial_persists_reviewing_metadata_and_audit(monkeypatch):
    from app.ai.schemas.profile_candidate import ProfileCandidateDocument
    from app.modules.analysis.diff_engine import DiffSpec
    import app.modules.analysis.service as svc_mod
    from app.modules.analysis.service import AnalysisService

    events: list[tuple] = []
    started = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
    run = SimpleNamespace(
        status="PROCESSING",
        prompt_version="profile-extract-v25",
        started_at=started,
    )
    partial = {
        "reason": "PROJECT_SHORT_PAGE_LENGTH_EXHAUSTED",
        "failed_chunk_count": 1,
        "failed_page_chunk_index": 5,
        "requires_review": True,
    }

    class FakeRepo:
        def replace_diffs(self, run_id, rows):
            events.append(("diffs", rows))

        def mark_reviewing(self, row, *, candidate_json, overall_confidence):
            events.append(("candidate", candidate_json))
            row.status = "REVIEWING"

        def add_audit(self, **kwargs):
            events.append(("audit", kwargs["after"]))

    monkeypatch.setattr(
        svc_mod,
        "lock_current_attempt",
        lambda db, run_id, expected: run,
    )
    service = AnalysisService.__new__(AnalysisService)
    service.repo = FakeRepo()
    service.db = SimpleNamespace(commit=lambda: events.append(("commit", None)))
    candidate = ProfileCandidateDocument.model_validate(
        {
            "profile": {"name": "홍길동"},
            "projects": [
                {
                    "project_name": "프로젝트-1",
                    "source_refs": [
                        {
                            "document_id": _DOC_ID,
                            "page_no": 1,
                            "quote_text": "프로젝트-1",
                        }
                    ],
                }
            ],
            "analysis": {"overall_confidence": 0.9},
        }
    )
    spec = DiffSpec(
        entity_type="PROJECT",
        change_type="NEW",
        candidate_path="projects",
        new_value={"project_name": "프로젝트-1"},
    )

    assert (
        service._persist_reviewing(
            uuid4(),
            candidate=candidate,
            specs=[spec],
            actor_user_id=None,
            expected_started_at=started,
            project_partial=partial,
        )
        == "REVIEWING"
    )
    candidate_event = next(item for item in events if item[0] == "candidate")
    assert candidate_event[1]["project_analysis_partial"] == partial
    assert "projects" in candidate_event[1]
    audit_event = next(item for item in events if item[0] == "audit")
    assert audit_event[1]["status"] == "REVIEWING"
    assert audit_event[1]["project_analysis_partial"] == partial
    assert ("commit", None) in events


def test_provider_error_on_short_leaf_stays_failed(monkeypatch):
    from app.ai.providers.errors import AIProviderError
    from app.modules.analysis.project_partial import ProjectPartialRecovery
    from app.modules.analysis.service import InsufficientCandidateError

    per_chunk: dict[int, int] = {}

    def chat_fn(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        phase = log_context.get("phase")
        if phase == "core":
            return _core_payload()
        idx = log_context.get("chunk_index")
        per_chunk[idx] = per_chunk.get(idx, 0) + 1
        if idx == 5:
            if per_chunk[idx] == 1:
                raise _trunc()
            raise AIProviderError("provider failure")
        return _project_payload(f"프로젝트-{idx + 1}", page_no=idx + 1)

    run, tracker, _reached, _service, _llm = _build_service(
        monkeypatch, _ScriptedLLM(chat_fn), partial_recovery=ProjectPartialRecovery()
    )
    with pytest.raises(InsufficientCandidateError):
        run()
    assert tracker.metadata() is None


def test_second_chunk_failure_stays_failed(monkeypatch):
    from app.ai.providers.errors import AIProviderError
    from app.modules.analysis.project_partial import ProjectPartialRecovery
    from app.modules.analysis.service import InsufficientCandidateError

    def chat_fn(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        phase = log_context.get("phase")
        if phase == "core":
            return _core_payload()
        idx = log_context.get("chunk_index")
        if idx == 0:
            return _project_payload("프로젝트-1", page_no=1)
        if idx == 1:
            raise AIProviderError("second chunk provider failure")
        return _project_payload(f"프로젝트-{idx + 1}", page_no=idx + 1)

    run, tracker, _reached, _service, _llm = _build_service(
        monkeypatch, _ScriptedLLM(chat_fn), partial_recovery=ProjectPartialRecovery()
    )
    with pytest.raises(InsufficientCandidateError):
        run()
    assert tracker.metadata() is None


def test_partial_without_evidenced_project_stays_failed(monkeypatch):
    from app.modules.analysis.project_partial import ProjectPartialRecovery
    from app.modules.analysis.service import InsufficientCandidateError

    per_chunk: dict[int, int] = {}

    def chat_fn(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        phase = log_context.get("phase")
        if phase == "core":
            return _core_payload()
        idx = log_context.get("chunk_index")
        per_chunk[idx] = per_chunk.get(idx, 0) + 1
        if idx == 5:
            raise _trunc(
                completion_tokens=2867 if per_chunk[idx] == 1 else 4618
            )
        # Prior chunks return no projects at all — nothing evidenced survives.
        return {"pr": []}

    run, tracker, _reached, _service, _llm = _build_service(
        monkeypatch, _ScriptedLLM(chat_fn), partial_recovery=ProjectPartialRecovery()
    )
    with pytest.raises(InsufficientCandidateError):
        run()
    assert tracker.partial is True
    assert tracker.metadata()["failed_page_chunk_index"] == 5


def test_normal_analysis_candidate_json_omits_partial_diagnostic(monkeypatch):
    from app.ai.schemas.profile_candidate import ProfileCandidateDocument
    import app.modules.analysis.service as svc_mod
    from app.modules.analysis.service import AnalysisService

    events: list[tuple] = []
    started = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
    run = SimpleNamespace(
        status="PROCESSING",
        prompt_version="profile-extract-v25",
        started_at=started,
    )

    class FakeRepo:
        def replace_diffs(self, run_id, rows):
            events.append(("diffs", rows))

        def mark_reviewing(self, row, *, candidate_json, overall_confidence):
            events.append(("candidate", candidate_json))
            row.status = "REVIEWING"

        def add_audit(self, **kwargs):
            events.append(("audit", kwargs["after"]))

    monkeypatch.setattr(
        svc_mod, "lock_current_attempt", lambda db, run_id, expected: run
    )
    service = AnalysisService.__new__(AnalysisService)
    service.repo = FakeRepo()
    service.db = SimpleNamespace(commit=lambda: events.append(("commit", None)))
    # LLM/raw path cannot invent the server diagnostic key.
    candidate = ProfileCandidateDocument.model_validate(
        {
            "profile": {"name": "홍길동"},
            "project_analysis_partial": {"requires_review": True},
            "analysis": {"overall_confidence": 0.8},
        }
    )
    assert "project_analysis_partial" not in candidate.to_storage_dict()
    assert (
        service._persist_reviewing(
            uuid4(),
            candidate=candidate,
            specs=[],
            actor_user_id=None,
            expected_started_at=started,
            project_partial=None,
        )
        == "REVIEWING"
    )
    stored = next(item for item in events if item[0] == "candidate")[1]
    assert "project_analysis_partial" not in stored
    audit = next(item for item in events if item[0] == "audit")[1]
    assert "project_analysis_partial" not in audit


def test_v41_execution_generation_guard_still_blocks_stale_attempt():
    """Pinned V41 attempt fence remains independent of V42-B partial recovery."""
    from app.modules.analysis.execution_guard import (
        AnalysisAttemptSuperseded,
        lock_current_attempt,
    )

    started = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
    run = SimpleNamespace(
        id=uuid4(),
        status="PROCESSING",
        started_at=started + __import__("datetime").timedelta(minutes=1),
    )

    class _Result:
        def scalar_one_or_none(self):
            return run

    class _DB:
        def execute(self, *_a, **_k):
            return _Result()

    with pytest.raises(AnalysisAttemptSuperseded):
        lock_current_attempt(_DB(), run.id, started)


def test_v47b3_v26_service_core_guard_diff_and_evidence(monkeypatch):
    """Real staged extraction + post-merge Guard + Diff; fake external IO."""
    from app.ai.prompts.profile_extract import resolve_profile_prompt
    from app.modules.analysis.service import _RunContext
    from app.modules.analysis.source_builder import (
        AnalysisSourceBundle, DocumentSnapshot, DocumentSourceBlock, PageSnapshot,
    )

    names = ("정보처리기사", "ORACLE OCP 9i", "HP-UX CSA", "ITIL")
    source = "자격\n" + "\n".join(names) + "\n수행프로젝트\n합성 시스템 운영"
    texts = {(_DOC_ID, 1): source, (_DOC_ID, 2): "자격증\n이미지"}
    prompt = resolve_profile_prompt("profile-extract-v26")
    core_calls = []

    def chat_fn(*, system_prompt, user_prompt, log_context, max_completion_tokens):
        if log_context.get("phase") == "core":
            assert system_prompt == prompt.core_system_prompt
            assert "Do not output the same credential in both e[] and c[]" in system_prompt
            core_calls.append(1)
            return {
                "p": {"n": "합성사용자"},
                "e": [{"sc": name, "r": [{"d": "D1", "p": 1, "q": name}]} for name in names],
                "c": [{"n": name, "r": [{"d": "D1", "p": 1, "q": name}]} for name in names],
                "conf": 0.9,
            }
        assert log_context.get("phase") == "projects"
        return {"pr": [{"n": "합성 시스템 운영",
                        "r": [{"d": "D1", "p": 1, "q": "합성 시스템 운영"}]}]}

    llm = _ScriptedLLM(chat_fn)
    _, _, _, service, _ = _build_service(monkeypatch, llm, partial_recovery=None)
    run_id, person_id = uuid4(), uuid4()
    doc = DocumentSnapshot(
        id=UUID(_DOC_ID), original_filename="synthetic.pptx", extension="pptx",
        mime_type=None, storage_key="synthetic", preview_storage_key=None,
        document_type_code="DOC-OTHER", document_type_name="기타", version_no=1,
        person_id=person_id,
        pages=[PageSnapshot(p, text, None) for (_, p), text in texts.items()],
    )
    service._claim_and_snapshot = MagicMock(return_value=_RunContext(
        run_id=run_id, person_id=person_id, base_profile_version=1,
        prompt_version=prompt.prompt_version, schema_version=prompt.schema_version,
        documents=(doc,), catalog=(), code_catalog_text="",
    ))
    service.repo.list_active_codes.return_value = []
    service.repo.get_profile_revision_snapshot.return_value = {}
    service.source_builder = MagicMock()
    service.source_builder.build.return_value = AnalysisSourceBundle(blocks=[
        DocumentSourceBlock(
            document_id=_DOC_ID, filename=doc.original_filename,
            document_type=doc.document_type_code,
            text="\n".join(f"[PAGE {p}]\n{text}" for (_, p), text in texts.items()),
            page_count=2,
        ),
    ])
    service._persist_reviewing = MagicMock(return_value="REVIEWING")
    service._fail_run = MagicMock(side_effect=AssertionError("unexpected failure"))

    assert service.run_analysis(run_id) == "REVIEWING"
    assert core_calls
    service._fail_run.assert_not_called()
    service._persist_reviewing.assert_called_once()
    result = service._persist_reviewing.call_args.kwargs
    candidate, specs = result["candidate"], result["specs"]
    assert candidate.education == []
    assert {c.certification_name for c in candidate.certifications} == set(names)
    assert len(candidate.certifications) == 4
    assert not any(s.entity_type == "EDUCATION" for s in specs)
    cert_diffs = [s for s in specs if s.entity_type == "CERTIFICATION"]
    assert len(cert_diffs) == 4
    for spec in cert_diffs:
        assert spec.change_type == "NEW"
        assert spec.review_status == "PENDING"
        name = spec.new_value["certification_name"]
        assert name in names
        assert {"document_id": _DOC_ID, "page_no": 1, "quote_text": name} in spec.source_refs
        assert spec.to_persist_dict()["new_value"]["source_refs"] == spec.source_refs
    for cert in candidate.certifications:
        assert any(
            ref.document_id == _DOC_ID and ref.page_no == 1
            and ref.quote_text == cert.certification_name
            for ref in cert.source_refs
        )
    assert result["project_partial"] is None
    service.db.commit.assert_not_called()


@pytest.mark.parametrize(
    "extension,doc_type,native_enabled,expected_partial,expected_native",
    [
        ("docx", "DOC-RESUME", True, True, True),
        ("docx", "DOC-RESUME", False, True, False),
        ("pptx", "DOC-RESUME", True, False, False),
    ],
)
def test_v47b3_v26_docx_feature_gates(
    monkeypatch, extension, doc_type, native_enabled, expected_partial, expected_native,
):
    """Check actual run_analysis eligibility; stop before extraction/IO."""
    from app.modules.analysis.service import AnalysisService, _RunContext
    from app.modules.analysis.source_builder import PromptSource

    service = AnalysisService.__new__(AnalysisService)
    service.settings = _settings(analysis_docx_native_inventory_enabled=native_enabled)
    service.db = MagicMock()
    service.repo = MagicMock()
    run_id, person_id = uuid4(), uuid4()
    doc = SimpleNamespace(id=UUID(_DOC_ID), extension=extension, document_type_code=doc_type)
    service._claim_and_snapshot = MagicMock(return_value=_RunContext(
        run_id=run_id, person_id=person_id, base_profile_version=1,
        prompt_version="profile-extract-v26", schema_version="profile-candidate-v1",
        documents=(doc,), catalog=(), code_catalog_text="",
    ))
    service.source_builder = MagicMock()
    bundle = service.source_builder.build.return_value
    bundle.vlm_transcriptions = []
    bundle.total_vlm_pages = 0
    bundle.build_prompt_source.return_value = PromptSource(
        text="합성 원문", page_texts={(_DOC_ID, 1): "합성 원문"},
        allowed_documents={_DOC_ID: {1}},
    )
    native = SimpleNamespace(rows=[object()])
    service._load_native_docx_authority = MagicMock(return_value=native)
    class StopAfterGate(Exception):
        pass
    service._extract_staged_compact_candidate = MagicMock(side_effect=StopAfterGate)
    service._fail_run = MagicMock(return_value="SYNTHETIC_STOP")
    assert service.run_analysis(run_id) == "SYNTHETIC_STOP"
    assert isinstance(service._fail_run.call_args.args[1], StopAfterGate)
    service._extract_staged_compact_candidate.assert_called_once()
    kwargs = service._extract_staged_compact_candidate.call_args.kwargs
    assert kwargs["prompt"].prompt_version == "profile-extract-v26"
    assert (kwargs["partial_recovery"] is not None) is expected_partial
    assert (kwargs.get("native_docx_authority") is native) is expected_native
    assert service._load_native_docx_authority.call_count == int(expected_native)
    service.db.commit.assert_not_called()
