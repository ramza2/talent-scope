"""Detailed AI profile analysis orchestration."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.ai.prompts.profile_extract import (
    ProfilePromptSpec,
    UnknownProfilePromptVersionError,
    SOURCE_FIRST_V30_PROMPT_VERSION,
    SOURCE_FIRST_V31_PROMPT_VERSION,
    SOURCE_FIRST_V32_PROMPT_VERSION,
    V25_CORE_PIPELINE_PROMPT_VERSIONS,
    V25_PROFILE_PROMPT_VERSION,
    V26_PROFILE_PROMPT_VERSION,
    current_profile_prompt,
    resolve_profile_prompt,
)
from app.ai.prompts import profile_extract_v7 as profile_extract_v7_mod
from app.ai.providers.errors import (
    AIProviderError,
    AIResponseTruncatedError,
    AIResponseValidationError,
)
from app.ai.providers.llm import LLMProvider, OpenAICompatibleLLMProvider
from app.ai.providers.model_capabilities import (
    ModelCapabilities,
    capabilities_route_changed,
    fetch_model_capabilities,
)
from app.ai.providers.token_count import TokenCountResult
from app.ai.providers.vlm import OpenAICompatibleVLMProvider, VLMProvider
from app.ai.schemas.profile_candidate import (
    PROFILE_SCALAR_FIELDS,
    SCHEMA_VERSION as CANDIDATE_SCHEMA_VERSION,
    ProfileCandidateDocument,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AIQueueUnavailableError,
    AnalysisStateConflictError,
    NotFoundError,
    ValidationAppError,
)
from app.db.models.analysis import AnalysisDiffItem, AnalysisRun
from app.modules.analysis.code_catalog import (
    CORE_CATALOG_TYPES,
    PROJECTS_CATALOG_TYPES,
    format_code_catalog,
)
from app.modules.analysis.compact_v8 import (
    apply_normalized_quote_evidence,
    backfill_exact_core_evidence,
    backfill_literal_core_tech_from_source,
    backfill_exact_project_evidence,
    backfill_project_dates_from_root_evidence,
    build_document_alias_view,
    backfill_semantic_core_expertise_evidence,
    backfill_semantic_core_job_evidence,
    clear_education_status_without_literal_evidence,
    drop_core_skills_without_quote_evidence,
    drop_generic_activity_core_skills,
    drop_root_jobs_without_semantic_evidence,
    supplement_semantic_core_expertise_from_source,
    backfill_project_biz_evidence,
    backfill_semantic_project_expertise_evidence,
    backfill_semantic_project_job_evidence,
    count_project_job_code_distribution,
    count_project_jobs_with_quote_evidence,
    drop_project_expertise_without_semantic_evidence,
    drop_project_jobs_without_literal_pm_pl_evidence,
    drop_project_jobs_without_semantic_evidence,
    repair_project_mgt_to_ops_sys,
    repair_project_pm_pl_to_ops_sys,
    normalize_career_document_value,
    expand_compact_core,
    expand_compact_projects,
    is_valid_compact_projects_root,
    project_relation_diagnostic_counts,
    promote_exact_root_catalog_codes,
    merge_core_chunk_candidates,
    merge_project_chunk_candidates,
    repair_whitespace_project_evidence,
    supplement_literal_project_tech_from_source,
    supplement_projects_from_second_pass,
    supplement_root_job_exp_evidence_from_project_relations,
    supplement_semantic_project_relations_from_source,
)
from app.modules.analysis.docx_career_project_table import (
    supplement_docx_career_table_projects,
)
from app.modules.analysis.kosa_project_recall import supplement_kosa_table_projects
from app.modules.analysis.candidate_quality_guards import apply_candidate_quality_guards
from app.modules.analysis.diff_evidence import (
    diff_has_original_evidence,
    is_ungrounded_new_diff,
)
from app.modules.analysis.diff_engine import DiffSpec, build_diffs
from app.modules.analysis.normalize import normalize_candidate
from app.modules.analysis.repository import AnalysisRepository
from app.modules.analysis.native_certification_recovery import (
    guard_native_certification_new_diffs,
    load_native_certifications,
    supplement_native_certifications,
)
from app.modules.analysis.project_partial import ProjectPartialRecovery
from app.modules.analysis.docx_native_project_authority import (
    NativeDocxProjectAuthority,
    bind_native_docx_project_authority,
)
from app.modules.analysis.docx_native_row_relations import (
    MAX_BATCHES, RELATIONS_SYSTEM_PROMPT, RowRelationProtocolError,
    build_relations_user_prompt, plan_relation_batches, serialize_relation_batch,
)
from app.modules.analysis.docx_native_relation_grounding import (
    assemble_row_relations, classify_native_batches,
)
from app.modules.analysis.execution_guard import AnalysisAttemptSuperseded, lock_current_attempt
from app.ai.providers.isolated_trace import IsolatedProviderStop, IsolatedTrace
from app.modules.analysis.token_budget import (
    IsolatedCorePlanError,
    plan_isolated_core_r6,
    recheck_isolated_core_completion,
    PromptChatBudget,
    compute_prompt_chat_budget,
    pack_phase_source_chunks,
    plan_core_length_risk_presplit,
    plan_phase_source_chunks,
    plan_project_source_chunks,
    plan_project_recall_page_chunks,
    split_block_by_pages,
    split_document_blocks,
    split_page_block_text,
    token_count_route_changed,
    verified_kosa_core_output_ratio,
)
from app.modules.analysis.schemas import (
    AnalysisDetail,
    AnalysisListItem,
    BulkDiffRequest,
    ConfirmAnalysisResponseData,
    CreateAnalysisRequest,
    CreateAnalysisResponseData,
    DiffCounts,
    DiffDecisionRequest,
    DiffItemResponse,
    DocumentBrief,
    EmploymentDiffRefreshResultData,
    EvidenceLite,
    GuardRefreshEntityCounts,
    GuardRefreshResultData,
    PageMeta,
    PersonBrief,
    RootEvidenceRecoverResultData,
)
from app.modules.analysis.source_builder import (
    AnalysisSourceBuilder,
    DocumentSnapshot,
    PageSnapshot,
    VLMPageTranscription,
)
from app.modules.search.document_chunk_sync import DocumentChunkSyncService
from app.storage.base import ObjectStorage
from app.storage.s3 import get_object_storage

logger = logging.getLogger(__name__)

_CODE_ENTITY_EXPECTED_TYPE: dict[str, str] = {
    "JOB": "JOB",
    "TECH": "TECH",
    "EXP": "EXP",
}
_PROJECT_CODE_FIELD_EXPECTED_TYPE: dict[str, str] = {
    "jobs": "JOB",
    "skills": "TECH",
    "expertise": "EXP",
    "business_domains": "BIZ",
    "customer_types": "CUSTOMER_TYPE",
}

# Candidate quality guard (empty / sparse LLM output).
# Sparse applies only to rich profile-like document types with enough source text,
# so CERT / short docs that legitimately yield 0–1 items are not retried as sparse.
_SPARSE_MIN_SOURCE_CHARS = 500
_SPARSE_MAX_QUALITY_SCORE = 1
_RICH_PROFILE_DOC_TYPES = frozenset({
    "DOC-PROFILE",
    "DOC-RESUME",
    "DOC-CAREER",
    "DOC-KOSA",
})


class InsufficientCandidateError(Exception):
    """LLM returned empty/sparse candidate after the allowed retry."""

    USER_MESSAGE = (
        "AI 분석 결과에서 유효한 프로필 정보를 충분히 추출하지 못했습니다. "
        "다시 분석해 주세요."
    )


class ProjectPromptOverBudgetError(AIProviderError):
    """PROJECT prompt exceeds verified token budget (eligible for adaptive split)."""


class CorePromptOverBudgetError(AIProviderError):
    """CORE prompt exceeds verified token budget (eligible for adaptive split)."""


_RAW_TOP_LEVEL_KEYS_LOG_LIMIT = 30


def raw_candidate_top_level_keys(
    raw: dict[str, Any], *, limit: int = _RAW_TOP_LEVEL_KEYS_LOG_LIMIT
) -> list[str]:
    """Return sorted top-level key names only (never values) for diagnostic logs."""
    keys = sorted(str(key) for key in raw.keys())
    if limit < 0:
        return keys
    return keys[:limit]


def _profile_scalar_filled(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def candidate_quality_score(candidate: ProfileCandidateDocument) -> int:
    """Count substantive profile items (scalars + list entities).

    ``summary`` / ``analysis`` metadata alone do not contribute.
    """
    score = 0
    for field in PROFILE_SCALAR_FIELDS:
        if _profile_scalar_filled(getattr(candidate.profile, field, None)):
            score += 1
    score += len(candidate.jobs)
    score += len(candidate.skills)
    score += len(candidate.expertise)
    score += len(candidate.employment_history)
    score += len(candidate.education)
    score += len(candidate.certifications)
    score += len(candidate.projects)
    return score


def core_structured_entity_count(candidate: ProfileCandidateDocument) -> int:
    """Count CORE list entities only (excludes profile scalars/summary/projects)."""
    return (
        len(candidate.jobs)
        + len(candidate.skills)
        + len(candidate.expertise)
        + len(candidate.employment_history)
        + len(candidate.education)
        + len(candidate.certifications)
    )


def candidate_is_empty(candidate: ProfileCandidateDocument) -> bool:
    return candidate_quality_score(candidate) == 0


def _documents_are_rich_profile_type(documents: tuple[DocumentSnapshot, ...] | list[DocumentSnapshot]) -> bool:
    return any(
        (doc.document_type_code or "").strip().upper() in _RICH_PROFILE_DOC_TYPES
        for doc in documents
    )


def candidate_is_sparse(
    candidate: ProfileCandidateDocument,
    *,
    documents: tuple[DocumentSnapshot, ...] | list[DocumentSnapshot],
    source_char_count: int,
) -> bool:
    """True when a rich PROFILE/RESUME/CAREER/KOSA source yields almost no items."""
    if source_char_count < _SPARSE_MIN_SOURCE_CHARS:
        return False
    if not _documents_are_rich_profile_type(documents):
        return False
    return candidate_quality_score(candidate) <= _SPARSE_MAX_QUALITY_SCORE


def candidate_needs_llm_retry(
    candidate: ProfileCandidateDocument,
    *,
    documents: tuple[DocumentSnapshot, ...] | list[DocumentSnapshot],
    source_char_count: int,
) -> bool:
    if candidate_is_empty(candidate):
        return True
    return candidate_is_sparse(
        candidate, documents=documents, source_char_count=source_char_count
    )


def _extract_candidate_code(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if not isinstance(value, dict):
        return None
    for key in (
        "code",
        "job_code",
        "tech_code",
        "exp_code",
        "biz_code",
        "customer_type_code",
    ):
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def _code_mapping_expected_type(diff: AnalysisDiffItem) -> str | None:
    expected = _CODE_ENTITY_EXPECTED_TYPE.get(diff.entity_type)
    if expected is not None:
        return expected
    if diff.entity_type == "PROJECT" and diff.field_name:
        return _PROJECT_CODE_FIELD_EXPECTED_TYPE.get(diff.field_name)
    return None



@dataclass(frozen=True)
class _RunContext:
    run_id: UUID
    person_id: UUID
    base_profile_version: int | None
    prompt_version: str | None
    schema_version: str | None
    documents: tuple[DocumentSnapshot, ...]
    catalog: tuple[tuple[str, str, bool], ...]  # code, type, active
    code_catalog_text: str
    started_at: datetime | None = None


class AnalysisService:
    def __init__(
        self,
        db: Session,
        *,
        storage: ObjectStorage | None = None,
        settings: Settings | None = None,
        llm: LLMProvider | None = None,
        vlm: VLMProvider | None = None,
        isolated_trace: IsolatedTrace | None = None,
    ) -> None:
        self.isolated_trace = isolated_trace
        self.db = db
        self.settings = settings or get_settings()
        if isolated_trace is not None and (
            self.settings.app_env != "test" or self.settings.embedding_enabled is not False
        ):
            raise ValueError("ISOLATED_SETTINGS_REQUIRED")
        self.storage = storage or get_object_storage()
        self.repo = AnalysisRepository(db)
        self.llm = llm or OpenAICompatibleLLMProvider(self.settings)
        self.vlm = vlm or OpenAICompatibleVLMProvider(self.settings)
        self.source_builder = AnalysisSourceBuilder(
            self.storage, settings=self.settings, vlm=self.vlm,
            **({"isolated_trace": isolated_trace} if isolated_trace is not None else {}),
        )

    # ------------------------------------------------------------------ create

    def _selected_profile_prompt(
        self,
        *,
        source_first_v30: bool = False,
        source_first_v31: bool = False,
        source_first_v32: bool = False,
    ) -> ProfilePromptSpec:
        selected = sum(
            1
            for flag in (source_first_v30, source_first_v31, source_first_v32)
            if flag
        )
        if selected > 1:
            raise ValidationAppError(
                "source_first_v30/v31/v32는 동시에 사용할 수 없습니다."
            )
        if source_first_v32:
            return resolve_profile_prompt(SOURCE_FIRST_V32_PROMPT_VERSION)
        if source_first_v31:
            return resolve_profile_prompt(SOURCE_FIRST_V31_PROMPT_VERSION)
        if source_first_v30 or self.settings.analysis_source_first_v30_enabled:
            return resolve_profile_prompt(SOURCE_FIRST_V30_PROMPT_VERSION)
        return current_profile_prompt()

    def create_analysis(
        self, payload: CreateAnalysisRequest, actor_user_id: UUID | None
    ) -> CreateAnalysisResponseData:
        if payload.analysis_type != "PROFILE":
            raise ValidationAppError("analysis_type은 PROFILE만 지원합니다.")

        person = self.repo.get_person(payload.person_id, for_update=True)
        if person is None or person.deleted_at is not None or person.status == "DELETED":
            raise NotFoundError("인력을 찾을 수 없습니다.")

        # Manual create is blocked by DEFERRED as well as QUEUED/PROCESSING.
        # Guard runs after person FOR UPDATE so concurrent creates serialize.
        blocking = self.repo.get_manual_create_blocking_run(payload.person_id)
        if blocking is not None:
            raise AnalysisStateConflictError(
                "이미 진행 중이거나 대기 중인 AI 분석이 있습니다. "
                "완료 후 다시 시도해 주세요."
            )

        profile = self.repo.get_profile(payload.person_id, for_update=True)
        if profile is None:
            raise NotFoundError("인력 프로필을 찾을 수 없습니다.")

        docs = self.repo.list_documents_by_ids(payload.document_ids)
        if len(docs) != len(payload.document_ids):
            raise NotFoundError("일부 문서를 찾을 수 없습니다.")

        for document, group, _name in docs:
            if group.person_id != payload.person_id:
                raise ValidationAppError(
                    "선택한 문서가 해당 인력에 속하지 않습니다."
                )
            if document.processing_status != "READY":
                raise ValidationAppError(
                    f"문서가 READY 상태가 아닙니다: {document.original_filename}"
                )

        prompt = self._selected_profile_prompt(
            source_first_v30=payload.source_first_v30,
            source_first_v31=payload.source_first_v31,
            source_first_v32=payload.source_first_v32,
        )
        run = self.repo.create_run(
            person_id=payload.person_id,
            base_profile_version=profile.profile_version,
            llm_model=self.settings.llm_model,
            vlm_model=self.settings.vlm_model,
            prompt_version=prompt.prompt_version,
            schema_version=prompt.schema_version,
        )
        self.repo.add_run_documents(run.id, payload.document_ids)
        self.repo.add_audit(
            action_type="ANALYSIS_CREATE",
            actor_user_id=actor_user_id,
            target_id=run.id,
            after={
                "status": "QUEUED",
                "person_id": str(payload.person_id),
                "document_ids": [str(i) for i in payload.document_ids],
                "base_profile_version": profile.profile_version,
                "prompt_version": prompt.prompt_version,
                "source_first_v30_opt_in": payload.source_first_v30,
                "source_first_v31_opt_in": payload.source_first_v31,
                "source_first_v32_opt_in": payload.source_first_v32,
            },
        )
        self.db.commit()

        from app.tasks.analysis_tasks import enqueue_profile_analysis

        try:
            enqueue_profile_analysis(run.id, actor_user_id)
        except Exception:
            logger.exception("analysis enqueue failed run_id=%s", run.id)
            run = self.repo.get_run(run.id, for_update=True)
            if run is not None and run.status == "QUEUED":
                self.repo.mark_failed(run, "AI queue unavailable")
                self.repo.add_audit(
                    action_type="ANALYSIS_ENQUEUE_FAILED",
                    actor_user_id=actor_user_id,
                    target_id=run.id,
                    after={"status": "FAILED"},
                )
                self.db.commit()
            raise AIQueueUnavailableError(
                "분석 작업을 큐에 등록할 수 없습니다. 잠시 후 다시 시도해 주세요."
            )

        return CreateAnalysisResponseData(analysis_id=run.id, status="QUEUED")

    def create_analysis_for_ready_documents(
        self,
        batch_document_ids: Sequence[UUID],
        *,
        new_document_ids: Sequence[UUID] | None = None,
    ) -> CreateAnalysisResponseData | None:
        """Auto-start one PROFILE analysis when an upload batch is fully READY.

        - Requires every batch document to exist, share one person, and be READY.
        - Skips when ``new_document_ids`` is provided and empty / disjoint (all-reused).
        - After person FOR UPDATE, skips when any historical run already covers
          the full batch (status-independent, including DEFERRED/FAILED).
        - When another QUEUED/PROCESSING run exists, creates a DEFERRED run
          (visible in UI) and schedules bounded promotion retries by run id.
        - Returns None when skipped for non-conflict reasons.
        """
        batch = list(dict.fromkeys(batch_document_ids))
        if not batch:
            return None

        if new_document_ids is not None:
            new_set = set(new_document_ids)
            if not new_set.intersection(batch):
                logger.info(
                    "auto analysis skipped batch=%s reason=no_new_documents",
                    [str(i) for i in batch],
                )
                return None

        docs = self.repo.list_documents_by_ids(batch)
        if len(docs) != len(batch):
            logger.info(
                "auto analysis skipped batch=%s reason=document_unavailable",
                [str(i) for i in batch],
            )
            return None

        person_ids = {group.person_id for _document, group, _name in docs}
        if len(person_ids) != 1:
            logger.info(
                "auto analysis skipped batch=%s reason=person_mismatch",
                [str(i) for i in batch],
            )
            return None
        person_id = next(iter(person_ids))

        for document, _group, _name in docs:
            if document.processing_status != "READY":
                logger.info(
                    "auto analysis skipped batch=%s reason=not_all_ready "
                    "document_id=%s status=%s",
                    [str(i) for i in batch],
                    document.id,
                    document.processing_status,
                )
                return None

        person = self.repo.get_person(person_id, for_update=True)
        if person is None or person.deleted_at is not None or person.status == "DELETED":
            logger.info(
                "auto analysis skipped batch=%s reason=person_unavailable",
                [str(i) for i in batch],
            )
            return None

        # Historical idempotency under person lock (covers DEFERRED/FAILED/…).
        if self.repo.has_run_covering_document_batch(person_id, batch):
            logger.info(
                "auto analysis skipped batch=%s reason=batch_run_exists",
                [str(i) for i in batch],
            )
            return None

        actor_user_id = docs[0][0].uploaded_by
        # Executable active only — DEFERRED waits do not block another DEFERRED.
        if self.repo.get_active_run_for_person(person_id) is not None:
            return self._create_deferred_analysis(
                person_id=person_id,
                document_ids=batch,
                actor_user_id=actor_user_id,
            )

        payload = CreateAnalysisRequest(
            person_id=person_id,
            document_ids=batch,
            analysis_type="PROFILE",
        )
        # Under person lock there is no QUEUED/PROCESSING; create as QUEUED.
        # Manual DEFERRED block is irrelevant for this auto path (no DEFERRED
        # covering batch after historical check).
        profile = self.repo.get_profile(person_id, for_update=True)
        if profile is None:
            logger.info(
                "auto analysis skipped batch=%s reason=profile_unavailable",
                [str(i) for i in batch],
            )
            return None
        prompt = self._selected_profile_prompt()
        run = self.repo.create_run(
            person_id=person_id,
            base_profile_version=profile.profile_version,
            llm_model=self.settings.llm_model,
            vlm_model=self.settings.vlm_model,
            prompt_version=prompt.prompt_version,
            schema_version=prompt.schema_version,
            status="QUEUED",
        )
        self.repo.add_run_documents(run.id, batch)
        self.repo.add_audit(
            action_type="ANALYSIS_CREATE",
            actor_user_id=actor_user_id,
            target_id=run.id,
            after={
                "status": "QUEUED",
                "person_id": str(person_id),
                "document_ids": [str(i) for i in batch],
                "base_profile_version": profile.profile_version,
            },
        )
        self.db.commit()

        from app.tasks.analysis_tasks import enqueue_profile_analysis

        try:
            enqueue_profile_analysis(run.id, actor_user_id)
        except Exception:
            logger.exception("analysis enqueue failed run_id=%s", run.id)
            run = self.repo.get_run(run.id, for_update=True)
            if run is not None and run.status == "QUEUED":
                self.repo.mark_failed(run, "AI queue unavailable")
                self.repo.add_audit(
                    action_type="ANALYSIS_ENQUEUE_FAILED",
                    actor_user_id=actor_user_id,
                    target_id=run.id,
                    after={"status": "FAILED"},
                )
                self.db.commit()
            raise AIQueueUnavailableError(
                "분석 작업을 큐에 등록할 수 없습니다. 잠시 후 다시 시도해 주세요."
            )

        logger.info(
            "auto analysis started batch=%s analysis_run_id=%s",
            [str(i) for i in batch],
            run.id,
        )
        return CreateAnalysisResponseData(analysis_id=run.id, status="QUEUED")

    def _create_deferred_analysis(
        self,
        *,
        person_id: UUID,
        document_ids: list[UUID],
        actor_user_id: UUID | None,
    ) -> CreateAnalysisResponseData:
        """Create a DEFERRED AnalysisRun and schedule promotion retries."""
        profile = self.repo.get_profile(person_id, for_update=True)
        if profile is None:
            raise NotFoundError("인력 프로필을 찾을 수 없습니다.")

        prompt = self._selected_profile_prompt()
        run = self.repo.create_run(
            person_id=person_id,
            base_profile_version=profile.profile_version,
            llm_model=self.settings.llm_model,
            vlm_model=self.settings.vlm_model,
            prompt_version=prompt.prompt_version,
            schema_version=prompt.schema_version,
            status="DEFERRED",
        )
        self.repo.add_run_documents(run.id, document_ids)
        self.repo.add_audit(
            action_type="ANALYSIS_CREATE",
            actor_user_id=actor_user_id,
            target_id=run.id,
            after={
                "status": "DEFERRED",
                "person_id": str(person_id),
                "document_ids": [str(i) for i in document_ids],
                "base_profile_version": profile.profile_version,
            },
            metadata={"reason": "ACTIVE_RUN_CONFLICT"},
        )
        self.db.commit()

        from app.tasks.analysis_tasks import enqueue_deferred_auto_profile_analysis

        try:
            enqueue_deferred_auto_profile_analysis(run.id, attempt=1)
        except Exception:
            logger.exception(
                "deferred analysis schedule failed analysis_run_id=%s",
                run.id,
            )
            run = self.repo.get_run(run.id, for_update=True)
            if run is not None and run.status == "DEFERRED":
                self.repo.mark_failed(run, "AI queue unavailable")
                self.repo.add_audit(
                    action_type="ANALYSIS_ENQUEUE_FAILED",
                    actor_user_id=actor_user_id,
                    target_id=run.id,
                    after={"status": "FAILED"},
                    metadata={
                        "reason": "DEFERRED_QUEUE_UNAVAILABLE",
                        "person_id": str(person_id),
                        "document_ids": [str(i) for i in document_ids],
                    },
                )
                self.db.commit()
                logger.info(
                    "auto analysis deferred enqueue failed analysis_run_id=%s "
                    "person_id=%s",
                    run.id,
                    person_id,
                )
                return CreateAnalysisResponseData(
                    analysis_id=run.id, status="FAILED"
                )

        logger.info(
            "auto analysis deferred analysis_run_id=%s person_id=%s docs=%s",
            run.id,
            person_id,
            [str(i) for i in document_ids],
        )
        return CreateAnalysisResponseData(analysis_id=run.id, status="DEFERRED")

    def promote_deferred_analysis(
        self,
        analysis_run_id: UUID,
        *,
        attempt: int = 1,
        actor_user_id: UUID | None = None,
    ) -> str:
        """Promote a DEFERRED run to QUEUED when no executable active run exists.

        Lock order: person FOR UPDATE, then the DEFERRED run (avoids deadlock
        with create/delete which lock person first).

        Returns a status string: QUEUED / DEFERRED / FAILED / SKIPPED / …
        """
        from app.tasks.analysis_tasks import (
            AUTO_ANALYSIS_DEFER_COUNTDOWN_SECONDS,
            AUTO_ANALYSIS_DEFER_MAX_ATTEMPTS,
            enqueue_deferred_auto_profile_analysis,
            enqueue_profile_analysis,
        )

        peek = self.repo.get_run(analysis_run_id)
        if peek is None:
            return "NOT_FOUND"
        if peek.status != "DEFERRED":
            # CANCELLED / QUEUED / FAILED / … — do not resume.
            return peek.status

        person = self.repo.get_person(peek.person_id, for_update=True)
        if person is None or person.deleted_at is not None or person.status == "DELETED":
            self.db.rollback()
            return "SKIPPED"

        run = self.repo.get_run(analysis_run_id, for_update=True)
        if run is None:
            self.db.rollback()
            return "NOT_FOUND"
        if run.status != "DEFERRED":
            status = run.status
            self.db.rollback()
            return status

        # Only QUEUED/PROCESSING block promotion; other DEFERRED runs do not.
        active = self.repo.get_active_run_for_person(run.person_id)
        if active is not None and active.id != run.id:
            if int(attempt) >= AUTO_ANALYSIS_DEFER_MAX_ATTEMPTS:
                message = (
                    "자동분석 대기 재시도 한도를 초과했습니다. "
                    "분석 상세에서 재시도할 수 있습니다."
                )
                self.repo.mark_failed(run, message)
                self.repo.add_audit(
                    action_type="ANALYSIS_FAILED",
                    actor_user_id=actor_user_id,
                    target_id=run.id,
                    after={"status": "FAILED", "error": message},
                    metadata={
                        "reason": "DEFER_EXHAUSTED",
                        "attempt": int(attempt),
                    },
                )
                self.db.commit()
                return "FAILED"

            self.db.commit()
            run_id = run.id
            next_attempt = int(attempt) + 1
            try:
                enqueue_deferred_auto_profile_analysis(
                    run_id,
                    attempt=next_attempt,
                )
            except Exception:
                logger.exception(
                    "deferred re-schedule failed analysis_run_id=%s attempt=%s",
                    run_id,
                    attempt,
                )
                # Session uses expire_on_commit=False; force a fresh read so a
                # concurrent CANCELLED/QUEUED transition is not overwritten.
                self.db.expire_all()
                run = self.repo.get_run(run_id, for_update=True)
                if run is not None and run.status == "DEFERRED":
                    self.repo.mark_failed(run, "AI queue unavailable")
                    self.repo.add_audit(
                        action_type="ANALYSIS_ENQUEUE_FAILED",
                        actor_user_id=actor_user_id,
                        target_id=run.id,
                        after={"status": "FAILED"},
                        metadata={
                            "reason": "DEFERRED_RESCHEDULE_UNAVAILABLE",
                            "attempt": int(attempt),
                        },
                    )
                    self.db.commit()
                    return "FAILED"
                if run is not None:
                    return run.status
                return "NOT_FOUND"
            logger.info(
                "deferred analysis still blocked analysis_run_id=%s attempt=%s "
                "countdown=%s",
                run.id,
                attempt,
                AUTO_ANALYSIS_DEFER_COUNTDOWN_SECONDS,
            )
            return "DEFERRED"

        before = {"status": run.status}
        self.repo.mark_queued(run)
        self.repo.add_audit(
            action_type="ANALYSIS_CREATE",
            actor_user_id=actor_user_id,
            target_id=run.id,
            before=before,
            after={"status": "QUEUED"},
            metadata={"reason": "DEFERRED_PROMOTED", "attempt": int(attempt)},
        )
        self.db.commit()

        try:
            enqueue_profile_analysis(run.id, actor_user_id)
        except Exception:
            logger.exception(
                "deferred promote enqueue failed analysis_run_id=%s", run.id
            )
            run = self.repo.get_run(run.id, for_update=True)
            if run is not None and run.status == "QUEUED":
                self.repo.mark_failed(run, "AI queue unavailable")
                self.repo.add_audit(
                    action_type="ANALYSIS_ENQUEUE_FAILED",
                    actor_user_id=actor_user_id,
                    target_id=run.id,
                    after={"status": "FAILED"},
                )
                self.db.commit()
            return "FAILED"

        logger.info(
            "deferred analysis promoted analysis_run_id=%s attempt=%s",
            run.id,
            attempt,
        )
        return "QUEUED"

    def create_analysis_for_ready_document(
        self, document_id: UUID
    ) -> CreateAnalysisResponseData | None:
        """Compatibility wrapper: single-document auto batch."""
        return self.create_analysis_for_ready_documents(
            [document_id],
            new_document_ids=[document_id],
        )

    # -------------------------------------------------------------------- run

    def run_analysis(
        self,
        run_id: UUID,
        *,
        llm: LLMProvider | None = None,
        vlm: VLMProvider | None = None,
        actor_user_id: UUID | None = None,
    ) -> str:
        """Execute a QUEUED analysis run. Returns final status string."""
        if llm is not None:
            self.llm = llm
        if vlm is not None:
            self.vlm = vlm
            self.source_builder = AnalysisSourceBuilder(
                self.storage, settings=self.settings, vlm=self.vlm,
                **({"isolated_trace": self.isolated_trace}
                   if getattr(self, "isolated_trace", None) is not None else {}),
            )

        claimed = self._claim_and_snapshot(run_id)
        if isinstance(claimed, str):
            return claimed

        try:
            if not claimed.documents:
                raise AIProviderError("no documents for analysis")

            try:
                prompt = resolve_profile_prompt(claimed.prompt_version)
            except UnknownProfilePromptVersionError as exc:
                raise AIProviderError(str(exc)) from exc

            bundle = self.source_builder.build(
                list(claimed.documents),
                log_context={"analysis_run_id": str(run_id)},
            )
            source_trace = getattr(self, "isolated_trace", None)
            if source_trace is not None and source_trace.closed:
                raise IsolatedProviderStop("PROVIDER_CLOSED")
            # Persist successful VLM page text before LLM so retries/search can
            # reuse it even when the analysis later fails.
            if bundle.vlm_transcriptions:
                self._persist_vlm_transcriptions(
                    bundle.vlm_transcriptions,
                    analysis_run_id=run_id,
                    expected_started_at=claimed.started_at,
                )
            prompt_source = bundle.build_prompt_source(
                int(self.settings.analysis_max_total_text_chars)
            )
            blocks = prompt_source.text
            if not blocks.strip():
                raise AIProviderError("no usable text for profile analysis")

            catalog_map = {
                code: (code_type, active)
                for code, code_type, active in claimed.catalog
            }
            source_char_count = len(blocks.strip())
            base_log = {
                "analysis_run_id": str(run_id),
                "document_count": len(claimed.documents),
                "vlm_pages": bundle.total_vlm_pages,
                "prompt_version": prompt.prompt_version,
                "source_char_count": source_char_count,
            }
            source_first_fallback: str | None = None
            # V42-B intentionally covers only the reproduced V25 single-DOCX
            # page-recall case. Other protocols and multi-document runs retain
            # their existing failure behavior.
            partial_recovery = (
                ProjectPartialRecovery()
                if (
                    claimed.prompt_version in V25_CORE_PIPELINE_PROMPT_VERSIONS
                    and len(claimed.documents) == 1
                    and (claimed.documents[0].extension or "").lower().lstrip(".") == "docx"
                    and _documents_are_rich_profile_type(claimed.documents)
                )
                else None
            )

            native_docx_authority: NativeDocxProjectAuthority | None = None
            if (
                getattr(self.settings, "analysis_docx_native_inventory_enabled", False)
                and claimed.prompt_version in V25_CORE_PIPELINE_PROMPT_VERSIONS
                and len(claimed.documents) == 1
                and (claimed.documents[0].extension or "").lower().lstrip(".") == "docx"
                and (claimed.documents[0].document_type_code or "").upper()
                in {"DOC-CAREER", "DOC-RESUME"}
            ):
                native_docx_authority = self._load_native_docx_authority(
                    claimed.documents[0], prompt_source.page_texts
                )
                logger.info(
                    "analysis docx native inventory run_id=%s active=%s rows=%s",
                    run_id,
                    native_docx_authority is not None,
                    len(native_docx_authority.rows) if native_docx_authority else 0,
                )

            def _load_base_snapshot() -> dict[str, Any] | None:
                if claimed.base_profile_version is None:
                    raise AIProviderError("missing base_profile_version")
                snap = self.repo.get_profile_revision_snapshot(
                    claimed.person_id, claimed.base_profile_version
                )
                if snap is None:
                    run = lock_current_attempt(self.db, run_id, claimed.started_at)
                    self.repo.mark_failed(
                        run,
                        f"base profile revision {claimed.base_profile_version} not found",
                    )
                    self.repo.add_audit(
                        action_type="ANALYSIS_FAILED",
                        actor_user_id=actor_user_id,
                        target_id=run_id,
                        after={"status": "FAILED", "reason": "missing_revision"},
                    )
                    self.db.commit()
                return snap

            if claimed.prompt_version in {
                SOURCE_FIRST_V31_PROMPT_VERSION,
                SOURCE_FIRST_V32_PROMPT_VERSION,
            }:
                # V31/V32 need the confirmed snapshot before native assembly / guards.
                base_snap = _load_base_snapshot()
                if base_snap is None:
                    return "FAILED"
                base_profile = (
                    base_snap.get("profile") if isinstance(base_snap, dict) else None
                )
                confirmed_name = (
                    base_profile.get("name") if isinstance(base_profile, dict) else None
                )
                document_type_by_id = {
                    str(doc.id): str(doc.document_type_code).strip()
                    for doc in claimed.documents
                    if getattr(doc, "document_type_code", None)
                }
                candidate, specs, source_first_fallback = (
                    self._run_source_first_v31_native_first(
                        prompt=prompt,
                        claimed=claimed,
                        blocks=blocks,
                        catalog_map=catalog_map,
                        prompt_source=prompt_source,
                        source_char_count=source_char_count,
                        base_log=base_log,
                        vlm_pages=bundle.total_vlm_pages,
                        base_snap=base_snap,
                        confirmed_name=confirmed_name,
                        document_type_by_id=document_type_by_id,
                    )
                )
            else:
                # Keep the original v25/v30 order: extract first, then snapshot.
                if prompt.extraction_mode == "staged":
                    if prompt.compact_protocol:
                        candidate = self._extract_staged_compact_candidate(
                            prompt=prompt,
                            document_blocks=blocks,
                            catalog_map=catalog_map,
                            allowed_documents=prompt_source.allowed_documents,
                            page_texts=prompt_source.page_texts,
                            documents=claimed.documents,
                            source_char_count=source_char_count,
                            base_log=base_log,
                            vlm_pages=bundle.total_vlm_pages,
                            partial_recovery=partial_recovery,
                            **({"native_docx_authority": native_docx_authority}
                               if native_docx_authority is not None else {}),
                        )
                    else:
                        candidate = self._extract_staged_candidate(
                            prompt=prompt,
                            code_catalog_text=claimed.code_catalog_text,
                            document_blocks=blocks,
                            catalog_map=catalog_map,
                            allowed_documents=prompt_source.allowed_documents,
                            page_texts=prompt_source.page_texts,
                            documents=claimed.documents,
                            source_char_count=source_char_count,
                            base_log=base_log,
                            vlm_pages=bundle.total_vlm_pages,
                        )
                else:
                    candidate = self._extract_single_candidate(
                        prompt=prompt,
                        code_catalog_text=claimed.code_catalog_text,
                        document_blocks=blocks,
                        catalog_map=catalog_map,
                        allowed_documents=prompt_source.allowed_documents,
                        page_texts=prompt_source.page_texts,
                        documents=claimed.documents,
                        source_char_count=source_char_count,
                        base_log=base_log,
                        vlm_pages=bundle.total_vlm_pages,
                    )

                base_snap = _load_base_snapshot()
                if base_snap is None:
                    return "FAILED"

                # Post-merge quality guard for staged and single-pass extraction.
                # Confirmed name is read-only and helps identify header-only projects
                # even when CORE omitted the person's name.
                base_profile = (
                    base_snap.get("profile") if isinstance(base_snap, dict) else None
                )
                confirmed_name = (
                    base_profile.get("name") if isinstance(base_profile, dict) else None
                )
                document_type_by_id = {
                    str(doc.id): str(doc.document_type_code).strip()
                    for doc in claimed.documents
                    if getattr(doc, "document_type_code", None)
                }
                original_candidate = candidate
                candidate = apply_candidate_quality_guards(
                    candidate,
                    confirmed_person_name=confirmed_name,
                    page_texts=prompt_source.page_texts,
                    document_type_by_id=document_type_by_id,
                    strict_section_authority=prompt.guard_core_section_authority,
                )
                logger.info(
                    "analysis candidate field guards run_id=%s "
                    "email_cleared=%s employment_type_cleared=%s projects_dropped=%s "
                    "employment_dropped=%s education_dropped=%s "
                    "certifications_dropped=%s employment_end_review=%s",
                    run_id,
                    original_candidate.profile.email is not None
                    and candidate.profile.email is None,
                    original_candidate.profile.employment_type is not None
                    and candidate.profile.employment_type is None,
                    len(original_candidate.projects) - len(candidate.projects),
                    len(original_candidate.employment_history)
                    - len(candidate.employment_history),
                    len(original_candidate.education) - len(candidate.education),
                    len(original_candidate.certifications) - len(candidate.certifications),
                    sum(
                        1
                        for row in candidate.employment_history
                        if row.end_date and " / " in row.end_date
                    ),
                )
                if partial_recovery is not None and partial_recovery.partial:
                    if (
                        not partial_recovery.has_evidenced_project(candidate)
                        or candidate_needs_llm_retry(
                            candidate,
                            documents=claimed.documents,
                            source_char_count=source_char_count,
                        )
                        or core_structured_entity_count(candidate) <= 1
                    ):
                        raise InsufficientCandidateError()
                if native_docx_authority is not None:
                    # No silently incomplete native result after final guards.
                    if not native_docx_authority.preserves_roots(candidate):
                        raise InsufficientCandidateError()
                    if candidate_needs_llm_retry(
                        candidate, documents=claimed.documents,
                        source_char_count=source_char_count,
                    ):
                        raise InsufficientCandidateError()
                native_cert_indexes: frozenset[int] = frozenset()
                native_certifications = ()
                # v26 single-PPTX only. Historical prompts and multi-document
                # identity/renewal ambiguity retain their existing behavior.
                if (
                    claimed.prompt_version == V26_PROFILE_PROMPT_VERSION
                    and len(claimed.documents) == 1
                    and (claimed.documents[0].extension or "").lower().strip() == "pptx"
                ):
                    native_certifications = load_native_certifications(
                        self.storage,
                        claimed.documents[0],
                        page_texts=prompt_source.page_texts,
                        max_quote_chars=int(self.settings.analysis_max_quote_chars),
                    )
                    before_count = len(candidate.certifications)
                    candidate, native_cert_indexes = supplement_native_certifications(
                        candidate,
                        native_certifications,
                        max_source_refs=int(self.settings.analysis_max_source_refs),
                        page_texts={
                            (str(claimed.documents[0].id), page.page_no): page.extracted_text or ""
                            for page in claimed.documents[0].pages
                        },
                    )
                    logger.info(
                        "analysis native pptx certifications run_id=%s "
                        "native_rows=%s supported=%s before=%s after=%s net_delta=%s",
                        run_id, len(native_certifications), len(native_cert_indexes),
                        before_count, len(candidate.certifications),
                        len(candidate.certifications) - before_count,
                    )
                specs = build_diffs(candidate, base_snap)
                if native_certifications:
                    guard_native_certification_new_diffs(
                        specs, candidate, native_cert_indexes, base_snap,
                        native=native_certifications,
                    )
                if native_docx_authority is not None:
                    review_paths = {
                        f"projects[{i}]" for i in native_docx_authority.review_indexes()
                    }
                    for spec in specs:
                        if (
                            spec.entity_type == "PROJECT"
                            and spec.candidate_path in review_paths
                            and spec.change_type == "NEW"
                            and spec.field_name is None
                        ):
                            spec.change_type = "REVIEW"
                if claimed.prompt_version == SOURCE_FIRST_V30_PROMPT_VERSION:
                    # Reuse v25 candidate for PROFILE/EMPLOYMENT/etc. Native PDF
                    # replaces PROJECT only if all source checks pass.
                    try:
                        from app.modules.analysis.source_first_v30_runtime import (
                            assemble_live_source_first,
                        )

                        native = assemble_live_source_first(
                            source_builder=self.source_builder,
                            documents=claimed.documents,
                            original_candidate=candidate,
                            confirmed_snapshot=base_snap,
                            page_texts=prompt_source.page_texts,
                        )
                        logger.info(
                            "analysis source-first v30 applied run_id=%s "
                            "native_rows=%s source_projects=%s",
                            run_id,
                            native.diagnostics["native_pdf_input_rows"],
                            native.diagnostics["candidate_project_count"],
                        )
                        # Swap only after every v30 step succeeded; fallback must
                        # never persist a partial Source-First candidate.
                        candidate, specs = native.candidate, native.specs
                    except Exception as exc:
                        # Preserve the entire validated v25 candidate and Diff.
                        # Do not log private source text or candidate field values.
                        source_first_fallback = type(exc).__name__
                        logger.warning(
                            "analysis source-first v30 fallback to v25 "
                            "run_id=%s failure_class=%s",
                            run_id, source_first_fallback,
                        )

            return self._persist_reviewing(
                run_id,
                candidate=candidate,
                specs=specs,
                actor_user_id=actor_user_id,
                source_first_fallback=source_first_fallback,
                expected_started_at=claimed.started_at,
                project_partial=(
                    partial_recovery.metadata() if partial_recovery is not None else None
                ),
                **({"native_docx_metadata": native_docx_authority.metadata()}
                   if native_docx_authority is not None else {}),
            )
        except AnalysisAttemptSuperseded as exc:
            self.db.rollback()
            logger.info("analysis superseded run_id=%s status=%s", run_id, exc.status)
            return exc.status
        except Exception as exc:
            logger.exception("analysis failed run_id=%s", run_id)
            self.db.rollback()
            return self._fail_run(
                run_id, exc, actor_user_id=actor_user_id,
                expected_started_at=claimed.started_at,
            )

    def _load_native_docx_authority(
        self,
        doc: DocumentSnapshot,
        page_texts: dict[tuple[str, int], str] | None,
    ) -> NativeDocxProjectAuthority | None:
        # Optional source verification: bounded read, never writes originals.
        if not page_texts or not doc.storage_key or not doc.pages:
            return None
        if any(not page.extracted_text for page in doc.pages):
            return None
        original = {page.page_no: page.extracted_text or "" for page in doc.pages}
        if len(original) != len(doc.pages):
            return None
        prompt_pages = {
            page_no: text for (doc_id, page_no), text in page_texts.items()
            if doc_id == str(doc.id)
        }
        if set(original) != set(prompt_pages):
            return None
        try:
            obj = self.storage.get(doc.storage_key)
            try:
                data = bytearray()
                for chunk in obj.iter_chunks():
                    if len(data) + len(chunk) > 32 * 1024 * 1024:
                        return None
                    data.extend(chunk)
            finally:
                obj.close()
            return bind_native_docx_project_authority(
                bytes(data), document_id=str(doc.id),
                original_pages=original, prompt_pages=prompt_pages,
                max_quote_chars=int(self.settings.analysis_max_quote_chars),
            )
        except Exception as exc:
            logger.warning(
                "analysis docx native inventory unavailable error_type=%s",
                type(exc).__name__,
            )
            return None

    def _extract_single_candidate(
        self,
        *,
        prompt: ProfilePromptSpec,
        code_catalog_text: str,
        document_blocks: str,
        catalog_map: dict[str, tuple[str, bool]],
        allowed_documents: dict[str, set[int]],
        page_texts: dict[tuple[str, int], str] | None,
        documents: tuple[DocumentSnapshot, ...] | list[DocumentSnapshot],
        source_char_count: int,
        base_log: dict[str, Any],
        vlm_pages: int,
    ) -> ProfileCandidateDocument:
        """Historical single-call extraction (v1–v6) with one recovery retry."""

        def _llm_normalize(
            *, attempt: int, recovery_retry: bool = False
        ) -> ProfileCandidateDocument:
            user_prompt = prompt.build_user_prompt(
                code_catalog=code_catalog_text,
                document_blocks=document_blocks,
                recovery_retry=recovery_retry,
            )
            raw = self.llm.complete_json(
                system_prompt=prompt.system_prompt,
                user_prompt=user_prompt,
                log_context={
                    **base_log,
                    "attempt": attempt,
                    "recovery_retry": recovery_retry,
                },
            )
            if not isinstance(raw, dict):
                raise AIResponseValidationError(
                    "profile JSON root is not an object"
                )
            top_keys = raw_candidate_top_level_keys(raw)
            logger.info(
                "analysis llm raw shape analysis_run_id=%s attempt=%s "
                "document_count=%s raw_key_count=%s raw_top_level_keys=%s",
                base_log.get("analysis_run_id"),
                attempt,
                base_log.get("document_count"),
                len(raw),
                top_keys,
            )
            return normalize_candidate(
                raw,
                catalog=catalog_map,
                allowed_documents=allowed_documents,
                settings=self.settings,
                page_texts=page_texts,
            )

        def _log_quality(*, attempt: int, candidate: ProfileCandidateDocument) -> None:
            empty = candidate_is_empty(candidate)
            sparse = candidate_is_sparse(
                candidate,
                documents=documents,
                source_char_count=source_char_count,
            )
            logger.info(
                "analysis candidate quality run_id=%s attempt=%s "
                "document_count=%s vlm_pages=%s empty=%s sparse=%s "
                "quality_score=%s",
                base_log.get("analysis_run_id"),
                attempt,
                base_log.get("document_count"),
                vlm_pages,
                empty,
                sparse,
                candidate_quality_score(candidate),
            )

        needs_recovery_retry = False
        try:
            candidate = _llm_normalize(attempt=1, recovery_retry=False)
            _log_quality(attempt=1, candidate=candidate)
            needs_recovery_retry = candidate_needs_llm_retry(
                candidate,
                documents=documents,
                source_char_count=source_char_count,
            )
        except AIResponseTruncatedError as trunc_exc:
            logger.info(
                "analysis llm truncated analysis_run_id=%s attempt=1 "
                "document_count=%s meta=%s",
                base_log.get("analysis_run_id"),
                base_log.get("document_count"),
                trunc_exc.meta,
            )
            needs_recovery_retry = True
            candidate = None

        if needs_recovery_retry:
            candidate = _llm_normalize(attempt=2, recovery_retry=True)
            _log_quality(attempt=2, candidate=candidate)
            if candidate_needs_llm_retry(
                candidate,
                documents=documents,
                source_char_count=source_char_count,
            ):
                raise InsufficientCandidateError()
        assert candidate is not None
        return candidate

    def _extract_staged_candidate(
        self,
        *,
        prompt: ProfilePromptSpec,
        code_catalog_text: str,
        document_blocks: str,
        catalog_map: dict[str, tuple[str, bool]],
        allowed_documents: dict[str, set[int]],
        page_texts: dict[tuple[str, int], str] | None,
        documents: tuple[DocumentSnapshot, ...] | list[DocumentSnapshot],
        source_char_count: int,
        base_log: dict[str, Any],
        vlm_pages: int,
    ) -> ProfileCandidateDocument:
        """v7 staged extraction: CORE then PROJECTS; at most one recovery total."""
        if (
            prompt.build_core_user_prompt is None
            or prompt.build_projects_user_prompt is None
            or prompt.core_system_prompt is None
            or prompt.projects_system_prompt is None
        ):
            raise AIProviderError("staged prompt builders are not configured")

        call_count = 0
        recovery_budget = 1

        def _phase_call(
            *,
            phase: str,
            system_prompt: str,
            build_user_prompt: Any,
            recovery_retry: bool,
        ) -> dict[str, Any]:
            nonlocal call_count
            if call_count >= 3:
                raise AIProviderError("staged extraction exceeded LLM call budget")
            call_count += 1
            user_prompt = build_user_prompt(
                code_catalog=code_catalog_text,
                document_blocks=document_blocks,
                recovery_retry=recovery_retry,
            )
            raw = self.llm.complete_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                log_context={
                    **base_log,
                    "phase": phase,
                    "attempt": call_count,
                    "recovery_retry": recovery_retry,
                },
            )
            if not isinstance(raw, dict):
                raise AIResponseValidationError(
                    f"profile JSON root is not an object (phase={phase})"
                )
            top_keys = raw_candidate_top_level_keys(raw)
            logger.info(
                "analysis llm raw shape analysis_run_id=%s phase=%s attempt=%s "
                "document_count=%s raw_key_count=%s raw_top_level_keys=%s",
                base_log.get("analysis_run_id"),
                phase,
                call_count,
                base_log.get("document_count"),
                len(raw),
                top_keys,
            )
            return raw

        def _run_phase(
            *,
            phase: str,
            system_prompt: str,
            build_user_prompt: Any,
            normalize_raw: Any,
            needs_retry: Any,
            fail_closed_if_bad: bool,
        ) -> ProfileCandidateDocument:
            nonlocal recovery_budget
            try:
                raw = _phase_call(
                    phase=phase,
                    system_prompt=system_prompt,
                    build_user_prompt=build_user_prompt,
                    recovery_retry=False,
                )
                candidate = normalize_raw(raw)
            except AIResponseTruncatedError as trunc_exc:
                logger.info(
                    "analysis llm truncated analysis_run_id=%s phase=%s "
                    "document_count=%s meta=%s",
                    base_log.get("analysis_run_id"),
                    phase,
                    base_log.get("document_count"),
                    trunc_exc.meta,
                )
                # Explicit truncation never degrades to projects=[] success.
                if recovery_budget <= 0:
                    raise InsufficientCandidateError() from trunc_exc
                recovery_budget -= 1
                try:
                    raw = _phase_call(
                        phase=phase,
                        system_prompt=system_prompt,
                        build_user_prompt=build_user_prompt,
                        recovery_retry=True,
                    )
                    candidate = normalize_raw(raw)
                except AIResponseTruncatedError:
                    raise InsufficientCandidateError() from trunc_exc
            else:
                if needs_retry(candidate) and recovery_budget > 0:
                    recovery_budget -= 1
                    try:
                        raw = _phase_call(
                            phase=phase,
                            system_prompt=system_prompt,
                            build_user_prompt=build_user_prompt,
                            recovery_retry=True,
                        )
                        candidate = normalize_raw(raw)
                    except AIResponseTruncatedError:
                        # Recovery itself truncated — fail closed (both phases).
                        raise InsufficientCandidateError()

            # CORE must produce a usable profile; non-truncated empty PROJECTS
            # is allowed (some documents have no project rows).
            if fail_closed_if_bad and needs_retry(candidate):
                raise InsufficientCandidateError()
            return candidate

        def _normalize_core(raw: dict[str, Any]) -> ProfileCandidateDocument:
            # CORE is authoritative for non-project fields; drop any projects.
            core_raw = dict(raw)
            core_raw["projects"] = []
            return normalize_candidate(
                core_raw,
                catalog=catalog_map,
                allowed_documents=allowed_documents,
                settings=self.settings,
                page_texts=page_texts,
            )

        def _normalize_projects(raw: dict[str, Any]) -> ProfileCandidateDocument:
            projects_raw = {
                "schema_version": profile_extract_v7_mod.SCHEMA_VERSION,
                "projects": raw.get("projects") if isinstance(raw.get("projects"), list) else [],
            }
            return normalize_candidate(
                projects_raw,
                catalog=catalog_map,
                allowed_documents=allowed_documents,
                settings=self.settings,
                page_texts=page_texts,
            )

        def _core_needs_retry(candidate: ProfileCandidateDocument) -> bool:
            return candidate_needs_llm_retry(
                candidate,
                documents=documents,
                source_char_count=source_char_count,
            )

        def _projects_needs_retry(candidate: ProfileCandidateDocument) -> bool:
            # Empty projects on rich sources may use the shared recovery budget.
            if len(candidate.projects) > 0:
                return False
            if source_char_count < _SPARSE_MIN_SOURCE_CHARS:
                return False
            return _documents_are_rich_profile_type(documents)

        core = _run_phase(
            phase="core",
            system_prompt=prompt.core_system_prompt,
            build_user_prompt=prompt.build_core_user_prompt,
            normalize_raw=_normalize_core,
            needs_retry=_core_needs_retry,
            fail_closed_if_bad=True,
        )
        logger.info(
            "analysis candidate quality run_id=%s phase=core "
            "document_count=%s vlm_pages=%s empty=%s sparse=%s quality_score=%s "
            "skills=%s expertise=%s projects=%s",
            base_log.get("analysis_run_id"),
            base_log.get("document_count"),
            vlm_pages,
            candidate_is_empty(core),
            candidate_is_sparse(
                core, documents=documents, source_char_count=source_char_count
            ),
            candidate_quality_score(core),
            len(core.skills),
            len(core.expertise),
            len(core.projects),
        )

        projects_doc = _run_phase(
            phase="projects",
            system_prompt=prompt.projects_system_prompt,
            build_user_prompt=prompt.build_projects_user_prompt,
            normalize_raw=_normalize_projects,
            needs_retry=_projects_needs_retry,
            fail_closed_if_bad=False,
        )
        logger.info(
            "analysis candidate quality run_id=%s phase=projects "
            "document_count=%s vlm_pages=%s project_count=%s",
            base_log.get("analysis_run_id"),
            base_log.get("document_count"),
            vlm_pages,
            len(projects_doc.projects),
        )

        merged = core.model_copy(update={"projects": list(projects_doc.projects)})
        merged, root_rel_report = supplement_root_job_exp_evidence_from_project_relations(
            merged,
            page_texts=page_texts,
            allowed_documents=allowed_documents,
        )
        logger.info(
            "analysis staged merge analysis_run_id=%s core_skills=%s "
            "core_expertise=%s projects=%s llm_calls=%s "
            "root_rel_supplemented_jobs=%s root_rel_supplemented_expertise=%s "
            "root_rel_unresolved_jobs=%s root_rel_unresolved_expertise=%s",
            base_log.get("analysis_run_id"),
            len(merged.skills),
            len(merged.expertise),
            len(merged.projects),
            call_count,
            root_rel_report.get("supplemented_jobs"),
            root_rel_report.get("supplemented_expertise"),
            root_rel_report.get("unresolved_jobs"),
            root_rel_report.get("unresolved_expertise"),
        )
        if candidate_needs_llm_retry(
            merged,
            documents=documents,
            source_char_count=source_char_count,
        ):
            raise InsufficientCandidateError()
        return merged

    @staticmethod
    def _core_job_exp_metrics(candidate: ProfileCandidateDocument) -> dict[str, int]:
        """Count-only CORE JOB/EXP evidence metrics (no taxonomy inference)."""
        return {
            "core_jobs": len(candidate.jobs),
            "core_job_quote_refs": sum(
                len(job.source_refs or []) for job in candidate.jobs
            ),
            "core_expertise": len(candidate.expertise),
            "core_expertise_quote_refs": sum(
                len(row.source_refs or []) for row in candidate.expertise
            ),
        }

    def _run_source_first_v31_native_first(
        self,
        *,
        prompt: ProfilePromptSpec,
        claimed: Any,
        blocks: str,
        catalog_map: dict[str, tuple[str, bool]],
        prompt_source: Any,
        source_char_count: int,
        base_log: dict[str, Any],
        vlm_pages: int,
        base_snap: dict[str, Any],
        confirmed_name: str | None,
        document_type_by_id: dict[str, str],
    ) -> tuple[ProfileCandidateDocument, list[DiffSpec], str | None]:
        """Native-first V31: probe → CORE-only on success; PROJECT LLM on fallback.

        Probe failure: full v25 staged (CORE+PROJECT) candidate/diffs.
        Final assembly failure after CORE: reuse CORE, run PROJECT LLM only.
        Empty PROJECT results are never persisted on the fallback path.
        """
        from app.modules.analysis.source_first_v30_runtime import (
            assemble_native_from_rows,
            collect_native_source_rows,
        )

        core_length_presplit = (
            prompt.prompt_version == SOURCE_FIRST_V32_PROMPT_VERSION
        )
        native_rows: list[dict[str, Any]] | None = None
        probe_failure: str | None = None
        try:
            native_rows = collect_native_source_rows(
                source_builder=self.source_builder,
                documents=claimed.documents,
            )
        except Exception as exc:
            probe_failure = type(exc).__name__
            logger.warning(
                "analysis source-first v31 probe failed run_id=%s failure_class=%s",
                base_log.get("analysis_run_id"),
                probe_failure,
            )

        if native_rows is None:
            # Probe failed before CORE: run the complete v25 staged path.
            candidate = self._extract_staged_compact_candidate(
                prompt=prompt,
                document_blocks=blocks,
                catalog_map=catalog_map,
                allowed_documents=prompt_source.allowed_documents,
                page_texts=prompt_source.page_texts,
                documents=claimed.documents,
                source_char_count=source_char_count,
                base_log=base_log,
                vlm_pages=vlm_pages,
                core_length_presplit=core_length_presplit,
            )
            original_candidate = candidate
            candidate = apply_candidate_quality_guards(
                candidate,
                confirmed_person_name=confirmed_name,
                page_texts=prompt_source.page_texts,
                document_type_by_id=document_type_by_id,
                strict_section_authority=prompt.guard_core_section_authority,
            )
            if not candidate.projects:
                raise InsufficientCandidateError()
            metrics = self._core_job_exp_metrics(candidate)
            logger.info(
                "analysis source-first v31 fallback complete_v25 "
                "run_id=%s reason=probe_failed failure_class=%s "
                "projects=%s core_jobs=%s core_job_quote_refs=%s "
                "core_expertise=%s core_expertise_quote_refs=%s "
                "project_llm_skipped=False",
                base_log.get("analysis_run_id"),
                probe_failure,
                len(candidate.projects),
                metrics["core_jobs"],
                metrics["core_job_quote_refs"],
                metrics["core_expertise"],
                metrics["core_expertise_quote_refs"],
            )
            logger.info(
                "analysis candidate field guards run_id=%s "
                "email_cleared=%s employment_type_cleared=%s projects_dropped=%s "
                "employment_dropped=%s education_dropped=%s "
                "certifications_dropped=%s employment_end_review=%s",
                base_log.get("analysis_run_id"),
                original_candidate.profile.email is not None
                and candidate.profile.email is None,
                original_candidate.profile.employment_type is not None
                and candidate.profile.employment_type is None,
                len(original_candidate.projects) - len(candidate.projects),
                len(original_candidate.employment_history)
                - len(candidate.employment_history),
                len(original_candidate.education) - len(candidate.education),
                len(original_candidate.certifications) - len(candidate.certifications),
                sum(
                    1
                    for row in candidate.employment_history
                    if row.end_date and " / " in row.end_date
                ),
            )
            specs = build_diffs(candidate, base_snap)
            return candidate, specs, probe_failure or "V31_PROBE_FAILED"

        # Probe succeeded: CORE only (PROJECT LLM / token-count skipped).
        core_only = self._extract_staged_compact_candidate(
            prompt=prompt,
            document_blocks=blocks,
            catalog_map=catalog_map,
            allowed_documents=prompt_source.allowed_documents,
            page_texts=prompt_source.page_texts,
            documents=claimed.documents,
            source_char_count=source_char_count,
            base_log=base_log,
            vlm_pages=vlm_pages,
            skip_projects=True,
            core_length_presplit=core_length_presplit,
        )
        core_guarded = apply_candidate_quality_guards(
            core_only,
            confirmed_person_name=confirmed_name,
            page_texts=prompt_source.page_texts,
            document_type_by_id=document_type_by_id,
            strict_section_authority=prompt.guard_core_section_authority,
        )
        # Guards must not invent projects while PROJECT LLM is skipped.
        core_for_native = core_guarded.model_copy(update={"projects": []})
        skip_metrics = self._core_job_exp_metrics(core_for_native)
        logger.info(
            "analysis source-first v31 core-only ready run_id=%s "
            "native_rows=%s project_llm_skipped=True "
            "core_jobs=%s core_job_quote_refs=%s "
            "core_expertise=%s core_expertise_quote_refs=%s",
            base_log.get("analysis_run_id"),
            len(native_rows),
            skip_metrics["core_jobs"],
            skip_metrics["core_job_quote_refs"],
            skip_metrics["core_expertise"],
            skip_metrics["core_expertise_quote_refs"],
        )

        try:
            native = assemble_native_from_rows(
                native_rows=native_rows,
                original_candidate=core_for_native,
                confirmed_snapshot=base_snap,
                page_texts=prompt_source.page_texts,
            )
        except Exception as exc:
            assembly_failure = type(exc).__name__
            logger.warning(
                "analysis source-first v31 assembly failed run_id=%s "
                "failure_class=%s; reusing CORE then PROJECT LLM",
                base_log.get("analysis_run_id"),
                assembly_failure,
            )
            candidate = self._extract_staged_compact_candidate(
                prompt=prompt,
                document_blocks=blocks,
                catalog_map=catalog_map,
                allowed_documents=prompt_source.allowed_documents,
                page_texts=prompt_source.page_texts,
                documents=claimed.documents,
                source_char_count=source_char_count,
                base_log=base_log,
                vlm_pages=vlm_pages,
                precomputed_core=core_for_native,
                core_length_presplit=core_length_presplit,
            )
            original_candidate = candidate
            candidate = apply_candidate_quality_guards(
                candidate,
                confirmed_person_name=confirmed_name,
                page_texts=prompt_source.page_texts,
                document_type_by_id=document_type_by_id,
                strict_section_authority=prompt.guard_core_section_authority,
            )
            if not candidate.projects:
                raise InsufficientCandidateError() from exc
            fallback_metrics = self._core_job_exp_metrics(candidate)
            logger.info(
                "analysis source-first v31 fallback complete_v25 "
                "run_id=%s reason=assembly_failed failure_class=%s "
                "projects=%s core_jobs=%s core_job_quote_refs=%s "
                "core_expertise=%s core_expertise_quote_refs=%s "
                "project_llm_skipped=False core_reused=True",
                base_log.get("analysis_run_id"),
                assembly_failure,
                len(candidate.projects),
                fallback_metrics["core_jobs"],
                fallback_metrics["core_job_quote_refs"],
                fallback_metrics["core_expertise"],
                fallback_metrics["core_expertise_quote_refs"],
            )
            logger.info(
                "analysis candidate field guards run_id=%s "
                "email_cleared=%s employment_type_cleared=%s projects_dropped=%s "
                "employment_dropped=%s education_dropped=%s "
                "certifications_dropped=%s employment_end_review=%s",
                base_log.get("analysis_run_id"),
                original_candidate.profile.email is not None
                and candidate.profile.email is None,
                original_candidate.profile.employment_type is not None
                and candidate.profile.employment_type is None,
                len(original_candidate.projects) - len(candidate.projects),
                len(original_candidate.employment_history)
                - len(candidate.employment_history),
                len(original_candidate.education) - len(candidate.education),
                len(original_candidate.certifications) - len(candidate.certifications),
                sum(
                    1
                    for row in candidate.employment_history
                    if row.end_date and " / " in row.end_date
                ),
            )
            specs = build_diffs(candidate, base_snap)
            return candidate, specs, assembly_failure

        diagnostics = native.diagnostics
        success_metrics = self._core_job_exp_metrics(native.candidate)
        logger.info(
            "analysis source-first v31 applied run_id=%s "
            "native_rows=%s source_projects=%s "
            "project_llm_skipped=True "
            "core_jobs=%s core_job_quote_refs=%s "
            "core_expertise=%s core_expertise_quote_refs=%s "
            "native_group_root_quotes_reverified_count=%s "
            "literal_quote_ref_count=%s",
            base_log.get("analysis_run_id"),
            diagnostics.get("native_pdf_input_rows"),
            diagnostics.get("candidate_project_count"),
            success_metrics["core_jobs"],
            success_metrics["core_job_quote_refs"],
            success_metrics["core_expertise"],
            success_metrics["core_expertise_quote_refs"],
            diagnostics.get("native_group_root_quotes_reverified_count"),
            diagnostics.get("literal_quote_ref_count"),
        )
        return native.candidate, native.specs, None

    def _extract_staged_compact_candidate(
        self,
        *,
        prompt: ProfilePromptSpec,
        document_blocks: str,
        catalog_map: dict[str, tuple[str, bool]],
        allowed_documents: dict[str, set[int]],
        page_texts: dict[tuple[str, int], str] | None,
        documents: tuple[DocumentSnapshot, ...] | list[DocumentSnapshot],
        source_char_count: int,
        base_log: dict[str, Any],
        vlm_pages: int,
        skip_projects: bool = False,
        precomputed_core: ProfileCandidateDocument | None = None,
        core_length_presplit: bool = False,
        partial_recovery: ProjectPartialRecovery | None = None,
        native_docx_authority: NativeDocxProjectAuthority | None = None,
    ) -> ProfileCandidateDocument:
        """Compact staged extraction (v8+): aliases + short keys; max 1 recovery.

        ``skip_projects=True`` runs CORE only (V31 native-first success path).
        ``precomputed_core`` reuses a prior CORE and runs PROJECT only (V31
        assembly-failure fallback). The two flags are mutually exclusive.
        ``core_length_presplit`` (V32) refines fitting multi-page chunks on the
        root_over_budget path before Chat, within remaining call/depth budget.
        """
        if skip_projects and precomputed_core is not None:
            raise AIProviderError(
                "skip_projects and precomputed_core cannot be combined"
            )
        if (
            prompt.build_core_user_prompt is None
            or prompt.build_projects_user_prompt is None
            or prompt.core_system_prompt is None
            or prompt.projects_system_prompt is None
        ):
            raise AIProviderError("staged prompt builders are not configured")

        aliased_blocks, alias_to_id = build_document_alias_view(document_blocks)
        codes = self.repo.list_active_codes()
        aliases = self.repo.list_aliases_for_codes([c.code for c in codes])
        core_catalog = self._format_code_catalog(
            codes, aliases, code_types=CORE_CATALOG_TYPES
        )
        projects_catalog = self._format_code_catalog(
            codes, aliases, code_types=PROJECTS_CATALOG_TYPES
        )
        compact_tag = prompt.prompt_version.rsplit("-", 1)[-1]
        document_type_by_id: dict[str, str] = {
            str(doc.id): str(doc.document_type_code).strip()
            for doc in documents
            if getattr(doc, "document_type_code", None)
        }

        logger.info(
            "analysis compact protocol analysis_run_id=%s compact_protocol=%s "
            "doc_alias_count=%s document_count=%s",
            base_log.get("analysis_run_id"),
            compact_tag,
            len(alias_to_id),
            base_log.get("document_count"),
        )

        # This KOSA-only override is based on an independently verified
        # in-memory p1 employer table. Other resumes and mixed documents
        # continue using the configured CORE output ratio.
        core_output_ratio = verified_kosa_core_output_ratio(
            self.settings.analysis_core_output_ratio,
            page_texts=page_texts,
            document_type_by_id=document_type_by_id,
            enable_thinking=self.settings.analysis_llm_enable_thinking,
        )

        call_count = 0
        trace = getattr(self, "isolated_trace", None)
        recovery_budget = 0 if trace is not None else 1
        project_split_calls = 0
        core_split_calls = 0
        token_count_calls = 0
        core_length_truncations = 0
        core_presplit_applications = 0
        core_presplit_chunk_total = 0
        used_project_adaptive_split = False
        used_core_adaptive_split = False
        capabilities: ModelCapabilities | None = None
        last_token_count: TokenCountResult | None = None

        def _refresh_capabilities(*, reason: str) -> ModelCapabilities:
            nonlocal capabilities, last_token_count
            previous = capabilities
            if trace is None:
                caps = fetch_model_capabilities(self.settings)
            else:
                with trace.call("capabilities", {}):
                    caps = fetch_model_capabilities(self.settings)
            if capabilities_route_changed(previous, caps):
                logger.info(
                    "analysis capability rebudget analysis_run_id=%s reason=%s "
                    "context_window=%s deployment_id=%s route_id=%s "
                    "routing_version=%s",
                    base_log.get("analysis_run_id"),
                    reason,
                    caps.context_window,
                    caps.deployment_id,
                    caps.route_id,
                    caps.routing_version,
                )
                # Discard previous token-count when route identity moves.
                last_token_count = None
            capabilities = caps
            return caps

        _refresh_capabilities(reason="analysis_start")

        def _count_prompt_budget(
            *,
            phase: str,
            system_prompt: str,
            user_prompt: str,
            output_reserve_ratio: float,
            split_depth: int = 0,
            chunk_index: int | None = None,
            force_recount: bool = False,
        ) -> PromptChatBudget:
            """Exact /v1/token-count + ratio budget. Never guesses tokens."""
            nonlocal last_token_count, token_count_calls
            max_attempts = 1 if trace is not None else max(
                1, int(self.settings.analysis_token_count_max_attempts)
            )
            enable_thinking = self.settings.analysis_llm_enable_thinking
            last_error: Exception | None = None
            for attempt in range(1, max_attempts + 1):
                token_count_calls += 1
                if force_recount or attempt > 1:
                    _refresh_capabilities(reason=f"token_count_{phase}")
                try:
                    count_tokens = self.llm.count_prompt_tokens
                    if trace is not None:
                        count_tokens = trace.wrap("token_count", count_tokens)
                    count = count_tokens(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        log_context={
                            **base_log,
                            "phase": phase,
                            "token_count_attempt": attempt,
                            "split_depth": split_depth,
                            "chunk_index": chunk_index,
                        },
                    )
                except AIProviderError as exc:
                    last_error = exc
                    last_token_count = None
                    continue
                # Route drift vs current capability → never use mismatched count.
                if capabilities is not None and token_count_route_changed(
                    capabilities, count
                ):
                    logger.info(
                        "analysis token_count route drift analysis_run_id=%s "
                        "phase=%s attempt=%s deployment_id=%s route_id=%s "
                        "routing_version=%s",
                        base_log.get("analysis_run_id"),
                        phase,
                        attempt,
                        count.deployment_id,
                        count.route_id,
                        count.routing_version,
                    )
                    last_token_count = None
                    _refresh_capabilities(reason="token_count_route_drift")
                    last_error = AIProviderError(
                        "token-count route identity mismatch"
                    )
                    continue
                last_token_count = count
                budget = compute_prompt_chat_budget(
                    count,
                    output_reserve_ratio=output_reserve_ratio,
                    safety_margin_ratio=self.settings.analysis_token_safety_ratio,
                    enable_thinking=enable_thinking,
                )
                logger.info(
                    "analysis prompt budget analysis_run_id=%s phase=%s "
                    "status=VERIFIED context_window=%s prompt_tokens=%s "
                    "requested_output_tokens=%s safety_margin=%s fits=%s "
                    "deployment_id=%s route_id=%s routing_version=%s "
                    "split_depth=%s chunk_index=%s enable_thinking=%s",
                    base_log.get("analysis_run_id"),
                    phase,
                    budget.context_window,
                    budget.prompt_tokens,
                    budget.output_reserve_tokens,
                    budget.safety_margin_tokens,
                    budget.fits,
                    budget.deployment_id,
                    budget.route_id,
                    budget.routing_version,
                    split_depth,
                    chunk_index,
                    enable_thinking,
                )
                return budget
            raise AIProviderError(
                f"token-count failed for phase={phase}"
            ) from last_error

        def _phase_call(
            *,
            phase: str,
            system_prompt: str,
            build_user_prompt: Any,
            code_catalog_text: str,
            recovery_retry: bool,
            document_blocks_override: str | None = None,
            max_completion_tokens: int | None = None,
            count_toward_staged_budget: bool = True,
            count_toward_project_split: bool = False,
            project_use_residual_output: bool = False,
            count_toward_core_split: bool = False,
            split_depth: int = 0,
            chunk_index: int | None = None,
            precounted_budget: PromptChatBudget | None = None,
        ) -> dict[str, Any]:
            nonlocal call_count, project_split_calls, core_split_calls, last_token_count
            if trace is not None and recovery_retry:
                raise AIProviderError("ISOLATED_RECOVERY_FORBIDDEN")
            if count_toward_staged_budget and call_count >= 3:
                raise AIProviderError("staged extraction exceeded LLM call budget")
            if count_toward_project_split:
                if project_split_calls >= int(
                    self.settings.analysis_project_split_max_calls
                ):
                    raise AIProviderError(
                        "project adaptive split exceeded LLM call budget"
                    )
                project_split_calls += 1
            if count_toward_core_split:
                if core_split_calls >= int(
                    self.settings.analysis_core_split_max_calls
                ):
                    raise AIProviderError(
                        "core adaptive split exceeded LLM call budget"
                    )
                core_split_calls += 1
            if count_toward_staged_budget:
                call_count += 1
            blocks_for_prompt = (
                document_blocks_override
                if document_blocks_override is not None
                else aliased_blocks
            )
            user_prompt = build_user_prompt(
                code_catalog=code_catalog_text,
                document_blocks=blocks_for_prompt,
                recovery_retry=recovery_retry,
            )
            budget = precounted_budget
            if phase == "projects":
                # Always re-measure with /v1/token-count immediately before Chat.
                # Count↔Chat is not an atomic route pin; never treat prior count
                # as a lease. Discard previous count when capability identity moves.
                _refresh_capabilities(reason="projects_pre_chat")
                last_token_count = None
                budget = _count_prompt_budget(
                    phase=phase,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    output_reserve_ratio=self.settings.analysis_project_output_ratio,
                    split_depth=split_depth,
                    chunk_index=chunk_index,
                    force_recount=True,
                )
                if not budget.fits:
                    raise ProjectPromptOverBudgetError(
                        "project prompt exceeds token budget before chat"
                    )
                # A PROJECT leaf that still hits the output cap may use the
                # measured context residual once. Normal requests keep the
                # configured ratio reserve; never exceed verified safety margin.
                max_completion_tokens = (
                    budget.context_window
                    - budget.prompt_tokens
                    - budget.safety_margin_tokens
                    if project_use_residual_output
                    else budget.max_completion_tokens
                )
            elif phase == "core":
                _refresh_capabilities(reason="core_pre_chat")
                last_token_count = None
                budget = _count_prompt_budget(
                    phase=phase,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    output_reserve_ratio=core_output_ratio,
                    split_depth=split_depth,
                    chunk_index=chunk_index,
                    force_recount=True,
                )
                if trace is not None:
                    # The plan is not an authorization or a route lease. Recount
                    # exactly as before; any drift closes this isolated run.
                    try:
                        if precounted_budget is None:
                            raise IsolatedCorePlanError("CORE_PLAN_REQUIRED")
                        max_completion_tokens = recheck_isolated_core_completion(
                            precounted_budget, budget,
                        )
                    except IsolatedCorePlanError as exc:
                        trace.close()
                        trace.emit("ISOLATED_CORE_PLAN_HOLD", {"reason": str(exc)})
                        raise IsolatedProviderStop("CORE_PLAN_PRECHAT_HOLD") from exc
                else:
                    if not budget.fits:
                        raise CorePromptOverBudgetError(
                            "core prompt exceeds token budget before chat"
                        )
                    max_completion_tokens = budget.max_completion_tokens

            try:
                complete = self.llm.complete_json
                if trace is not None:
                    complete = trace.wrap(phase, complete)
                raw = complete(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    max_completion_tokens=max_completion_tokens,
                    log_context={
                        **base_log,
                        "phase": phase,
                        "attempt": call_count,
                        "recovery_retry": recovery_retry,
                        "compact_protocol": compact_tag,
                        "doc_alias_count": len(alias_to_id),
                        "max_completion_tokens": max_completion_tokens,
                        "prompt_tokens": (
                            budget.prompt_tokens if budget is not None else None
                        ),
                        "safety_margin": (
                            budget.safety_margin_tokens
                            if budget is not None
                            else None
                        ),
                        "split_depth": split_depth,
                        "chunk_index": chunk_index,
                        "deployment_id": (
                            budget.deployment_id
                            if budget is not None
                            else (
                                capabilities.deployment_id
                                if capabilities
                                else None
                            )
                        ),
                        "route_id": (
                            budget.route_id
                            if budget is not None
                            else (capabilities.route_id if capabilities else None)
                        ),
                        "routing_version": (
                            budget.routing_version
                            if budget is not None
                            else (
                                capabilities.routing_version
                                if capabilities
                                else None
                            )
                        ),
                        "context_window": (
                            budget.context_window
                            if budget is not None
                            else (
                                capabilities.context_window
                                if capabilities
                                else None
                            )
                        ),
                    },
                )
            except AIResponseTruncatedError as exc:
                if trace is not None:
                    raise AIProviderError("ISOLATED_TRUNCATION") from exc
                # length / overflow → discard prior count for next attempt.
                last_token_count = None
                raise
            except AIProviderError:
                last_token_count = None
                raise
            if not isinstance(raw, dict):
                raise AIResponseValidationError(
                    f"profile JSON root is not an object (phase={phase})"
                )
            top_keys = raw_candidate_top_level_keys(raw)
            logger.info(
                "analysis llm raw shape analysis_run_id=%s phase=%s attempt=%s "
                "document_count=%s compact_protocol=%s raw_key_count=%s "
                "raw_top_level_keys=%s split_depth=%s chunk_index=%s",
                base_log.get("analysis_run_id"),
                phase,
                call_count,
                base_log.get("document_count"),
                compact_tag,
                len(raw),
                top_keys,
                split_depth,
                chunk_index,
            )
            return raw

        def _run_phase(
            *,
            phase: str,
            system_prompt: str,
            build_user_prompt: Any,
            code_catalog_text: str,
            normalize_raw: Any,
            needs_retry: Any,
            fail_closed_if_bad: bool,
            validate_recovery_raw: Any | None = None,
            max_completion_tokens: int | None = None,
        ) -> ProfileCandidateDocument:
            nonlocal recovery_budget

            def _apply_recovery_raw(raw: dict[str, Any]) -> ProfileCandidateDocument:
                if validate_recovery_raw is not None:
                    validate_recovery_raw(raw)
                return normalize_raw(raw)

            try:
                raw = _phase_call(
                    phase=phase,
                    system_prompt=system_prompt,
                    build_user_prompt=build_user_prompt,
                    code_catalog_text=code_catalog_text,
                    recovery_retry=False,
                    max_completion_tokens=max_completion_tokens,
                )
                candidate = normalize_raw(raw)
            except AIResponseTruncatedError as trunc_exc:
                logger.info(
                    "analysis llm truncated analysis_run_id=%s phase=%s "
                    "document_count=%s compact_protocol=%s meta=%s",
                    base_log.get("analysis_run_id"),
                    phase,
                    base_log.get("document_count"),
                    compact_tag,
                    trunc_exc.meta,
                )
                if recovery_budget <= 0:
                    raise InsufficientCandidateError() from trunc_exc
                recovery_budget -= 1
                try:
                    raw = _phase_call(
                        phase=phase,
                        system_prompt=system_prompt,
                        build_user_prompt=build_user_prompt,
                        code_catalog_text=code_catalog_text,
                        recovery_retry=True,
                        max_completion_tokens=max_completion_tokens,
                    )
                    candidate = _apply_recovery_raw(raw)
                except AIResponseTruncatedError:
                    raise InsufficientCandidateError() from trunc_exc
            else:
                if needs_retry(candidate) and recovery_budget > 0:
                    recovery_budget -= 1
                    try:
                        raw = _phase_call(
                            phase=phase,
                            system_prompt=system_prompt,
                            build_user_prompt=build_user_prompt,
                            code_catalog_text=code_catalog_text,
                            recovery_retry=True,
                            max_completion_tokens=max_completion_tokens,
                        )
                        candidate = _apply_recovery_raw(raw)
                    except AIResponseTruncatedError:
                        raise InsufficientCandidateError()

            if fail_closed_if_bad and needs_retry(candidate):
                raise InsufficientCandidateError()
            return candidate

        def _normalize_core(raw: dict[str, Any]) -> ProfileCandidateDocument:
            expanded = expand_compact_core(raw, alias_to_id=alias_to_id)
            expanded["projects"] = []
            doc = normalize_candidate(
                expanded,
                catalog=catalog_map,
                allowed_documents=allowed_documents,
                settings=self.settings,
                page_texts=page_texts,
            )
            # v11: promote raw_value that exactly equals an active typed catalog code.
            if prompt.promote_exact_catalog_codes:
                doc = promote_exact_root_catalog_codes(doc, catalog=catalog_map)
            # v13: exact substring provenance for CORE entities missing refs.
            if prompt.backfill_exact_core_evidence:
                doc = backfill_exact_core_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v20: append missing leaf TECH skills when name/alias literals
            # appear explicitly on source pages (before activity/quote guards).
            if prompt.backfill_literal_core_tech_from_source:
                doc = backfill_literal_core_tech_from_source(
                    doc,
                    codes=codes,
                    aliases=aliases,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v20: drop root TECH skills whose raw_value is activity-only, then
            # drop skills that still lack quote evidence after exact backfill.
            if prompt.drop_generic_activity_core_tech:
                doc = drop_generic_activity_core_skills(doc)
            if prompt.require_core_tech_quote_evidence:
                doc = drop_core_skills_without_quote_evidence(doc)
            # v20: keep only parseable total-career duration in p.cdv
            # (strip grade/prefix noise; leave approx/range untouched).
            if prompt.normalize_career_document_value:
                doc = normalize_career_document_value(doc)
            # v20: education st needs literal status words in quote evidence.
            if prompt.require_literal_education_status_evidence:
                doc = clear_education_status_without_literal_evidence(doc)
            # v20: known root EXP codes get semantic phrase provenance when
            # exact raw_value backfill left source_refs empty.
            if prompt.backfill_semantic_core_exp_evidence:
                doc = backfill_semantic_core_expertise_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v21: append missing known root EXP codes evidenced in source.
            if prompt.supplement_semantic_core_exp_from_source:
                doc = supplement_semantic_core_expertise_from_source(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v21: fill empty root JOB refs for OPS-SYS / PM / PL, then drop
            # coded root JOBs lacking supporting quote evidence.
            if prompt.backfill_semantic_core_job_evidence:
                doc = backfill_semantic_core_job_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            if prompt.require_semantic_core_job_evidence:
                doc = drop_root_jobs_without_semantic_evidence(doc)
            return doc

        def _normalize_projects(raw: dict[str, Any]) -> ProfileCandidateDocument:
            expanded = expand_compact_projects(
                raw,
                alias_to_id=alias_to_id,
                strict_relation_evidence=prompt.strict_relation_evidence,
                derive_duration=prompt.derive_project_duration,
                clear_catalog_code_customer=prompt.clear_catalog_code_customer,
                catalog=catalog_map,
            )
            ws_repair_counts = {
                "whitespace_repaired_root_refs": 0,
                "whitespace_repaired_j_refs": 0,
                "whitespace_repaired_t_refs": 0,
                "whitespace_repaired_x_refs": 0,
            }
            # v19: repair whitespace-only quote mismatches before normalize
            # clears non-exact quotes.
            if prompt.repair_whitespace_project_evidence:
                expanded, ws_repair_counts = repair_whitespace_project_evidence(
                    expanded,
                    page_texts=page_texts,
                )
            projects_raw = {
                "schema_version": CANDIDATE_SCHEMA_VERSION,
                "projects": expanded.get("projects")
                if isinstance(expanded.get("projects"), list)
                else [],
            }
            doc = normalize_candidate(
                projects_raw,
                catalog=catalog_map,
                allowed_documents=allowed_documents,
                settings=self.settings,
                page_texts=page_texts,
            )
            projects_in = len(doc.projects)
            root_refs_repaired = 0
            # v13: repair quote-less project root refs via exact same-page scalars
            # before the fail-closed quote filter.
            if prompt.backfill_exact_project_evidence:
                doc, root_refs_repaired = backfill_exact_project_evidence(
                    doc,
                    page_texts=page_texts,
                )
            # v20: fill missing project s/e from unique root-quote date ranges.
            if prompt.backfill_project_dates_from_root_evidence:
                doc = backfill_project_dates_from_root_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            projects_with_quote = sum(
                1
                for project in doc.projects
                if any(
                    (ref.quote_text or "").strip()
                    for ref in (project.source_refs or [])
                )
            )
            # Snapshot after normalize/backfill, before strict quote filter.
            pre_strict = doc
            # Enhanced PROJECT patterns / owned-span / title+duty stay opt-in
            # behind the same flag as relation supplement (v20 default False).
            enhanced_project_relation_semantics = bool(
                prompt.supplement_semantic_project_relations_from_source
            )
            # v20: repair known PROJECT EXP refs from a unique semantic
            # project-row span before strict/semantic drop filters.
            if prompt.backfill_semantic_project_exp_evidence:
                doc = backfill_semantic_project_expertise_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                    enhanced_project_relation_semantics=(
                        enhanced_project_relation_semantics
                    ),
                )
            # v20: repair PROJECT BIZ relation provenance from unique project
            # source rows (codes unchanged; no reclassification).
            if prompt.backfill_project_biz_evidence:
                doc = backfill_project_biz_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                    enhanced_project_relation_semantics=(
                        enhanced_project_relation_semantics
                    ),
                )
            # v20: reclassify unsupported PROJECT PM/PL → JOB-OPS-SYS when a
            # unique same-project row has strong OPS semantic evidence.
            project_job_pm_pl_to_ops_repaired = 0
            if prompt.repair_project_pm_pl_to_ops_sys:
                doc, project_job_pm_pl_to_ops_repaired = (
                    repair_project_pm_pl_to_ops_sys(
                        doc,
                        page_texts=page_texts,
                        allowed_documents=allowed_documents,
                        enhanced_project_relation_semantics=(
                            enhanced_project_relation_semantics
                        ),
                    )
                )
            # v20: reclassify unsupported PROJECT JOB-MGT → JOB-OPS-SYS when a
            # unique same-project row has strong OPS semantic evidence.
            project_job_mgt_to_ops_repaired = 0
            if prompt.repair_project_mgt_to_ops_sys:
                doc, project_job_mgt_to_ops_repaired = (
                    repair_project_mgt_to_ops_sys(
                        doc,
                        page_texts=page_texts,
                        allowed_documents=allowed_documents,
                        enhanced_project_relation_semantics=(
                            enhanced_project_relation_semantics
                        ),
                    )
                )
            # v20: repair known PROJECT JOB refs from unique semantic
            # project-row spans before strict quote filter.
            jobs_with_quote_before_job_backfill = (
                count_project_jobs_with_quote_evidence(doc)
            )
            if prompt.backfill_semantic_project_job_evidence:
                doc = backfill_semantic_project_job_evidence(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                    enhanced_project_relation_semantics=(
                        enhanced_project_relation_semantics
                    ),
                )
            job_semantic_backfilled_refs = max(
                0,
                count_project_jobs_with_quote_evidence(doc)
                - jobs_with_quote_before_job_backfill,
            )
            # Append missing PROJECT JOB/EXP when unique same-project semantic
            # evidence exists (does not overwrite existing relations).
            if prompt.supplement_semantic_project_relations_from_source:
                doc = supplement_semantic_project_relations_from_source(
                    doc,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v23: append missing PROJECT TECH leaf skills when unambiguous
            # name/alias literals appear in the same-project owned evidence.
            if prompt.supplement_literal_project_tech_from_source:
                doc = supplement_literal_project_tech_from_source(
                    doc,
                    codes=codes,
                    aliases=aliases,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            pre_strict_job_codes = count_project_job_code_distribution(doc)
            # v10+: after normalize may clear quotes / drop invalid refs, re-check
            # that projects and j/t/x still have non-empty quote_text evidence.
            if prompt.strict_relation_evidence:
                doc = apply_normalized_quote_evidence(doc)
            # v20: JOB-MGT / OPS-SYS / TA need supporting semantic/literal quotes.
            if prompt.require_semantic_project_job_evidence:
                doc = drop_project_jobs_without_semantic_evidence(
                    doc,
                    enhanced_project_relation_semantics=(
                        enhanced_project_relation_semantics
                    ),
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v20: known PROJECT EXP codes need quote phrases that actually
            # support the EXP (e.g. 업무분석 ≠ EXP-INFRA).
            if prompt.require_semantic_project_exp_evidence:
                doc = drop_project_expertise_without_semantic_evidence(
                    doc,
                    enhanced_project_relation_semantics=(
                        enhanced_project_relation_semantics
                    ),
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            # v20: JOB-MGT-PM/PL need literal PM/PL tokens in quote_text, not
            # merely any non-empty quote (e.g. "부장" / "사업관리" alone).
            if prompt.require_literal_pm_pl_project_job_evidence:
                doc = drop_project_jobs_without_literal_pm_pl_evidence(doc)
            if prompt.backfill_exact_project_evidence or prompt.strict_relation_evidence:
                logger.info(
                    "analysis project root evidence analysis_run_id=%s "
                    "projects_in=%s root_refs_repaired=%s projects_with_quote=%s "
                    "projects_after_filter=%s",
                    base_log.get("analysis_run_id"),
                    projects_in,
                    root_refs_repaired,
                    projects_with_quote,
                    len(doc.projects),
                )
            # Counts-only relation diagnostics (no values/quotes/names).
            rel = project_relation_diagnostic_counts(
                raw=raw,
                expanded=expanded,
                pre_strict=pre_strict,
                candidate=doc,
            )
            if prompt.repair_whitespace_project_evidence:
                logger.info(
                    "analysis project whitespace evidence "
                    "analysis_run_id=%s whitespace_repaired_root_refs=%s "
                    "whitespace_repaired_j_refs=%s whitespace_repaired_t_refs=%s "
                    "whitespace_repaired_x_refs=%s",
                    base_log.get("analysis_run_id"),
                    ws_repair_counts["whitespace_repaired_root_refs"],
                    ws_repair_counts["whitespace_repaired_j_refs"],
                    ws_repair_counts["whitespace_repaired_t_refs"],
                    ws_repair_counts["whitespace_repaired_x_refs"],
                )
            logger.info(
                "analysis project relations analysis_run_id=%s "
                "projects_raw=%s raw_j=%s raw_t=%s raw_x=%s raw_b=%s raw_ct=%s "
                "raw_rm_j_projects=%s raw_rm_t_projects=%s raw_rm_x_projects=%s "
                "raw_rm_j_refs=%s raw_rm_t_refs=%s raw_rm_x_refs=%s "
                "expanded_jobs=%s expanded_skills=%s expanded_expertise=%s "
                "expanded_business_domains=%s expanded_customer_types=%s "
                "pre_strict_jobs=%s pre_strict_skills=%s pre_strict_expertise=%s "
                "norm_jobs=%s norm_skills=%s norm_expertise=%s "
                "norm_business_domains=%s norm_customer_types=%s "
                "dropped_j=%s dropped_t=%s dropped_x=%s dropped_b=%s "
                "dropped_ct=%s "
                "dropped_during_expand_j=%s dropped_during_expand_t=%s "
                "dropped_during_expand_x=%s "
                "dropped_during_normalize_j=%s dropped_during_normalize_t=%s "
                "dropped_during_normalize_x=%s "
                "dropped_during_strict_filter_j=%s "
                "dropped_during_strict_filter_t=%s "
                "dropped_during_strict_filter_x=%s",
                base_log.get("analysis_run_id"),
                rel["projects_raw"],
                rel["raw_j"],
                rel["raw_t"],
                rel["raw_x"],
                rel["raw_b"],
                rel["raw_ct"],
                rel["raw_rm_j_projects"],
                rel["raw_rm_t_projects"],
                rel["raw_rm_x_projects"],
                rel["raw_rm_j_refs"],
                rel["raw_rm_t_refs"],
                rel["raw_rm_x_refs"],
                rel["expanded_jobs"],
                rel["expanded_skills"],
                rel["expanded_expertise"],
                rel["expanded_business_domains"],
                rel["expanded_customer_types"],
                rel["pre_strict_jobs"],
                rel["pre_strict_skills"],
                rel["pre_strict_expertise"],
                rel["norm_jobs"],
                rel["norm_skills"],
                rel["norm_expertise"],
                rel["norm_business_domains"],
                rel["norm_customer_types"],
                rel["dropped_j"],
                rel["dropped_t"],
                rel["dropped_x"],
                rel["dropped_b"],
                rel["dropped_ct"],
                rel["dropped_during_expand_j"],
                rel["dropped_during_expand_t"],
                rel["dropped_during_expand_x"],
                rel["dropped_during_normalize_j"],
                rel["dropped_during_normalize_t"],
                rel["dropped_during_normalize_x"],
                rel["dropped_during_strict_filter_j"],
                rel["dropped_during_strict_filter_t"],
                rel["dropped_during_strict_filter_x"],
            )
            # Codes/counts only: pre-strict PROJECT job code distribution and
            # how many JOB relations gained quote_text via semantic backfill.
            logger.info(
                "analysis project job codes analysis_run_id=%s "
                "pre_strict_job_codes=%s job_semantic_backfilled_refs=%s "
                "project_job_pm_pl_to_ops_repaired=%s "
                "project_job_mgt_to_ops_repaired=%s",
                base_log.get("analysis_run_id"),
                pre_strict_job_codes,
                job_semantic_backfilled_refs,
                project_job_pm_pl_to_ops_repaired,
                project_job_mgt_to_ops_repaired,
            )
            return doc

        def _validate_projects_recovery_raw(raw: dict[str, Any]) -> None:
            """Fail closed when recovery returns bare/malformed PROJECTS root."""
            if is_valid_compact_projects_root(raw):
                return
            top_keys = raw_candidate_top_level_keys(raw)
            logger.info(
                "analysis projects malformed root analysis_run_id=%s attempt=%s "
                "recovery_retry=%s raw_top_level_keys=%s",
                base_log.get("analysis_run_id"),
                call_count,
                True,
                top_keys,
            )
            raise InsufficientCandidateError()

        def _core_needs_retry(candidate: ProfileCandidateDocument) -> bool:
            if candidate_needs_llm_retry(
                candidate,
                documents=documents,
                source_char_count=source_char_count,
            ):
                return True
            if not prompt.validate_core_structured_completeness:
                return False
            if source_char_count < _SPARSE_MIN_SOURCE_CHARS:
                return False
            if not _documents_are_rich_profile_type(documents):
                return False
            return core_structured_entity_count(candidate) <= 1

        def _projects_needs_retry(candidate: ProfileCandidateDocument) -> bool:
            if len(candidate.projects) > 0:
                return False
            if source_char_count < _SPARSE_MIN_SOURCE_CHARS:
                return False
            return _documents_are_rich_profile_type(documents)

        def _phase_body_char_len(blocks: str) -> int:
            marker = "content:\n"
            idx = (blocks or "").find(marker)
            if idx < 0:
                return len(blocks or "")
            return len(blocks[idx + len(marker) :])

        def _subsplit_phase_chunk(blocks: str) -> list[str]:
            docs = split_document_blocks(blocks)
            if len(docs) > 1:
                return docs
            pages = split_block_by_pages(blocks)
            if len(pages) > 1:
                return pages
            # Force smaller body pieces (header-aware). Using full-block length
            # can leave a single-page body unsplit and re-chat the same input.
            body_len = _phase_body_char_len(blocks)
            if body_len <= 256:
                return [blocks]
            return split_page_block_text(
                blocks, max_body_chars=max(256, body_len // 2)
            )

        def _core_budget_for_blocks(
            blocks: str,
            *,
            recovery_retry: bool = False,
            split_depth: int = 0,
            chunk_index: int | None = None,
            force_recount: bool = False,
        ) -> PromptChatBudget:
            user_prompt = prompt.build_core_user_prompt(
                code_catalog=core_catalog,
                document_blocks=blocks,
                recovery_retry=recovery_retry,
            )
            return _count_prompt_budget(
                phase="core",
                system_prompt=prompt.core_system_prompt or "",
                user_prompt=user_prompt,
                output_reserve_ratio=core_output_ratio,
                split_depth=split_depth,
                chunk_index=chunk_index,
                force_recount=force_recount,
            )

        def _extract_core_chunk(
            blocks: str,
            *,
            split_depth: int,
            chunk_index: int,
            recovery_retry: bool,
        ) -> ProfileCandidateDocument:
            """Extract one CORE chunk; shrink only on oversize/length."""
            nonlocal last_token_count, core_length_truncations

            def _shrink_and_retry(cause: Exception) -> ProfileCandidateDocument:
                max_depth = int(self.settings.analysis_core_split_max_depth)
                if split_depth >= max_depth:
                    raise InsufficientCandidateError() from cause
                parts = _subsplit_phase_chunk(blocks)
                if len(parts) <= 1:
                    raise InsufficientCandidateError() from cause
                nested: list[ProfileCandidateDocument] = []
                for sub_i, part in enumerate(parts):
                    nested.append(
                        _extract_core_chunk(
                            part,
                            split_depth=split_depth + 1,
                            chunk_index=sub_i,
                            recovery_retry=recovery_retry,
                        )
                    )
                return merge_core_chunk_candidates(nested)

            try:
                budget = _core_budget_for_blocks(
                    blocks,
                    recovery_retry=recovery_retry,
                    split_depth=split_depth,
                    chunk_index=chunk_index,
                    force_recount=True,
                )
            except AIProviderError as exc:
                # Token-count 422/429/503/timeout/route-drift — not a size issue.
                raise InsufficientCandidateError() from exc

            if not budget.fits:
                logger.info(
                    "analysis core chunk over budget analysis_run_id=%s "
                    "split_depth=%s chunk_index=%s prompt_tokens=%s "
                    "context_window=%s",
                    base_log.get("analysis_run_id"),
                    split_depth,
                    chunk_index,
                    budget.prompt_tokens,
                    budget.context_window,
                )
                return _shrink_and_retry(
                    CorePromptOverBudgetError("core chunk exceeds token budget")
                )

            try:
                raw = _phase_call(
                    phase="core",
                    system_prompt=prompt.core_system_prompt,
                    build_user_prompt=prompt.build_core_user_prompt,
                    code_catalog_text=core_catalog,
                    recovery_retry=recovery_retry,
                    document_blocks_override=blocks,
                    count_toward_staged_budget=False,
                    count_toward_core_split=True,
                    split_depth=split_depth,
                    chunk_index=chunk_index,
                    precounted_budget=budget,
                )
                return _normalize_core(raw)
            except AIResponseTruncatedError as trunc_exc:
                last_token_count = None
                core_length_truncations += 1
                logger.info(
                    "analysis core chunk truncated analysis_run_id=%s "
                    "split_depth=%s chunk_index=%s finish_reason=%s "
                    "deployment_id=%s route_id=%s routing_version=%s "
                    "context_window=%s",
                    base_log.get("analysis_run_id"),
                    split_depth,
                    chunk_index,
                    (trunc_exc.meta or {}).get("finish_reason"),
                    budget.deployment_id,
                    budget.route_id,
                    budget.routing_version,
                    budget.context_window,
                )
                return _shrink_and_retry(trunc_exc)
            except CorePromptOverBudgetError as over_exc:
                # count→chat race: recount observed over-budget → shrink.
                last_token_count = None
                return _shrink_and_retry(over_exc)
            except AIProviderError as prov_exc:
                # Generic timeout/5xx — fail closed, do not fan-out chunks.
                last_token_count = None
                raise InsufficientCandidateError() from prov_exc

        def _run_core_split_path(
            *,
            root_budget: PromptChatBudget,
            reason: str,
            force_structural_split: bool = False,
        ) -> ProfileCandidateDocument:
            """Document/page(+bounded body) adaptive CORE path."""
            nonlocal used_core_adaptive_split
            nonlocal core_presplit_applications, core_presplit_chunk_total
            used_core_adaptive_split = True
            logger.info(
                "analysis core adaptive split enter analysis_run_id=%s "
                "reason=%s context_window=%s prompt_tokens=%s "
                "force_structural_split=%s",
                base_log.get("analysis_run_id"),
                reason,
                root_budget.context_window,
                root_budget.prompt_tokens,
                force_structural_split,
            )
            def _core_plan_budget(blocks: str) -> PromptChatBudget:
                return _core_budget_for_blocks(
                    blocks, recovery_retry=False, force_recount=True
                )

            try:
                planned = plan_phase_source_chunks(
                    aliased_blocks,
                    budget_for_blocks=_core_plan_budget,
                )
            except AIProviderError as exc:
                # Token-count outage while planning — fail closed, no fan-out.
                raise InsufficientCandidateError() from exc
            # length-driven escalate may still "fit" by token-count; force
            # document/page/body partition so we do not re-chat the same source.
            if force_structural_split and len(planned) <= 1:
                docs = split_document_blocks(aliased_blocks)
                if len(docs) > 1:
                    planned = docs
                else:
                    pages = split_block_by_pages(aliased_blocks)
                    if len(pages) > 1:
                        planned = pages
                    else:
                        body_parts = _subsplit_phase_chunk(aliased_blocks)
                        if len(body_parts) > 1:
                            planned = body_parts
            max_calls = int(self.settings.analysis_core_split_max_calls)
            # V32: on root_over_budget, expand fitting multi-page planned
            # chunks into verified page leaves before any Chat, only when the
            # remaining call slots can cover the expansion + later chunks.
            if core_length_presplit and reason == "root_over_budget":
                refined: list[str] = []
                for index, chunk in enumerate(planned):
                    rest_after = len(planned) - index - 1
                    slots_left = max_calls - len(refined)
                    max_for_this = slots_left - rest_after
                    expanded = None
                    if max_for_this >= 2:
                        try:
                            expanded = plan_core_length_risk_presplit(
                                chunk,
                                budget_for_blocks=_core_plan_budget,
                                max_chunks=max_for_this,
                            )
                        except AIProviderError as exc:
                            raise InsufficientCandidateError() from exc
                    if expanded is not None and len(expanded) > 1:
                        refined.extend(expanded)
                        core_presplit_applications += 1
                        core_presplit_chunk_total += len(expanded)
                        logger.info(
                            "analysis core root_over_budget length-risk "
                            "presplit analysis_run_id=%s planned_index=%s "
                            "child_count=%s slots_left=%s",
                            base_log.get("analysis_run_id"),
                            index,
                            len(expanded),
                            slots_left,
                        )
                    else:
                        refined.append(chunk)
                planned = refined
            if len(planned) > max_calls:
                try:
                    planned = pack_phase_source_chunks(
                        planned,
                        max_chunks=max_calls,
                        budget_for_blocks=_core_plan_budget,
                    )
                except AIProviderError as exc:
                    raise InsufficientCandidateError() from exc
            logger.info(
                "analysis core adaptive split analysis_run_id=%s "
                "chunk_count=%s context_window=%s prompt_tokens=%s "
                "requested_output_tokens=%s",
                base_log.get("analysis_run_id"),
                len(planned),
                root_budget.context_window,
                root_budget.prompt_tokens,
                root_budget.output_reserve_tokens,
            )
            chunk_docs: list[ProfileCandidateDocument] = []
            for idx, chunk_blocks in enumerate(planned):
                chunk_docs.append(
                    _extract_core_chunk(
                        chunk_blocks,
                        split_depth=0,
                        chunk_index=idx,
                        recovery_retry=False,
                    )
                )
            return merge_core_chunk_candidates(chunk_docs)

        def _run_core_adaptive() -> ProfileCandidateDocument:
            nonlocal used_core_adaptive_split, recovery_budget
            nonlocal core_length_truncations
            _refresh_capabilities(reason="core_phase")
            try:
                root_budget = _core_budget_for_blocks(
                    aliased_blocks, recovery_retry=False, force_recount=True
                )
            except AIProviderError as exc:
                raise InsufficientCandidateError() from exc

            if trace is not None:
                # R6: plan all leaves before the first CORE Chat. Do not fall
                # through to normal adaptive/recovery paths, even for one leaf.
                try:
                    plan = plan_isolated_core_r6(
                        aliased_blocks, root_budget,
                        measure=lambda text: _core_budget_for_blocks(
                            text, recovery_retry=False, force_recount=True
                        ),
                        max_calls=int(self.settings.analysis_core_split_max_calls),
                        max_depth=int(self.settings.analysis_core_split_max_depth),
                    )
                except IsolatedCorePlanError as exc:
                    trace.close()
                    trace.emit("ISOLATED_CORE_PLAN_HOLD", {"reason": str(exc)})
                    raise IsolatedProviderStop("CORE_PLAN_HOLD") from exc
                trace.emit("ISOLATED_CORE_PLAN", {"leaves": len(plan)})
                for index, leaf in enumerate(plan):
                    trace.emit("ISOLATED_CORE_PLAN_LEAF", {
                        "chunk_index": index, "split_depth": leaf.depth,
                        "prompt_tokens": leaf.budget.prompt_tokens,
                        "configured_output_reserve": leaf.budget.output_reserve_tokens,
                        "max_completion_tokens": leaf.completion_tokens,
                        "safety_margin_tokens": leaf.budget.safety_margin_tokens,
                        "context_window": leaf.budget.context_window,
                    })
                used_core_adaptive_split = len(plan) > 1
                chunks = []
                for index, leaf in enumerate(plan):
                    raw = _phase_call(
                        phase="core", system_prompt=prompt.core_system_prompt,
                        build_user_prompt=prompt.build_core_user_prompt,
                        code_catalog_text=core_catalog, recovery_retry=False,
                        document_blocks_override=leaf.blocks,
                        count_toward_staged_budget=len(plan) == 1,
                        count_toward_core_split=len(plan) > 1,
                        split_depth=leaf.depth, chunk_index=index,
                        precounted_budget=leaf.budget,
                    )
                    chunks.append(_normalize_core(raw))
                return merge_core_chunk_candidates(chunks) if len(chunks) > 1 else chunks[0]

            # Budget-fit → try single CORE first pass. length / pre-chat
            # over-budget escalate to adaptive split (no full-source recovery).
            # Sparse/validation recovery semantics remain for non-length cases.
            # V32 does not pre-split here: preserve the single-Chat success path.
            if root_budget.fits:
                try:
                    raw = _phase_call(
                        phase="core",
                        system_prompt=prompt.core_system_prompt,
                        build_user_prompt=prompt.build_core_user_prompt,
                        code_catalog_text=core_catalog,
                        recovery_retry=False,
                        max_completion_tokens=root_budget.max_completion_tokens,
                    )
                    candidate = _normalize_core(raw)
                except AIResponseTruncatedError as trunc_exc:
                    core_length_truncations += 1
                    logger.info(
                        "analysis core single-path truncated → adaptive "
                        "analysis_run_id=%s finish_reason=%s",
                        base_log.get("analysis_run_id"),
                        (trunc_exc.meta or {}).get("finish_reason"),
                    )
                    return _run_core_split_path(
                        root_budget=root_budget,
                        reason="single_path_length",
                        force_structural_split=True,
                    )
                except CorePromptOverBudgetError:
                    logger.info(
                        "analysis core single-path pre-chat over-budget → "
                        "adaptive analysis_run_id=%s",
                        base_log.get("analysis_run_id"),
                    )
                    return _run_core_split_path(
                        root_budget=root_budget,
                        reason="single_path_pre_chat_over_budget",
                    )

                if _core_needs_retry(candidate) and recovery_budget > 0:
                    recovery_budget -= 1
                    try:
                        raw = _phase_call(
                            phase="core",
                            system_prompt=prompt.core_system_prompt,
                            build_user_prompt=prompt.build_core_user_prompt,
                            code_catalog_text=core_catalog,
                            recovery_retry=True,
                            max_completion_tokens=root_budget.max_completion_tokens,
                        )
                        candidate = _normalize_core(raw)
                    except AIResponseTruncatedError as trunc_exc:
                        core_length_truncations += 1
                        logger.info(
                            "analysis core sparse-recovery truncated → "
                            "adaptive analysis_run_id=%s finish_reason=%s",
                            base_log.get("analysis_run_id"),
                            (trunc_exc.meta or {}).get("finish_reason"),
                        )
                        return _run_core_split_path(
                            root_budget=root_budget,
                            reason="sparse_recovery_length",
                            force_structural_split=True,
                        )
                    except CorePromptOverBudgetError:
                        return _run_core_split_path(
                            root_budget=root_budget,
                            reason="sparse_recovery_pre_chat_over_budget",
                        )
                used_core_adaptive_split = False
                return candidate

            return _run_core_split_path(
                root_budget=root_budget, reason="root_over_budget"
            )

        if precomputed_core is not None:
            # V31 assembly-failure fallback: reuse the already-validated CORE and
            # only spend the PROJECT LLM/token-count budget.
            core = precomputed_core.model_copy(update={"projects": []})
            used_core_adaptive_split = False
            logger.info(
                "analysis compact protocol analysis_run_id=%s "
                "precomputed_core_reuse=True project_llm_skipped=False",
                base_log.get("analysis_run_id"),
            )
        else:
            core = _run_core_adaptive()
            if _core_needs_retry(core):
                raise InsufficientCandidateError()
        logger.info(
            "analysis candidate quality run_id=%s phase=core compact_protocol=%s "
            "document_count=%s vlm_pages=%s empty=%s sparse=%s quality_score=%s "
            "skills=%s expertise=%s jobs=%s employment=%s education=%s "
            "certifications=%s projects=%s core_split_calls=%s "
            "used_adaptive_split=%s token_count_calls=%s "
            "core_length_truncations=%s core_presplit_applications=%s "
            "core_presplit_chunk_total=%s core_length_presplit=%s",
            base_log.get("analysis_run_id"),
            compact_tag,
            base_log.get("document_count"),
            vlm_pages,
            candidate_is_empty(core),
            candidate_is_sparse(
                core, documents=documents, source_char_count=source_char_count
            ),
            candidate_quality_score(core),
            len(core.skills),
            len(core.expertise),
            len(core.jobs),
            len(core.employment_history),
            len(core.education),
            len(core.certifications),
            len(core.projects),
            core_split_calls,
            used_core_adaptive_split,
            token_count_calls,
            core_length_truncations,
            core_presplit_applications,
            core_presplit_chunk_total,
            core_length_presplit,
        )

        if skip_projects:
            # V31 native-first success path: no PROJECT LLM / token-count.
            # Empty projects make project-relation root JOB/EXP supplement a no-op;
            # callers instrument the reduction numerically (no taxonomy inference).
            merged = core.model_copy(update={"projects": []})
            merged, root_rel_report = (
                supplement_root_job_exp_evidence_from_project_relations(
                    merged,
                    page_texts=page_texts,
                    allowed_documents=allowed_documents,
                )
            )
            logger.info(
                "analysis staged merge analysis_run_id=%s compact_protocol=%s "
                "core_skills=%s core_expertise=%s projects=%s llm_calls=%s "
                "doc_alias_count=%s project_llm_skipped=True "
                "root_rel_supplemented_jobs=%s root_rel_supplemented_expertise=%s "
                "root_rel_unresolved_jobs=%s root_rel_unresolved_expertise=%s "
                "core_jobs=%s core_job_quote_refs=%s "
                "core_expertise_count=%s core_expertise_quote_refs=%s",
                base_log.get("analysis_run_id"),
                compact_tag,
                len(merged.skills),
                len(merged.expertise),
                len(merged.projects),
                call_count,
                len(alias_to_id),
                root_rel_report.get("supplemented_jobs"),
                root_rel_report.get("supplemented_expertise"),
                root_rel_report.get("unresolved_jobs"),
                root_rel_report.get("unresolved_expertise"),
                len(merged.jobs),
                sum(len(j.source_refs or []) for j in merged.jobs),
                len(merged.expertise),
                sum(len(x.source_refs or []) for x in merged.expertise),
            )
            if candidate_needs_llm_retry(
                merged,
                documents=documents,
                source_char_count=source_char_count,
            ):
                raise InsufficientCandidateError()
            return merged

        def _split_project_body_prefer_boundaries(
            blocks: str, *, max_body_chars: int
        ) -> list[str]:
            """PROJECT-only body split: prefer newline/space over mid-token cuts."""
            text = blocks or ""
            marker = "content:\n"
            idx = text.find(marker)
            if idx < 0:
                return split_page_block_text(text, max_body_chars=max_body_chars)
            header = text[: idx + len(marker)]
            body = text[idx + len(marker) :]
            page_marker = ""
            if body.startswith("[PAGE "):
                page_line, sep, rest = body.partition("\n")
                if sep:
                    page_marker = f"{page_line}\n"
                    body = rest
            if len(body) <= max_body_chars:
                return [text]
            pieces: list[str] = []
            start = 0
            n = len(body)
            while start < n:
                end = min(start + max_body_chars, n)
                if end < n:
                    window = body[start:end]
                    cut = window.rfind("\n")
                    if cut < max(32, max_body_chars // 4):
                        cut = max(window.rfind(" "), window.rfind("\t"))
                    if cut >= max(32, max_body_chars // 4):
                        end = start + cut + 1
                piece = body[start:end]
                if piece:
                    pieces.append(piece)
                start = end if end > start else start + max_body_chars
            if len(pieces) <= 1:
                return split_page_block_text(text, max_body_chars=max_body_chars)
            return [f"{header}{page_marker}{piece}" for piece in pieces]

        def _subsplit_project_chunk(blocks: str) -> list[str]:
            parts = _subsplit_phase_chunk(blocks)
            if len(parts) > 1:
                return parts
            # PROJECTS may overflow its output reserve even with a short page.
            # The shared CORE splitter stops at 256 body characters, causing
            # PROJECTS to replay the same leaf with a larger output cap.
            # Make one smaller PROJECT-only split before that last resort.
            marker = "content:\n"
            idx = (blocks or "").find(marker)
            if idx < 0:
                return parts
            body = blocks[idx + len(marker) :]
            if body.startswith("[PAGE "):
                _page, _sep, body = body.partition("\n")
            if len(body) <= 160:
                return parts
            max_body = max(96, (len(body) + 1) // 2)
            finer = _split_project_body_prefer_boundaries(
                blocks, max_body_chars=max_body
            )
            if len(finer) > 1:
                logger.info(
                    "analysis project small leaf split analysis_run_id=%s "
                    "body_chars=%s chunk_count=%s",
                    base_log.get("analysis_run_id"),
                    len(body),
                    len(finer),
                )
                return finer
            return parts

        def _project_budget_for_blocks(
            blocks: str,
            *,
            recovery_retry: bool = False,
            split_depth: int = 0,
            chunk_index: int | None = None,
            force_recount: bool = False,
        ) -> PromptChatBudget:
            user_prompt = prompt.build_projects_user_prompt(
                code_catalog=projects_catalog,
                document_blocks=blocks,
                recovery_retry=recovery_retry,
            )
            return _count_prompt_budget(
                phase="projects",
                system_prompt=prompt.projects_system_prompt or "",
                user_prompt=user_prompt,
                output_reserve_ratio=self.settings.analysis_project_output_ratio,
                split_depth=split_depth,
                chunk_index=chunk_index,
                force_recount=force_recount,
            )

        def _extract_project_chunk(
            blocks: str,
            *,
            split_depth: int,
            chunk_index: int,
            recovery_retry: bool,
            page_recall: bool = False,
        ) -> ProfileCandidateDocument:
            """Extract one PROJECT chunk; shrink only on oversize/length."""
            nonlocal last_token_count

            def _shrink_and_retry(cause: Exception) -> ProfileCandidateDocument:
                max_depth = int(self.settings.analysis_project_split_max_depth)
                if split_depth >= max_depth:
                    raise InsufficientCandidateError() from cause
                parts = _subsplit_project_chunk(blocks)
                if len(parts) <= 1:
                    # An output-cap truncation is not an input-context overflow.
                    # When the body cannot be split further, permit ONE request
                    # with the extra verified context headroom, then fail closed.
                    # Never retry a generic provider failure or over-budget input.
                    residual = (
                        budget.context_window
                        - budget.prompt_tokens
                        - budget.safety_margin_tokens
                    )
                    if (
                        isinstance(cause, AIResponseTruncatedError)
                        and residual > budget.max_completion_tokens
                    ):
                        logger.info(
                            "analysis project output headroom retry "
                            "analysis_run_id=%s split_depth=%s chunk_index=%s "
                            "prior_output_tokens=%s residual_output_tokens=%s",
                            base_log.get("analysis_run_id"),
                            split_depth,
                            chunk_index,
                            budget.max_completion_tokens,
                            residual,
                        )
                        try:
                            raw = _phase_call(
                                phase="projects",
                                system_prompt=prompt.projects_system_prompt,
                                build_user_prompt=prompt.build_projects_user_prompt,
                                code_catalog_text=projects_catalog,
                                recovery_retry=recovery_retry,
                                document_blocks_override=blocks,
                                count_toward_staged_budget=False,
                                count_toward_project_split=True,
                                project_use_residual_output=True,
                                split_depth=split_depth,
                                chunk_index=chunk_index,
                            )
                            if recovery_retry and prompt.validate_projects_recovery_root:
                                _validate_projects_recovery_raw(raw)
                            return _normalize_projects(raw)
                        except AIProviderError as retry_exc:
                            meta = (
                                retry_exc.meta
                                if isinstance(retry_exc, AIResponseTruncatedError)
                                else {}
                            )
                            logger.warning(
                                "analysis project output headroom failed "
                                "analysis_run_id=%s split_depth=%s chunk_index=%s "
                                "error_type=%s finish_reason=%s "
                                "completion_tokens=%s",
                                base_log.get("analysis_run_id"),
                                split_depth,
                                chunk_index,
                                type(retry_exc).__name__,
                                meta.get("finish_reason"),
                                meta.get("completion_tokens"),
                            )
                            # Only an unsplittable, short, top-level V25 page
                            # with two explicit length truncations is eligible.
                            # Never use the truncated JSON or swallow provider,
                            # validation, token-count or call-cap failures.
                            body = blocks.partition("content:\n")[2]
                            if body.startswith("[PAGE "):
                                body = body.partition("\n")[2]
                            if (
                                partial_recovery is not None
                                and partial_recovery.record_short_leaf(
                                    first=cause, retry=retry_exc,
                                    chunk_index=chunk_index,
                                    body_chars=len(body.strip()),
                                    split_depth=split_depth,
                                    page_recall=page_recall,
                                )
                            ):
                                logger.warning(
                                    "analysis project partial short leaf "
                                    "analysis_run_id=%s chunk_index=%s body_chars=%s",
                                    base_log.get("analysis_run_id"), chunk_index,
                                    len(body.strip()),
                                )
                                return ProfileCandidateDocument()
                            raise InsufficientCandidateError() from retry_exc
                    raise InsufficientCandidateError() from cause
                nested: list[ProfileCandidateDocument] = []
                for sub_i, part in enumerate(parts):
                    nested.append(
                        _extract_project_chunk(
                            part,
                            split_depth=split_depth + 1,
                            chunk_index=sub_i,
                            recovery_retry=recovery_retry,
                        )
                    )
                return merge_project_chunk_candidates(
                    nested, document_type_by_id=document_type_by_id
                )

            try:
                budget = _project_budget_for_blocks(
                    blocks,
                    recovery_retry=recovery_retry,
                    split_depth=split_depth,
                    chunk_index=chunk_index,
                    force_recount=True,
                )
            except AIProviderError as exc:
                # Token-count 422/429/503/timeout/route-drift — not a size issue.
                raise InsufficientCandidateError() from exc

            if not budget.fits:
                logger.info(
                    "analysis project chunk over budget analysis_run_id=%s "
                    "split_depth=%s chunk_index=%s prompt_tokens=%s "
                    "context_window=%s",
                    base_log.get("analysis_run_id"),
                    split_depth,
                    chunk_index,
                    budget.prompt_tokens,
                    budget.context_window,
                )
                return _shrink_and_retry(
                    ProjectPromptOverBudgetError(
                        "project chunk exceeds token budget"
                    )
                )

            try:
                raw = _phase_call(
                    phase="projects",
                    system_prompt=prompt.projects_system_prompt,
                    build_user_prompt=prompt.build_projects_user_prompt,
                    code_catalog_text=projects_catalog,
                    recovery_retry=recovery_retry,
                    document_blocks_override=blocks,
                    count_toward_staged_budget=False,
                    count_toward_project_split=True,
                    split_depth=split_depth,
                    chunk_index=chunk_index,
                    precounted_budget=budget,
                )
                if recovery_retry and prompt.validate_projects_recovery_root:
                    _validate_projects_recovery_raw(raw)
                return _normalize_projects(raw)
            except AIResponseTruncatedError as trunc_exc:
                last_token_count = None
                logger.info(
                    "analysis project chunk truncated analysis_run_id=%s "
                    "split_depth=%s chunk_index=%s finish_reason=%s "
                    "deployment_id=%s route_id=%s routing_version=%s "
                    "context_window=%s",
                    base_log.get("analysis_run_id"),
                    split_depth,
                    chunk_index,
                    (trunc_exc.meta or {}).get("finish_reason"),
                    budget.deployment_id,
                    budget.route_id,
                    budget.routing_version,
                    budget.context_window,
                )
                return _shrink_and_retry(trunc_exc)
            except ProjectPromptOverBudgetError as over_exc:
                # count→chat race: recount observed over-budget → shrink.
                last_token_count = None
                return _shrink_and_retry(over_exc)
            except AIProviderError as prov_exc:
                # Generic timeout/5xx — fail closed, do not fan-out chunks.
                last_token_count = None
                raise InsufficientCandidateError() from prov_exc

        def _run_projects_split_path(
            *,
            root_budget: PromptChatBudget,
            reason: str,
            force_structural_split: bool = False,
            page_recall_chunks: list[str] | None = None,
        ) -> ProfileCandidateDocument:
            """Document/page(+bounded body) adaptive PROJECT path."""
            nonlocal used_project_adaptive_split
            used_project_adaptive_split = True
            logger.info(
                "analysis project adaptive split enter analysis_run_id=%s "
                "reason=%s context_window=%s prompt_tokens=%s "
                "force_structural_split=%s",
                base_log.get("analysis_run_id"),
                reason,
                root_budget.context_window,
                root_budget.prompt_tokens,
                force_structural_split,
            )
            if page_recall_chunks is not None:
                planned = page_recall_chunks
            else:
                try:
                    planned = plan_project_source_chunks(
                        aliased_blocks,
                        budget_for_blocks=lambda blocks: _project_budget_for_blocks(
                            blocks, recovery_retry=False, force_recount=True
                        ),
                    )
                except AIProviderError as exc:
                    # Token-count outage while planning — fail closed, no fan-out.
                    raise InsufficientCandidateError() from exc
            # length-driven escalate may still "fit" by token-count; force
            # document/page partition so we do not re-chat the same full source.
            if force_structural_split and len(planned) <= 1:
                docs = split_document_blocks(aliased_blocks)
                if len(docs) > 1:
                    planned = docs
                else:
                    pages = split_block_by_pages(aliased_blocks)
                    if len(pages) > 1:
                        planned = pages
            # A planner with more chunks than the call cap cannot complete.
            # Fail before making expensive partial PROJECT LLM calls.
            max_calls = int(self.settings.analysis_project_split_max_calls)
            if len(planned) > max_calls:
                logger.warning(
                    "analysis project planned chunks exceed call cap "
                    "analysis_run_id=%s planned_chunks=%s max_calls=%s",
                    base_log.get("analysis_run_id"),
                    len(planned),
                    max_calls,
                )
                raise InsufficientCandidateError()
            logger.info(
                "analysis project adaptive split analysis_run_id=%s "
                "chunk_count=%s context_window=%s prompt_tokens=%s "
                "requested_output_tokens=%s",
                base_log.get("analysis_run_id"),
                len(planned),
                root_budget.context_window,
                root_budget.prompt_tokens,
                root_budget.output_reserve_tokens,
            )
            chunk_docs: list[ProfileCandidateDocument] = []
            for idx, chunk_blocks in enumerate(planned):
                chunk_docs.append(
                    _extract_project_chunk(
                        chunk_blocks,
                        split_depth=0,
                        chunk_index=idx,
                        recovery_retry=False,
                        page_recall=page_recall_chunks is not None,
                    )
                )
            merged_projects = merge_project_chunk_candidates(
                chunk_docs, document_type_by_id=document_type_by_id
            )
            if (
                partial_recovery is not None
                and partial_recovery.partial
                and not partial_recovery.has_evidenced_project(merged_projects)
            ):
                raise InsufficientCandidateError()
            return merged_projects

        def _run_projects_adaptive() -> ProfileCandidateDocument:
            nonlocal used_project_adaptive_split, recovery_budget
            _refresh_capabilities(reason="projects_phase")
            try:
                root_budget = _project_budget_for_blocks(
                    aliased_blocks, recovery_retry=False, force_recount=True
                )
            except AIProviderError as exc:
                raise InsufficientCandidateError() from exc
            # v25 only: on rich, bounded multi-page sources, extract per page
            # regardless of whole-source budget fit. Even a complete JSON can
            # silently omit independent rows, and an over-budget whole source
            # should still use the same bounded page recall. Each chunk is
            # independently token-budgeted; over-cap sources retain the
            # previous single/adaptive paths.
            if (
                prompt.project_page_recall_split
                and source_char_count >= _SPARSE_MIN_SOURCE_CHARS
                and _documents_are_rich_profile_type(documents)
            ):
                page_chunks = plan_project_recall_page_chunks(
                    aliased_blocks,
                    max_chunks=int(self.settings.analysis_project_split_max_calls),
                )
                if page_chunks is not None:
                    logger.info(
                        "analysis v25 project page recall analysis_run_id=%s "
                        "page_chunks=%s",
                        base_log.get("analysis_run_id"),
                        len(page_chunks),
                    )
                    return _run_projects_split_path(
                        root_budget=root_budget,
                        reason="v25_bounded_page_recall",
                        page_recall_chunks=page_chunks,
                    )

            # Budget-fit → try single PROJECT first pass. length / pre-chat
            # over-budget escalate to adaptive split (no full-source recovery).
            # Sparse/validation recovery semantics remain for non-length cases.
            if root_budget.fits:
                try:
                    raw = _phase_call(
                        phase="projects",
                        system_prompt=prompt.projects_system_prompt,
                        build_user_prompt=prompt.build_projects_user_prompt,
                        code_catalog_text=projects_catalog,
                        recovery_retry=False,
                        max_completion_tokens=root_budget.max_completion_tokens,
                    )
                    candidate = _normalize_projects(raw)
                except AIResponseTruncatedError as trunc_exc:
                    logger.info(
                        "analysis project single-path truncated → adaptive "
                        "analysis_run_id=%s finish_reason=%s",
                        base_log.get("analysis_run_id"),
                        (trunc_exc.meta or {}).get("finish_reason"),
                    )
                    return _run_projects_split_path(
                        root_budget=root_budget,
                        reason="single_path_length",
                        force_structural_split=True,
                    )
                except ProjectPromptOverBudgetError:
                    logger.info(
                        "analysis project single-path pre-chat over-budget → "
                        "adaptive analysis_run_id=%s",
                        base_log.get("analysis_run_id"),
                    )
                    return _run_projects_split_path(
                        root_budget=root_budget,
                        reason="single_path_pre_chat_over_budget",
                    )

                if _projects_needs_retry(candidate) and recovery_budget > 0:
                    recovery_budget -= 1
                    try:
                        raw = _phase_call(
                            phase="projects",
                            system_prompt=prompt.projects_system_prompt,
                            build_user_prompt=prompt.build_projects_user_prompt,
                            code_catalog_text=projects_catalog,
                            recovery_retry=True,
                            max_completion_tokens=root_budget.max_completion_tokens,
                        )
                        if prompt.validate_projects_recovery_root:
                            _validate_projects_recovery_raw(raw)
                        candidate = _normalize_projects(raw)
                    except AIResponseTruncatedError as trunc_exc:
                        logger.info(
                            "analysis project sparse-recovery truncated → "
                            "adaptive analysis_run_id=%s finish_reason=%s",
                            base_log.get("analysis_run_id"),
                            (trunc_exc.meta or {}).get("finish_reason"),
                        )
                        return _run_projects_split_path(
                            root_budget=root_budget,
                            reason="sparse_recovery_length",
                            force_structural_split=True,
                        )
                    except ProjectPromptOverBudgetError:
                        return _run_projects_split_path(
                            root_budget=root_budget,
                            reason="sparse_recovery_pre_chat_over_budget",
                        )
                used_project_adaptive_split = False
                return candidate

            return _run_projects_split_path(
                root_budget=root_budget, reason="root_over_budget"
            )

        # V43: only V25 with fully bound V42 native DOCX authority can opt in.
        # Plan before making any classification chat calls. Structural limits
        # may retain the V42 path; once selected, failures never re-run PROJECT.
        native_relation_batches = None
        if (
            native_docx_authority is not None
            and getattr(self.settings, "analysis_docx_native_relations_enabled", False)
        ):
            try:
                native_relation_batches = plan_relation_batches(
                    (b.row for b in native_docx_authority.rows),
                    max_batches=min(MAX_BATCHES, int(self.settings.analysis_project_split_max_calls)),
                )
            except RowRelationProtocolError:
                logger.info(
                    "analysis native row relations planning fallback run_id=%s",
                    base_log.get("analysis_run_id"),
                )

        native_relations_catalog = ""
        if native_relation_batches is not None:
            native_relations_catalog = self._format_code_catalog(
                [c for c in codes if catalog_map.get(c.code) == (c.code_type, True)
                 and c.is_active],
                aliases, code_types=("JOB", "EXP", "BIZ", "CUSTOMER_TYPE"),
            )
            # Exact token planning may split only between complete source rows.
            # Recount immediately before each Chat via _phase_call; the plan
            # is not a lease on the gateway route.
            planned = []
            pending = list(native_relation_batches)
            max_batches = min(MAX_BATCHES, int(self.settings.analysis_project_split_max_calls))
            try:
                while pending:
                    batch = pending.pop(0)
                    user_prompt = build_relations_user_prompt(
                        code_catalog=native_relations_catalog,
                        document_blocks=serialize_relation_batch(batch),
                    )
                    budget = _count_prompt_budget(
                        phase="projects",
                        system_prompt=RELATIONS_SYSTEM_PROMPT,
                        user_prompt=user_prompt,
                        output_reserve_ratio=self.settings.analysis_project_output_ratio,
                        force_recount=True,
                    )
                    if budget.fits:
                        planned.append(batch)
                    elif len(batch) > 1:
                        middle = len(batch) // 2
                        pending[0:0] = [batch[:middle], batch[middle:]]
                    else:
                        raise RowRelationProtocolError("single native row exceeds token budget")
                    if len(planned) + len(pending) > max_batches:
                        raise RowRelationProtocolError("native token plan exceeds call cap")
                native_relation_batches = tuple(planned)
            except RowRelationProtocolError:
                # No native classification Chat has happened yet.
                native_relation_batches = None
                logger.info(
                    "analysis native row relations token-plan fallback run_id=%s",
                    base_log.get("analysis_run_id"),
                )
            except AIProviderError as exc:
                # Provider/token-count outage is not a reason to fan out.
                raise InsufficientCandidateError() from exc

        if native_relation_batches is not None and native_docx_authority is not None:
            def _classify_batch(blocks: str, index: int) -> dict[str, Any]:
                # Reuse PROJECT pre-chat exact token budget and existing call cap.
                # No residual retry or fallback to full-document extraction.
                return _phase_call(
                    phase="projects",
                    system_prompt=RELATIONS_SYSTEM_PROMPT,
                    build_user_prompt=build_relations_user_prompt,
                    code_catalog_text=native_relations_catalog,
                    recovery_retry=False,
                    document_blocks_override=blocks,
                    count_toward_staged_budget=False,
                    count_toward_project_split=True,
                    chunk_index=index,
                )

            # Count only server-defined reasons. No response text, row IDs,
            # code values or evidence fragments in diagnostics.
            relation_recovery_counts: dict[str, int] = {}
            recovered_batches = 0

            def _record_relation_diagnostics(index: int, counts: dict[str, int]) -> None:
                nonlocal recovered_batches
                if not counts:
                    return
                recovered_batches += 1
                for reason, count in counts.items():
                    relation_recovery_counts[reason] = relation_recovery_counts.get(reason, 0) + count
                logger.warning(
                    "analysis native row relation response recovered run_id=%s "
                    "batch=%s counts=%s",
                    base_log.get("analysis_run_id"), index, counts,
                )

            try:
                classifications = classify_native_batches(
                    native_relation_batches, call=_classify_batch,
                    on_diagnostics=_record_relation_diagnostics,
                )
                projects_doc = assemble_row_relations(
                    native_docx_authority, classifications,
                    catalog=catalog_map, codes=codes, aliases=aliases,
                    page_texts=page_texts, allowed_documents=allowed_documents,
                    max_quote_chars=int(self.settings.analysis_max_quote_chars),
                )
            except (RowRelationProtocolError, AIProviderError, ProjectPromptOverBudgetError) as exc:
                logger.warning(
                    "analysis native row relations failed run_id=%s error_type=%s calls=%s",
                    base_log.get("analysis_run_id"), type(exc).__name__, project_split_calls,
                )
                raise InsufficientCandidateError() from exc
            logger.info(
                "analysis native row relations run_id=%s mode=V43_ROW_RELATIONS "
                "batches=%s project_calls=%s rows=%s jobs=%s skills=%s expertise=%s "
                "business_domains=%s customer_types=%s "
                "response_status=%s recovered_batches=%s recovery_counts=%s",
                base_log.get("analysis_run_id"), len(native_relation_batches),
                project_split_calls, len(projects_doc.projects),
                sum(len(p.jobs) for p in projects_doc.projects),
                sum(len(p.skills) for p in projects_doc.projects),
                sum(len(p.expertise) for p in projects_doc.projects),
                sum(len(p.business_domains) for p in projects_doc.projects),
                sum(len(p.customer_types) for p in projects_doc.projects),
                "RECOVERED_RESPONSE" if recovered_batches else "COMPLETE_RESPONSE",
                recovered_batches, relation_recovery_counts,
            )
        else:
            projects_doc = _run_projects_adaptive()
            if native_docx_authority is not None:
                raw_project_count = len(projects_doc.projects)
                projects_doc = native_docx_authority.assemble(projects_doc)
                logger.info(
                    "analysis docx native inventory assembly run_id=%s llm_projects=%s "
                    "native_projects=%s review_rows=%s",
                    base_log.get("analysis_run_id"), raw_project_count,
                    len(projects_doc.projects), len(native_docx_authority.review_indexes()),
                )
        document_extension_by_id = {
            str(doc.id): str(doc.extension or "").lower().lstrip(".")
            for doc in documents
            if getattr(doc, "extension", None)
        }
        if prompt.project_page_recall_split and native_docx_authority is None:
            projects_doc, kosa_recall = supplement_kosa_table_projects(
                projects_doc,
                page_texts=page_texts,
                document_type_by_id=document_type_by_id,
            )
            logger.info(
                "analysis v25 kosa table project recall analysis_run_id=%s "
                "table_rows=%s matched_rows=%s supplemented_rows=%s",
                base_log.get("analysis_run_id"),
                kosa_recall["table_rows"],
                kosa_recall["matched_rows"],
                kosa_recall["supplemented_rows"],
            )
        logger.info(
            "analysis candidate quality run_id=%s phase=projects "
            "compact_protocol=%s document_count=%s vlm_pages=%s project_count=%s "
            "project_split_calls=%s used_adaptive_split=%s token_count_calls=%s",
            base_log.get("analysis_run_id"),
            compact_tag,
            base_log.get("document_count"),
            vlm_pages,
            len(projects_doc.projects),
            project_split_calls,
            used_project_adaptive_split,
            token_count_calls,
        )

        # v20: bounded PROJECT recall second-pass only on single-path budget fit.
        # Adaptive split already covers documents/pages; do not re-run full-source
        # second-pass (would reintroduce context overflow).
        project_recall_second_pass = 0
        project_first_count = len(projects_doc.projects)
        project_second_count = 0
        project_supplemented = 0
        if (
            native_docx_authority is None
            and (not used_project_adaptive_split)
            and prompt.recover_project_recall_second_pass
            and recovery_budget > 0
            and call_count < 3
            and source_char_count >= _SPARSE_MIN_SOURCE_CHARS
            and _documents_are_rich_profile_type(documents)
        ):
            recovery_budget -= 1
            project_recall_second_pass = 1
            try:
                raw_second = _phase_call(
                    phase="projects",
                    system_prompt=prompt.projects_system_prompt,
                    build_user_prompt=prompt.build_projects_user_prompt,
                    code_catalog_text=projects_catalog,
                    recovery_retry=True,
                )
                if prompt.validate_projects_recovery_root:
                    _validate_projects_recovery_raw(raw_second)
                second_doc = _normalize_projects(raw_second)
                project_second_count = len(second_doc.projects)
                projects_doc, project_supplemented = (
                    supplement_projects_from_second_pass(projects_doc, second_doc)
                )
            except (
                AIResponseTruncatedError,
                AIResponseValidationError,
                InsufficientCandidateError,
                AIProviderError,
            ):
                # Fail closed: keep first-pass projects unchanged.
                project_second_count = 0
                project_supplemented = 0
        logger.info(
            "analysis project recall second pass analysis_run_id=%s "
            "project_recall_second_pass=%s project_first_count=%s "
            "project_second_count=%s project_supplemented=%s "
            "project_union_count=%s llm_calls=%s used_adaptive_split=%s",
            base_log.get("analysis_run_id"),
            project_recall_second_pass,
            project_first_count,
            project_second_count,
            project_supplemented,
            len(projects_doc.projects),
            call_count,
            used_project_adaptive_split,
        )

        # After second-pass (or when it is skipped): re-validate DOCX career /
        # resume project tables so employment fakes cannot reappear. No LLM.
        if prompt.project_page_recall_split and native_docx_authority is None:
            projects_doc, docx_recall = supplement_docx_career_table_projects(
                projects_doc,
                page_texts=page_texts,
                document_type_by_id=document_type_by_id,
                document_extension_by_id=document_extension_by_id,
            )
            logger.info(
                "analysis v39 docx career table project recall "
                "analysis_run_id=%s table_rows=%s matched_rows=%s "
                "supplemented_rows=%s corrected_titles=%s "
                "dropped_employment_fakes=%s after_second_pass=%s",
                base_log.get("analysis_run_id"),
                docx_recall["table_rows"],
                docx_recall["matched_rows"],
                docx_recall["supplemented_rows"],
                docx_recall["corrected_titles"],
                docx_recall["dropped_employment_fakes"],
                project_recall_second_pass,
            )

        merged = core.model_copy(update={"projects": list(projects_doc.projects)})
        merged, root_rel_report = supplement_root_job_exp_evidence_from_project_relations(
            merged,
            page_texts=page_texts,
            allowed_documents=allowed_documents,
        )
        logger.info(
            "analysis staged merge analysis_run_id=%s compact_protocol=%s "
            "core_skills=%s core_expertise=%s projects=%s llm_calls=%s "
            "doc_alias_count=%s "
            "root_rel_supplemented_jobs=%s root_rel_supplemented_expertise=%s "
            "root_rel_unresolved_jobs=%s root_rel_unresolved_expertise=%s",
            base_log.get("analysis_run_id"),
            compact_tag,
            len(merged.skills),
            len(merged.expertise),
            len(merged.projects),
            call_count,
            len(alias_to_id),
            root_rel_report.get("supplemented_jobs"),
            root_rel_report.get("supplemented_expertise"),
            root_rel_report.get("unresolved_jobs"),
            root_rel_report.get("unresolved_expertise"),
        )
        if candidate_needs_llm_retry(
            merged,
            documents=documents,
            source_char_count=source_char_count,
        ):
            raise InsufficientCandidateError()
        return merged

    def _persist_vlm_transcriptions(
        self,
        transcriptions: list[VLMPageTranscription],
        *,
        analysis_run_id: UUID,
        expected_started_at: datetime | None,
    ) -> None:
        """Write successful VLM page text and re-ensure DocumentChunk sync jobs.

        Failures propagate to ``run_analysis`` so analysis does not reach
        REVIEWING without persisting acquired VLM text. Already-committed page
        text is not rolled back if LLM fails later.
        """
        if not transcriptions:
            return

        # The row lock spans page/chunk persistence and its commit. A delayed
        # worker must not write any page after recovery or a newer claim.
        lock_current_attempt(self.db, analysis_run_id, expected_started_at)
        persisted = 0
        skipped = 0
        group_ids: set[UUID] = set()
        for item in transcriptions:
            updated = self.repo.try_update_page_vlm_transcription(
                document_id=item.document_id,
                page_no=item.page_no,
                expected_extracted_text=item.expected_extracted_text,
                expected_extraction_method=item.expected_extraction_method,
                expected_layout_json=item.expected_layout_json,
                persisted_text=item.persisted_text,
                extraction_method=item.extraction_method,
                layout_json=item.layout_json,
            )
            if not updated:
                skipped += 1
                logger.info(
                    "vlm page persist skipped analysis_run_id=%s document_id=%s "
                    "page_no=%s",
                    analysis_run_id,
                    item.document_id,
                    item.page_no,
                )
                continue
            persisted += 1
            group_id = self.repo.get_document_group_id(item.document_id)
            if group_id is not None:
                group_ids.add(group_id)

        sync = DocumentChunkSyncService(self.db)
        for group_id in sorted(group_ids, key=str):
            sync.ensure_sync_job(group_id)

        self.db.commit()
        logger.info(
            "vlm page persist analysis_run_id=%s persisted=%s skipped=%s "
            "groups=%s vlm_pages=%s",
            analysis_run_id,
            persisted,
            skipped,
            len(group_ids),
            len(transcriptions),
        )

    def _claim_and_snapshot(self, run_id: UUID) -> _RunContext | str:
        claimed = self.repo.try_claim_analysis(run_id)
        if claimed is None:
            existing = self.repo.get_run(run_id)
            if existing is None:
                self.db.rollback()
                return "NOT_FOUND"
            status = existing.status
            self.db.rollback()
            return status

        doc_ids = self.repo.list_run_document_ids(run_id)
        doc_rows = self.repo.list_documents_by_ids(doc_ids)
        documents: list[DocumentSnapshot] = []
        for document, group, type_name in doc_rows:
            pages = self.repo.list_document_pages(document.id)
            documents.append(
                DocumentSnapshot(
                    id=document.id,
                    original_filename=document.original_filename,
                    extension=document.extension,
                    mime_type=document.mime_type,
                    storage_key=document.storage_key,
                    preview_storage_key=document.preview_storage_key,
                    document_type_code=group.document_type_code,
                    document_type_name=type_name,
                    version_no=document.version_no,
                    person_id=group.person_id,
                    pages=[
                        PageSnapshot(
                            page_no=p.page_no,
                            extracted_text=p.extracted_text,
                            layout_json=p.layout_json,
                            extraction_method=p.extraction_method,
                        )
                        for p in pages
                    ],
                )
            )

        codes = self.repo.list_active_codes()
        catalog = tuple((c.code, c.code_type, bool(c.is_active)) for c in codes)
        aliases = self.repo.list_aliases_for_codes([c.code for c in codes])
        catalog_text = self._format_code_catalog(codes, aliases)

        # Release row lock before Storage / VLM / LLM work.
        self.db.commit()
        return _RunContext(
            run_id=run_id,
            person_id=claimed.person_id,
            base_profile_version=claimed.base_profile_version,
            prompt_version=claimed.prompt_version,
            schema_version=claimed.schema_version,
            documents=tuple(documents),
            catalog=catalog,
            code_catalog_text=catalog_text,
            started_at=claimed.started_at,
        )

    def _format_code_catalog(
        self,
        codes: list,
        aliases: dict[str, list[str]] | None = None,
        *,
        code_types: tuple[str, ...] | frozenset[str] | None = None,
    ) -> str:
        return format_code_catalog(
            codes,
            aliases,
            max_chars=int(self.settings.analysis_code_context_max_chars),
            code_types=code_types,
        )

    def _persist_reviewing(
        self,
        run_id: UUID,
        *,
        candidate: ProfileCandidateDocument,
        specs: list[DiffSpec],
        actor_user_id: UUID | None,
        source_first_fallback: str | None = None,
        expected_started_at: datetime | None,
        project_partial: dict[str, Any] | None = None,
        native_docx_metadata: dict[str, Any] | None = None,
    ) -> str:
        run = lock_current_attempt(self.db, run_id, expected_started_at)

        prior_prompt_version = run.prompt_version
        if source_first_fallback is not None:
            if prior_prompt_version not in {
                SOURCE_FIRST_V30_PROMPT_VERSION,
                SOURCE_FIRST_V31_PROMPT_VERSION,
                SOURCE_FIRST_V32_PROMPT_VERSION,
            }:
                raise ValueError("SOURCE_FIRST_FALLBACK_PROMPT_VERSION_MISMATCH")
            # These Source-First variants still use v25 CORE/PROJECTS prompts.
            # Record the actual fallback contract, not the evolving default.
            run.prompt_version = V25_PROFILE_PROMPT_VERSION
        confidence = candidate.analysis.overall_confidence
        self.repo.replace_diffs(run_id, [s.to_persist_dict() for s in specs])
        candidate_json = candidate.to_storage_dict()
        # Server-owned diagnostic, deliberately outside the LLM candidate
        # schema. Normalizations of raw LLM output cannot create this key.
        if project_partial is not None:
            candidate_json["project_analysis_partial"] = project_partial
        if native_docx_metadata is not None:
            candidate_json["docx_native_project_inventory"] = native_docx_metadata
        self.repo.mark_reviewing(
            run,
            candidate_json=candidate_json,
            overall_confidence=confidence,
        )
        self.repo.add_audit(
            action_type="ANALYSIS_REVIEWING",
            actor_user_id=actor_user_id,
            target_id=run_id,
            after={
                "status": "REVIEWING",
                "diff_count": len(specs),
                "overall_confidence": float(confidence) if confidence is not None else None,
                **({"project_analysis_partial": project_partial} if project_partial is not None else {}),
                **({
                    "docx_native_project_inventory": {
                        "mode": native_docx_metadata["mode"],
                        "row_count": native_docx_metadata["row_count"],
                        "review_row_count": native_docx_metadata["review_row_count"],
                    },
                } if native_docx_metadata is not None else {}),
                "source_first_v30_fallback_class": (
                    source_first_fallback
                    if prior_prompt_version == SOURCE_FIRST_V30_PROMPT_VERSION
                    else None
                ),
                "source_first_v31_fallback_class": (
                    source_first_fallback
                    if prior_prompt_version == SOURCE_FIRST_V31_PROMPT_VERSION
                    else None
                ),
                "source_first_v32_fallback_class": (
                    source_first_fallback
                    if prior_prompt_version == SOURCE_FIRST_V32_PROMPT_VERSION
                    else None
                ),
            },
        )
        self.db.commit()
        return "REVIEWING"

    def _fail_run(
        self, run_id: UUID, exc: Exception, *, actor_user_id: UUID | None,
        expected_started_at: datetime | None,
    ) -> str:
        try:
            run = lock_current_attempt(self.db, run_id, expected_started_at)
        except AnalysisAttemptSuperseded as stale:
            self.db.rollback()
            return stale.status
        if isinstance(exc, InsufficientCandidateError):
            message = InsufficientCandidateError.USER_MESSAGE
        elif isinstance(exc, AIResponseValidationError):
            message = "AI response validation failed"
        elif isinstance(exc, AIProviderError):
            message = "AI provider error"
        else:
            message = "analysis failed"
        self.repo.mark_failed(run, message)
        self.repo.add_audit(
            action_type="ANALYSIS_FAILED",
            actor_user_id=actor_user_id,
            target_id=run_id,
            after={"status": "FAILED", "error": message},
        )
        self.db.commit()
        return "FAILED"

    # ------------------------------------------------------------------- list

    def list_analyses(
        self,
        *,
        status: str | None = None,
        person_id: UUID | None = None,
        sort: str = "created_desc",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[AnalysisListItem], PageMeta]:
        rows, total = self.repo.list_runs(
            status=status,
            person_id=person_id,
            sort=sort,
            page=page,
            page_size=page_size,
        )
        items: list[AnalysisListItem] = []
        for run in rows:
            items.append(self._to_list_item(run))
        total_pages = math.ceil(total / page_size) if page_size else 0
        return items, PageMeta(
            page=page, page_size=page_size, total=total, total_pages=total_pages
        )

    def get_analysis(self, analysis_id: UUID) -> AnalysisDetail:
        run = self.repo.get_run(analysis_id)
        if run is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")
        return self._to_detail(run)

    def list_diffs(
        self,
        analysis_id: UUID,
        *,
        change_types: str | None = None,
        review_status: str | None = None,
        entity_type: str | None = None,
    ) -> list[DiffItemResponse]:
        run = self.repo.get_run(analysis_id)
        if run is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")
        parsed_types = None
        if change_types:
            parsed_types = [p.strip().upper() for p in change_types.split(",") if p.strip()]
        rows = self.repo.list_diffs(
            analysis_id,
            change_types=parsed_types,
            review_status=review_status,
            entity_type=entity_type,
        )
        linked_by_diff: dict[UUID, list[EvidenceLite]] = {}
        if rows:
            from app.modules.evidence.repository import EvidenceRepository

            by_diff = EvidenceRepository(self.db).list_evidence_by_diff_ids(
                [row.id for row in rows]
            )
            linked_by_diff = {
                diff_id: [
                    EvidenceLite(
                        id=ev.id,
                        document_id=ev.document_id,
                        page_no=ev.page_no,
                        quote_text=ev.quote_text,
                    )
                    for ev in evidences
                ]
                for diff_id, evidences in by_diff.items()
            }

        # CONFIRMED: materialized AnalysisDiffEvidence only (no source_refs fallback).
        if run.status == "CONFIRMED":
            return [
                self._to_diff_response(row, evidence_map=linked_by_diff)
                for row in rows
            ]

        # REVIEWING (and other non-CONFIRMED): linked Evidence + source_refs fallback.
        return [
            self._to_diff_response(
                row,
                linked_evidence=linked_by_diff.get(row.id, []),
            )
            for row in rows
        ]

    # ----------------------------------------------------------------- review

    def review_diff(
        self,
        analysis_id: UUID,
        diff_id: UUID,
        payload: DiffDecisionRequest,
        actor_user_id: UUID,
    ) -> DiffItemResponse:
        run = self.repo.get_run(analysis_id, for_update=True)
        if run is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")
        if run.status != "REVIEWING":
            raise AnalysisStateConflictError(
                f"상태가 {run.status}인 분석은 검토할 수 없습니다."
            )

        diff = self.repo.get_diff(diff_id, for_update=True)
        if diff is None or diff.analysis_run_id != analysis_id:
            raise NotFoundError("Diff를 찾을 수 없습니다.")

        self._apply_decision(run, diff, payload, actor_user_id)
        self.repo.add_audit(
            action_type="ANALYSIS_DIFF_REVIEW",
            actor_user_id=actor_user_id,
            target_type="ANALYSIS_DIFF_ITEM",
            target_id=diff.id,
            after={"review_status": diff.review_status},
            metadata={
                "analysis_run_id": str(analysis_id),
                "person_id": str(run.person_id),
            },
        )
        self.db.commit()
        return self._to_diff_response(diff)

    def bulk_review(
        self,
        analysis_id: UUID,
        payload: BulkDiffRequest,
        actor_user_id: UUID,
    ) -> list[DiffItemResponse]:
        run = self.repo.get_run(analysis_id, for_update=True)
        if run is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")
        if run.status != "REVIEWING":
            raise AnalysisStateConflictError(
                f"상태가 {run.status}인 분석은 검토할 수 없습니다."
            )

        if payload.review_status not in {"ACCEPTED", "REJECTED", "PENDING"}:
            raise ValidationAppError(
                "일괄 검토는 ACCEPTED, REJECTED 또는 PENDING만 지원합니다."
            )

        # Validate all selected diffs first — no partial apply. In explicit
        # simple-review mode, earlier decisions may be replaced and SAME is
        # informational only. Legacy requests retain the stricter guards.
        locked: list[AnalysisDiffItem] = []
        for diff_id in payload.diff_ids:
            diff = self.repo.get_diff(diff_id, for_update=True)
            if diff is None or diff.analysis_run_id != analysis_id:
                raise NotFoundError(f"Diff를 찾을 수 없습니다: {diff_id}")
            if payload.simple_review:
                if diff.change_type == "SAME":
                    raise ValidationAppError("SAME 항목은 검토 대상이 아닙니다.")
            elif payload.review_status == "PENDING":
                if diff.review_status in {"PENDING", "MERGED", "SAME"}:
                    raise AnalysisStateConflictError(
                        "일괄 결정 취소는 승인/수정/반려된 Diff만 지원합니다."
                    )
            elif diff.review_status != "PENDING":
                raise AnalysisStateConflictError(
                    "이미 결정된 Diff가 포함되어 일괄 검토할 수 없습니다."
                )
            locked.append(diff)

        if payload.review_status == "ACCEPTED" and not payload.simple_review:
            from app.modules.evidence.repository import EvidenceRepository

            evidence_by_diff = EvidenceRepository(self.db).list_evidence_by_diff_ids(
                [d.id for d in locked]
            )
            for diff in locked:
                if (
                    diff.change_type in {"CONFLICT", "REVIEW"}
                    and not payload.allow_conflict_review
                ):
                    raise ValidationAppError(
                        "CONFLICT/REVIEW 일괄 승인에는 별도 확인이 필요합니다."
                    )
                if (
                    diff.entity_type == "PROJECT"
                    and diff.change_type == "REVIEW"
                    and diff.field_name is None
                    and re.fullmatch(r"projects\[\d+\]", diff.candidate_path or "")
                ):
                    raise ValidationAppError(
                        "프로젝트 병합 가능성이 있는 REVIEW는 단건으로 검토해 주세요."
                    )
                if (
                    diff.change_type in {"CONFLICT", "REVIEW"}
                    and not diff_has_original_evidence(
                        new_value=diff.new_value,
                        evidence=evidence_by_diff.get(diff.id, []),
                    )
                ):
                    raise ValidationAppError(
                        "원문 근거가 없는 CONFLICT/REVIEW는 단건으로 검토해 주세요."
                    )
                if is_ungrounded_new_diff(
                    change_type=diff.change_type,
                    new_value=diff.new_value,
                    evidence=evidence_by_diff.get(diff.id, []),
                ):
                    raise ValidationAppError(
                        "원문 근거가 없는 신규 항목이 포함되어 일괄 승인할 수 "
                        "없습니다. 해당 항목을 제외하거나 단건으로 검토해 주세요."
                    )
                date_issues = _review_date_issues(diff, status="ACCEPTED")
                if date_issues:
                    from app.core.exceptions import ConfirmValidationError

                    raise ConfirmValidationError(
                        "승인할 수 없는 날짜가 있습니다:\n" + "\n".join(date_issues)
                    )

        results: list[DiffItemResponse] = []
        for diff in locked:
            if payload.simple_review and diff.review_status != "PENDING":
                # Clear old MODIFIED/MERGED values before replacing the choice.
                diff.review_status = "PENDING"
                diff.decided_value = None
                diff.decided_by = None
                diff.decided_at = None
            decision = DiffDecisionRequest(review_status=payload.review_status)
            self._apply_decision(
                run, diff, decision, actor_user_id,
                allow_unverified_accept=payload.simple_review,
            )
            results.append(self._to_diff_response(diff))

        self.repo.add_audit(
            action_type="ANALYSIS_DIFF_BULK_REVIEW",
            actor_user_id=actor_user_id,
            target_type="ANALYSIS_RUN",
            target_id=analysis_id,
            after={
                "review_status": payload.review_status,
                "diff_ids": [str(i) for i in payload.diff_ids],
                "allow_conflict_review": payload.allow_conflict_review,
                "simple_review": payload.simple_review,
            },
            metadata={
                "analysis_run_id": str(analysis_id),
                "person_id": str(run.person_id),
            },
        )
        self.db.commit()
        return results

    def _apply_decision(
        self,
        run: AnalysisRun,
        diff: AnalysisDiffItem,
        payload: DiffDecisionRequest,
        actor_user_id: UUID,
        *,
        allow_unverified_accept: bool = False,
    ) -> None:
        from datetime import UTC, datetime

        status = payload.review_status
        if status == "PENDING":
            if diff.review_status == "PENDING":
                return
            if diff.review_status == "MERGED":
                raise ValidationAppError("병합 결정은 취소할 수 없습니다.")
            diff.review_status = "PENDING"
            diff.decided_value = None
            diff.decided_by = None
            diff.decided_at = None
            self.db.add(diff)
            self.db.flush()
            return

        if diff.review_status != "PENDING":
            raise AnalysisStateConflictError(
                "이미 결정된 Diff는 먼저 결정 취소 후 다시 검토해 주세요."
            )

        expected_code_type = _code_mapping_expected_type(diff)
        decision_value = payload.decided_value if status == "MODIFIED" else diff.new_value
        if status in {"ACCEPTED", "MODIFIED"} and expected_code_type is not None and not (
            status == "ACCEPTED" and allow_unverified_accept
        ):
            code = _extract_candidate_code(decision_value)
            if not code:
                raise ValidationAppError(
                    f"{expected_code_type} 코드가 매핑되지 않은 항목은 승인할 수 없습니다. "
                    "코드를 지정하거나 반려해 주세요."
                )
            active_codes = {
                row.code
                for row in self.repo.list_active_codes([expected_code_type])
            }
            if code not in active_codes:
                raise ValidationAppError(
                    f"유효한 {expected_code_type} 코드를 지정해 주세요: {code}"
                )

        if status == "MODIFIED" and payload.decided_value is None:
            raise ValidationAppError("MODIFIED에는 decided_value가 필요합니다.")
        if status in {"ACCEPTED", "MODIFIED"} and not (
            status == "ACCEPTED" and allow_unverified_accept
        ):
            from app.core.exceptions import ConfirmValidationError

            date_issues = _review_date_issues(
                diff,
                status=status,
                decided_value=payload.decided_value,
            )
            if date_issues:
                raise ConfirmValidationError(
                    "승인할 수 없는 날짜가 있습니다:\n" + "\n".join(date_issues)
                )

        if status == "MODIFIED":
            diff.decided_value = payload.decided_value
        elif status == "MERGED":
            path = diff.candidate_path or ""
            if (
                diff.entity_type != "PROJECT"
                or diff.change_type != "REVIEW"
                or diff.field_name is not None
                or not re.fullmatch(r"projects\[\d+\]", path)
            ):
                raise ValidationAppError(
                    "MERGED는 PROJECT root REVIEW Diff에만 사용할 수 있습니다."
                )
            target_id = payload.existing_target_id or diff.existing_target_id
            if target_id is None:
                raise ValidationAppError("MERGED에는 existing_target_id가 필요합니다.")
            project = self.repo.get_project(target_id, person_id=run.person_id)
            if project is None:
                raise ValidationAppError(
                    "existing_target_id가 해당 인력의 프로젝트가 아닙니다."
                )
            diff.existing_target_id = target_id
            if payload.decided_value is not None:
                diff.decided_value = payload.decided_value
        elif status in {"ACCEPTED", "REJECTED"}:
            if payload.decided_value is not None:
                diff.decided_value = payload.decided_value
        else:
            raise ValidationAppError(f"허용되지 않은 review_status입니다: {status}")

        diff.review_status = status
        diff.decided_by = actor_user_id
        diff.decided_at = datetime.now(UTC)
        self.db.add(diff)
        self.db.flush()

    # ------------------------------------------------------------------ retry

    def retry_analysis(
        self, analysis_id: UUID, actor_user_id: UUID
    ) -> CreateAnalysisResponseData:
        # Lock order: peek run → person FOR UPDATE → run FOR UPDATE
        # (same as create / promote; avoids bypassing single-active invariant).
        peek = self.repo.get_run(analysis_id)
        if peek is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")
        if peek.status != "FAILED":
            raise AnalysisStateConflictError(
                "FAILED 상태의 분석만 재시도할 수 있습니다."
            )

        person = self.repo.get_person(peek.person_id, for_update=True)
        if person is None or person.deleted_at is not None or person.status == "DELETED":
            raise NotFoundError("인력을 찾을 수 없습니다.")

        run = self.repo.get_run(analysis_id, for_update=True)
        if run is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")
        if run.status != "FAILED":
            raise AnalysisStateConflictError(
                "FAILED 상태의 분석만 재시도할 수 있습니다."
            )

        # Self is FAILED so not a blocker; DEFERRED/QUEUED/PROCESSING block retry.
        blocking = self.repo.get_manual_create_blocking_run(run.person_id)
        if blocking is not None:
            raise AnalysisStateConflictError(
                "이미 진행 중이거나 대기 중인 AI 분석이 있습니다. "
                "완료 후 다시 시도해 주세요."
            )

        self.repo.clear_candidate_and_diffs(run)
        self.repo.mark_queued(run)
        self.repo.add_audit(
            action_type="ANALYSIS_RETRY",
            actor_user_id=actor_user_id,
            target_id=run.id,
            after={"status": "QUEUED"},
        )
        self.db.commit()

        from app.tasks.analysis_tasks import enqueue_profile_analysis

        try:
            enqueue_profile_analysis(run.id, actor_user_id)
        except Exception:
            logger.exception("analysis retry enqueue failed run_id=%s", run.id)
            run = self.repo.get_run(run.id, for_update=True)
            if run is not None and run.status == "QUEUED":
                self.repo.mark_failed(run, "AI queue unavailable")
                self.db.commit()
            raise AIQueueUnavailableError(
                "분석 작업을 큐에 등록할 수 없습니다. 잠시 후 다시 시도해 주세요."
            )

        return CreateAnalysisResponseData(analysis_id=run.id, status="QUEUED")

    def cancel_analysis(
        self, analysis_id: UUID, actor_user_id: UUID
    ) -> CreateAnalysisResponseData:
        run = self.repo.get_run(analysis_id, for_update=True)
        if run is None:
            raise NotFoundError("분석을 찾을 수 없습니다.")

        if run.status == "CANCELLED":
            return CreateAnalysisResponseData(
                analysis_id=run.id, status="CANCELLED"
            )
        if run.status in {"QUEUED", "PROCESSING"}:
            raise AnalysisStateConflictError(
                "QUEUED/PROCESSING 상태의 분석은 현재 폐기할 수 없습니다."
            )
        if run.status == "CONFIRMED":
            raise AnalysisStateConflictError("확정된 분석은 폐기할 수 없습니다.")
        if run.status not in {"REVIEWING", "FAILED"}:
            raise AnalysisStateConflictError(
                f"상태가 {run.status}인 분석은 폐기할 수 없습니다."
            )

        before = {"status": run.status}
        self.repo.mark_cancelled(run, "사용자에 의해 폐기된 분석입니다.")
        self.repo.add_audit(
            action_type="ANALYSIS_CANCEL",
            actor_user_id=actor_user_id,
            target_id=run.id,
            before=before,
            after={"status": "CANCELLED"},
            metadata={
                "reason": "MANUAL",
                "person_id": str(run.person_id),
            },
        )
        self.db.commit()
        return CreateAnalysisResponseData(analysis_id=run.id, status="CANCELLED")

    def _guard_refresh_result_data(self, result: object) -> GuardRefreshResultData:
        from app.modules.analysis.guard_refresh import GuardRefreshResult

        if not isinstance(result, GuardRefreshResult):
            raise TypeError("expected GuardRefreshResult")
        message = None
        if result.ui_refresh_required:
            message = (
                "Diff ID가 교체되었습니다. 검토 화면을 새로고침한 뒤 "
                "다시 열어 주세요."
            )
        elif not result.changed:
            message = "Guard 적용 결과가 기존 후보와 동일합니다."
        return GuardRefreshResultData(
            analysis_id=result.analysis_id,
            status=result.status,  # type: ignore[arg-type]
            changed=result.changed,
            applied=result.applied,
            ui_refresh_required=result.ui_refresh_required,
            before=GuardRefreshEntityCounts(**result.before_counts.as_dict()),
            after=GuardRefreshEntityCounts(**result.after_counts.as_dict()),
            diff_count_before=result.diff_count_before,
            diff_count_after=result.diff_count_after,
            pending_diff_count_before=result.pending_diff_count_before,
            pending_diff_count_after=result.pending_diff_count_after,
            message=message,
        )

    def preview_guard_refresh(self, analysis_id: UUID) -> GuardRefreshResultData:
        from app.modules.analysis.guard_refresh import preview_guard_refresh

        return self._guard_refresh_result_data(
            preview_guard_refresh(self.db, analysis_id)
        )

    def apply_guard_refresh(
        self, analysis_id: UUID, *, actor_user_id: UUID
    ) -> GuardRefreshResultData:
        from app.modules.analysis.guard_refresh import apply_guard_refresh

        return self._guard_refresh_result_data(
            apply_guard_refresh(
                self.db, analysis_id, actor_user_id=actor_user_id
            )
        )

    @staticmethod
    def _employment_diff_refresh_result_data(
        result: object,
    ) -> EmploymentDiffRefreshResultData:
        from app.modules.analysis.employment_diff_refresh import (
            EmploymentDiffRefreshResult,
        )

        if not isinstance(result, EmploymentDiffRefreshResult):
            raise TypeError("expected EmploymentDiffRefreshResult")
        return EmploymentDiffRefreshResultData(
            analysis_id=result.analysis_id,
            changed_paths=list(result.changed_paths),
            before_counts=result.before_counts,
            after_counts=result.after_counts,
            applied=result.applied,
        )

    def preview_employment_diff_refresh(
        self, analysis_id: UUID
    ) -> EmploymentDiffRefreshResultData:
        from app.modules.analysis.employment_diff_refresh import (
            preview_employment_diff_refresh,
        )

        return self._employment_diff_refresh_result_data(
            preview_employment_diff_refresh(self.db, analysis_id)
        )

    def apply_employment_diff_refresh(
        self, analysis_id: UUID, *, actor_user_id: UUID
    ) -> EmploymentDiffRefreshResultData:
        from app.modules.analysis.employment_diff_refresh import (
            apply_employment_diff_refresh,
        )

        return self._employment_diff_refresh_result_data(
            apply_employment_diff_refresh(
                self.db, analysis_id, actor_user_id=actor_user_id
            )
        )

    def _root_evidence_recover_result_data(
        self, result: object
    ) -> RootEvidenceRecoverResultData:
        from app.modules.analysis.root_evidence_recover import (
            RootEvidenceRecoverResult,
        )

        if not isinstance(result, RootEvidenceRecoverResult):
            raise TypeError("expected RootEvidenceRecoverResult")
        return RootEvidenceRecoverResultData(
            analysis_id=result.analysis_id,
            status=result.status,  # type: ignore[arg-type]
            changed=result.changed,
            applied=result.applied,
            supplemented_jobs=list(result.supplemented_jobs),
            supplemented_expertise=list(result.supplemented_expertise),
            pending_diffs_updated=result.pending_diffs_updated,
            project_dates_unchanged=result.project_dates_unchanged,
            message=result.message,
        )

    def preview_root_evidence_recover(
        self, analysis_id: UUID
    ) -> RootEvidenceRecoverResultData:
        from app.modules.analysis.root_evidence_recover import (
            preview_root_evidence_recover,
        )

        return self._root_evidence_recover_result_data(
            preview_root_evidence_recover(self.db, analysis_id)
        )

    def apply_root_evidence_recover(
        self, analysis_id: UUID, *, actor_user_id: UUID
    ) -> RootEvidenceRecoverResultData:
        from app.modules.analysis.root_evidence_recover import (
            apply_root_evidence_recover,
        )

        return self._root_evidence_recover_result_data(
            apply_root_evidence_recover(
                self.db, analysis_id, actor_user_id=actor_user_id
            )
        )

    def confirm_analysis(
        self,
        analysis_id: UUID,
        *,
        expected_profile_version: int,
        actor_user_id: UUID,
        skip_invalid_values: bool = False,
    ) -> ConfirmAnalysisResponseData:
        from sqlalchemy.exc import IntegrityError

        from app.core.exceptions import ConfirmValidationError
        from app.modules.analysis.confirm import confirm_analysis_run

        try:
            result = confirm_analysis_run(
                self.db,
                analysis_id=analysis_id,
                expected_profile_version=expected_profile_version,
                actor_user_id=actor_user_id,
                skip_invalid_values=skip_invalid_values,
            )
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConfirmValidationError(
                "확정 중 데이터 제약 조건을 위반했습니다."
            ) from exc
        except Exception:
            self.db.rollback()
            raise

        # Separate transaction after confirm commit — never rolls back Confirm.
        try:
            self._cancel_stale_reviewing_runs_after_confirm(
                person_id=result.person_id,
                current_profile_version=result.profile_version,
                confirmed_run_id=result.analysis_id,
                actor_user_id=actor_user_id,
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            logger.exception(
                "stale analysis cancel after confirm failed "
                "confirmed_run_id=%s person_id=%s",
                result.analysis_id,
                result.person_id,
            )

        return result

    def _cancel_stale_reviewing_runs_after_confirm(
        self,
        *,
        person_id: UUID,
        current_profile_version: int,
        confirmed_run_id: UUID,
        actor_user_id: UUID,
    ) -> None:
        stale_runs = self.repo.list_stale_reviewing_runs_for_update(
            person_id=person_id,
            current_profile_version=current_profile_version,
            exclude_run_id=confirmed_run_id,
        )
        for run in stale_runs:
            before = {"status": run.status}
            base_version = run.base_profile_version
            self.repo.mark_cancelled(
                run,
                "프로필이 변경되어 최신 상태와 맞지 않아 자동 폐기되었습니다.",
            )
            self.repo.add_audit(
                action_type="ANALYSIS_CANCEL",
                actor_user_id=actor_user_id,
                target_id=run.id,
                before=before,
                after={"status": "CANCELLED"},
                metadata={
                    "reason": "STALE_PROFILE_VERSION",
                    "person_id": str(person_id),
                    "base_profile_version": base_version,
                    "current_profile_version": current_profile_version,
                    "source_analysis_run_id": str(confirmed_run_id),
                },
            )

    # ----------------------------------------------------------------- mappers

    def _to_list_item(self, run: AnalysisRun) -> AnalysisListItem:
        profile = self.repo.get_profile(run.person_id)
        name = profile.name if profile is not None else ""
        doc_ids = self.repo.list_run_document_ids(run.id)
        docs = self.repo.list_documents_by_ids(doc_ids)
        labels = [
            f"{d.original_filename}"
            + (f" v{d.version_no}" if d.version_no else "")
            for d, _g, _n in docs
        ]
        counts = DiffCounts(**self.repo.count_diffs(run.id))
        return AnalysisListItem(
            analysis_id=run.id,
            person=PersonBrief(id=run.person_id, name=name),
            documents=labels,
            status=run.status,  # type: ignore[arg-type]
            counts=counts,
            base_profile_version=run.base_profile_version,
            llm_model=run.llm_model,
            prompt_version=run.prompt_version,
            overall_confidence=run.overall_confidence,
            error_message=run.error_message,
            started_at=run.started_at,
            completed_at=run.completed_at,
            created_at=run.created_at,
        )

    def _to_detail(self, run: AnalysisRun) -> AnalysisDetail:
        profile = self.repo.get_profile(run.person_id)
        name = profile.name if profile is not None else ""
        doc_ids = self.repo.list_run_document_ids(run.id)
        docs = self.repo.list_documents_by_ids(doc_ids)
        documents = [
            DocumentBrief(
                id=d.id,
                original_filename=d.original_filename,
                version_no=d.version_no,
                document_type_code=g.document_type_code,
                document_type_name=n,
            )
            for d, g, n in docs
        ]
        counts = DiffCounts(**self.repo.count_diffs(run.id))
        candidate = run.candidate_json if isinstance(run.candidate_json, dict) else {}
        return AnalysisDetail(
            analysis_id=run.id,
            status=run.status,  # type: ignore[arg-type]
            person=PersonBrief(id=run.person_id, name=name),
            documents=documents,
            counts=counts,
            candidate_json=candidate,
            base_profile_version=run.base_profile_version,
            llm_model=run.llm_model,
            vlm_model=run.vlm_model,
            prompt_version=run.prompt_version,
            schema_version=run.schema_version,
            overall_confidence=run.overall_confidence,
            error_message=run.error_message,
            started_at=run.started_at,
            completed_at=run.completed_at,
            created_at=run.created_at,
            updated_at=run.updated_at,
        )

    def _to_diff_response(
        self,
        row: AnalysisDiffItem,
        *,
        evidence_map: dict[UUID, list[EvidenceLite]] | None = None,
        linked_evidence: list[EvidenceLite] | None = None,
    ) -> DiffItemResponse:
        if evidence_map is not None:
            # CONFIRMED: only materialized AnalysisDiffEvidence — no raw fallback.
            evidence = evidence_map.get(row.id, [])
        else:
            # REVIEWING: preserve source_refs-derived rows and prepend DB links.
            evidence = [
                *(linked_evidence or []),
                *_evidence_from_new_value(row.new_value),
            ]
        return DiffItemResponse(
            id=row.id,
            entity_type=row.entity_type,
            candidate_path=row.candidate_path,
            existing_target_id=row.existing_target_id,
            field_name=row.field_name,
            change_type=row.change_type,  # type: ignore[arg-type]
            old_value=row.old_value,
            new_value=_unwrap_new_value(row.new_value),
            confidence=row.confidence,
            evidence_type=row.evidence_type,
            review_status=row.review_status,  # type: ignore[arg-type]
            decided_value=row.decided_value,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
            evidence=evidence,
            date_issues=_review_date_issues(
                row,
                status="ACCEPTED" if row.review_status == "PENDING" else None,
            ),
        )


def _review_date_issues(
    diff: AnalysisDiffItem,
    *,
    status: str | None = None,
    decided_value: Any = None,
) -> list[str]:
    """Preview exactly the same date rules used at final Confirm, read-only."""
    from app.modules.analysis.confirm import collect_confirm_date_issues

    effective_status = status or diff.review_status
    applied_decision = (
        decided_value if status == "MODIFIED" else diff.decided_value
    )
    preview = SimpleNamespace(
        entity_type=diff.entity_type,
        candidate_path=diff.candidate_path,
        field_name=diff.field_name,
        review_status=effective_status,
        new_value=diff.new_value,
        decided_value=applied_decision,
    )
    return collect_confirm_date_issues([preview])


def _unwrap_new_value(value: Any) -> Any:
    if isinstance(value, dict) and "value" in value and "source_refs" in value:
        # Scalar wrapped solely to carry source_refs.
        keys = set(value.keys()) - {"value", "source_refs"}
        if not keys:
            return value.get("value")
    return value


def _evidence_from_new_value(value: Any) -> list[EvidenceLite]:
    refs: list[Any] = []
    if isinstance(value, dict):
        refs = value.get("source_refs") or []
    out: list[EvidenceLite] = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        doc_id = ref.get("document_id")
        parsed_doc: UUID | str | None = doc_id
        if doc_id:
            try:
                parsed_doc = UUID(str(doc_id))
            except (ValueError, TypeError):
                parsed_doc = str(doc_id)
        out.append(
            EvidenceLite(
                document_id=parsed_doc,
                page_no=ref.get("page_no"),
                quote_text=ref.get("quote_text"),
            )
        )
    return out


# Re-export helpers used by tasks / tests
__all__ = ["AnalysisService", "DiffCounts", "Decimal"]
