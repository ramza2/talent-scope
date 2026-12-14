"""Profile extraction prompt registry — resolve by AnalysisRun.prompt_version."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from app.ai.prompts import (
    profile_extract_v1,
    profile_extract_v2,
    profile_extract_v3,
    profile_extract_v4,
    profile_extract_v5,
    profile_extract_v6,
    profile_extract_v7,
    profile_extract_v8,
    profile_extract_v9,
    profile_extract_v10,
    profile_extract_v11,
    profile_extract_v12,
    profile_extract_v13,
    profile_extract_v14,
    profile_extract_v15,
    profile_extract_v16,
    profile_extract_v17,
    profile_extract_v18,
    profile_extract_v19,
    profile_extract_v20,
    profile_extract_v21,
    profile_extract_v22,
    profile_extract_v23,
    profile_extract_v24,
    profile_extract_v25,
    profile_extract_v26,
)
from app.ai.providers.errors import AIProviderError

V25_PROFILE_PROMPT_VERSION = profile_extract_v25.PROMPT_VERSION
V26_PROFILE_PROMPT_VERSION = profile_extract_v26.PROMPT_VERSION
CURRENT_PROFILE_PROMPT_VERSION = V26_PROFILE_PROMPT_VERSION
# v26 changes CORE instructions only; retain the v25 ordinary-run DOCX features.
V25_CORE_PIPELINE_PROMPT_VERSIONS = frozenset({
    V25_PROFILE_PROMPT_VERSION, V26_PROFILE_PROMPT_VERSION,
})
SOURCE_FIRST_V30_PROMPT_VERSION = "profile-source-first-v30-native-direct"
# V31: same v25 extraction contract; runtime skips PROJECT LLM when native-first
# assembly succeeds. Distinct version keeps V30 post-LLM swap behavior unchanged.
SOURCE_FIRST_V31_PROMPT_VERSION = "profile-source-first-v31-native-first"
# V32: V31 native-first plus CORE length-risk structural pre-split before Chat.
SOURCE_FIRST_V32_PROMPT_VERSION = "profile-source-first-v32-core-presplit"

ExtractionMode = Literal["single", "staged"]


class UnknownProfilePromptVersionError(AIProviderError):
    """Stored AnalysisRun.prompt_version is missing or unsupported."""


@dataclass(frozen=True)
class ProfilePromptSpec:
    prompt_version: str
    schema_version: str
    system_prompt: str
    build_user_prompt: Callable[..., str]
    extraction_mode: ExtractionMode = "single"
    core_system_prompt: str | None = None
    projects_system_prompt: str | None = None
    build_core_user_prompt: Callable[..., str] | None = None
    build_projects_user_prompt: Callable[..., str] | None = None
    compact_protocol: bool = False
    strict_relation_evidence: bool = False
    derive_project_duration: bool = False
    clear_catalog_code_customer: bool = False
    promote_exact_catalog_codes: bool = False
    backfill_exact_core_evidence: bool = False
    backfill_exact_project_evidence: bool = False
    validate_projects_recovery_root: bool = False
    validate_core_structured_completeness: bool = False
    repair_whitespace_project_evidence: bool = False
    drop_generic_activity_core_tech: bool = False
    require_core_tech_quote_evidence: bool = False
    backfill_project_dates_from_root_evidence: bool = False
    require_literal_pm_pl_project_job_evidence: bool = False
    normalize_career_document_value: bool = False
    require_literal_education_status_evidence: bool = False
    backfill_semantic_core_exp_evidence: bool = False
    require_semantic_project_exp_evidence: bool = False
    backfill_semantic_project_exp_evidence: bool = False
    backfill_project_biz_evidence: bool = False
    backfill_semantic_project_job_evidence: bool = False
    repair_project_pm_pl_to_ops_sys: bool = False
    repair_project_mgt_to_ops_sys: bool = False
    require_semantic_project_job_evidence: bool = False
    recover_project_recall_second_pass: bool = False
    backfill_literal_core_tech_from_source: bool = False
    backfill_semantic_core_job_evidence: bool = False
    require_semantic_core_job_evidence: bool = False
    supplement_semantic_core_exp_from_source: bool = False
    supplement_semantic_project_relations_from_source: bool = False
    supplement_literal_project_tech_from_source: bool = False
    guard_core_section_authority: bool = False
    project_page_recall_split: bool = False


def _spec_from_module(module) -> ProfilePromptSpec:
    return ProfilePromptSpec(
        prompt_version=module.PROMPT_VERSION,
        schema_version=module.SCHEMA_VERSION,
        system_prompt=module.SYSTEM_PROMPT,
        build_user_prompt=module.build_user_prompt,
        extraction_mode="single",
    )


def _spec_from_staged_module(module) -> ProfilePromptSpec:
    return ProfilePromptSpec(
        prompt_version=module.PROMPT_VERSION,
        schema_version=module.SCHEMA_VERSION,
        system_prompt=module.CORE_SYSTEM_PROMPT,
        build_user_prompt=module.build_core_user_prompt,
        extraction_mode="staged",
        core_system_prompt=module.CORE_SYSTEM_PROMPT,
        projects_system_prompt=module.PROJECTS_SYSTEM_PROMPT,
        build_core_user_prompt=module.build_core_user_prompt,
        build_projects_user_prompt=module.build_projects_user_prompt,
        compact_protocol=bool(getattr(module, "COMPACT_PROTOCOL", False)),
        strict_relation_evidence=bool(
            getattr(module, "STRICT_RELATION_EVIDENCE", False)
        ),
        derive_project_duration=bool(
            getattr(module, "DERIVE_PROJECT_DURATION", False)
        ),
        clear_catalog_code_customer=bool(
            getattr(module, "CLEAR_CATALOG_CODE_CUSTOMER", False)
        ),
        promote_exact_catalog_codes=bool(
            getattr(module, "PROMOTE_EXACT_CATALOG_CODES", False)
        ),
        backfill_exact_core_evidence=bool(
            getattr(module, "BACKFILL_EXACT_CORE_EVIDENCE", False)
        ),
        backfill_exact_project_evidence=bool(
            getattr(module, "BACKFILL_EXACT_PROJECT_EVIDENCE", False)
        ),
        validate_projects_recovery_root=bool(
            getattr(module, "VALIDATE_PROJECTS_RECOVERY_ROOT", False)
        ),
        validate_core_structured_completeness=bool(
            getattr(module, "VALIDATE_CORE_STRUCTURED_COMPLETENESS", False)
        ),
        repair_whitespace_project_evidence=bool(
            getattr(module, "REPAIR_WHITESPACE_PROJECT_EVIDENCE", False)
        ),
        drop_generic_activity_core_tech=bool(
            getattr(module, "DROP_GENERIC_ACTIVITY_CORE_TECH", False)
        ),
        require_core_tech_quote_evidence=bool(
            getattr(module, "REQUIRE_CORE_TECH_QUOTE_EVIDENCE", False)
        ),
        backfill_project_dates_from_root_evidence=bool(
            getattr(module, "BACKFILL_PROJECT_DATES_FROM_ROOT_EVIDENCE", False)
        ),
        require_literal_pm_pl_project_job_evidence=bool(
            getattr(module, "REQUIRE_LITERAL_PM_PL_PROJECT_JOB_EVIDENCE", False)
        ),
        normalize_career_document_value=bool(
            getattr(module, "NORMALIZE_CAREER_DOCUMENT_VALUE", False)
        ),
        require_literal_education_status_evidence=bool(
            getattr(module, "REQUIRE_LITERAL_EDUCATION_STATUS_EVIDENCE", False)
        ),
        backfill_semantic_core_exp_evidence=bool(
            getattr(module, "BACKFILL_SEMANTIC_CORE_EXP_EVIDENCE", False)
        ),
        require_semantic_project_exp_evidence=bool(
            getattr(module, "REQUIRE_SEMANTIC_PROJECT_EXP_EVIDENCE", False)
        ),
        backfill_semantic_project_exp_evidence=bool(
            getattr(module, "BACKFILL_SEMANTIC_PROJECT_EXP_EVIDENCE", False)
        ),
        backfill_project_biz_evidence=bool(
            getattr(module, "BACKFILL_PROJECT_BIZ_EVIDENCE", False)
        ),
        backfill_semantic_project_job_evidence=bool(
            getattr(module, "BACKFILL_SEMANTIC_PROJECT_JOB_EVIDENCE", False)
        ),
        repair_project_pm_pl_to_ops_sys=bool(
            getattr(module, "REPAIR_PROJECT_PM_PL_TO_OPS_SYS", False)
        ),
        repair_project_mgt_to_ops_sys=bool(
            getattr(module, "REPAIR_PROJECT_MGT_TO_OPS_SYS", False)
        ),
        require_semantic_project_job_evidence=bool(
            getattr(module, "REQUIRE_SEMANTIC_PROJECT_JOB_EVIDENCE", False)
        ),
        recover_project_recall_second_pass=bool(
            getattr(module, "RECOVER_PROJECT_RECALL_SECOND_PASS", False)
        ),
        backfill_literal_core_tech_from_source=bool(
            getattr(module, "BACKFILL_LITERAL_CORE_TECH_FROM_SOURCE", False)
        ),
        backfill_semantic_core_job_evidence=bool(
            getattr(module, "BACKFILL_SEMANTIC_CORE_JOB_EVIDENCE", False)
        ),
        require_semantic_core_job_evidence=bool(
            getattr(module, "REQUIRE_SEMANTIC_CORE_JOB_EVIDENCE", False)
        ),
        supplement_semantic_core_exp_from_source=bool(
            getattr(module, "SUPPLEMENT_SEMANTIC_CORE_EXP_FROM_SOURCE", False)
        ),
        supplement_semantic_project_relations_from_source=bool(
            getattr(
                module, "SUPPLEMENT_SEMANTIC_PROJECT_RELATIONS_FROM_SOURCE", False
            )
        ),
        supplement_literal_project_tech_from_source=bool(
            getattr(
                module, "SUPPLEMENT_LITERAL_PROJECT_TECH_FROM_SOURCE", False
            )
        ),
        guard_core_section_authority=bool(
            getattr(module, "GUARD_CORE_SECTION_AUTHORITY", False)
        ),
        project_page_recall_split=bool(
            getattr(module, "PROJECT_PAGE_RECALL_SPLIT", False)
        ),
    )


_REGISTRY: dict[str, ProfilePromptSpec] = {
    profile_extract_v1.PROMPT_VERSION: _spec_from_module(profile_extract_v1),
    profile_extract_v2.PROMPT_VERSION: _spec_from_module(profile_extract_v2),
    profile_extract_v3.PROMPT_VERSION: _spec_from_module(profile_extract_v3),
    profile_extract_v4.PROMPT_VERSION: _spec_from_module(profile_extract_v4),
    profile_extract_v5.PROMPT_VERSION: _spec_from_module(profile_extract_v5),
    profile_extract_v6.PROMPT_VERSION: _spec_from_module(profile_extract_v6),
    profile_extract_v7.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v7),
    profile_extract_v8.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v8),
    profile_extract_v9.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v9),
    profile_extract_v10.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v10),
    profile_extract_v11.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v11),
    profile_extract_v12.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v12),
    profile_extract_v13.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v13),
    profile_extract_v14.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v14),
    profile_extract_v15.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v15),
    profile_extract_v16.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v16),
    profile_extract_v17.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v17),
    profile_extract_v18.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v18),
    profile_extract_v19.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v19),
    profile_extract_v20.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v20),
    profile_extract_v21.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v21),
    profile_extract_v22.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v22),
    profile_extract_v23.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v23),
    profile_extract_v24.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v24),
    profile_extract_v25.PROMPT_VERSION: _spec_from_staged_module(profile_extract_v25),
}

# v26 only revises CORE instructions; preserve all v25 flags and builders.
_REGISTRY[V26_PROFILE_PROMPT_VERSION] = replace(
    _REGISTRY[V25_PROFILE_PROMPT_VERSION],
    prompt_version=V26_PROFILE_PROMPT_VERSION,
    system_prompt=profile_extract_v26.CORE_SYSTEM_PROMPT,
    core_system_prompt=profile_extract_v26.CORE_SYSTEM_PROMPT,
)

# v30 uses the unchanged v25 AI extraction prompt for all nonproject fields.
# Its distinctive prompt_version pins Source-First handling per new analysis run.
_REGISTRY[SOURCE_FIRST_V30_PROMPT_VERSION] = replace(
    _REGISTRY[V25_PROFILE_PROMPT_VERSION],
    prompt_version=SOURCE_FIRST_V30_PROMPT_VERSION,
)
# v31 reuses the same v25 prompt/pipeline flags; only runtime orchestration differs.
_REGISTRY[SOURCE_FIRST_V31_PROMPT_VERSION] = replace(
    _REGISTRY[V25_PROFILE_PROMPT_VERSION],
    prompt_version=SOURCE_FIRST_V31_PROMPT_VERSION,
)
# v32 reuses v31/v25 prompts; CORE pre-split is selected by prompt_version only.
_REGISTRY[SOURCE_FIRST_V32_PROMPT_VERSION] = replace(
    _REGISTRY[V25_PROFILE_PROMPT_VERSION],
    prompt_version=SOURCE_FIRST_V32_PROMPT_VERSION,
)


def resolve_profile_prompt(prompt_version: str | None) -> ProfilePromptSpec:
    """Resolve exact prompt for a stored AnalysisRun.prompt_version.

    Never silently falls back to the latest prompt.
    """
    if prompt_version is None or not str(prompt_version).strip():
        raise UnknownProfilePromptVersionError("prompt_version is missing")
    key = str(prompt_version).strip()
    spec = _REGISTRY.get(key)
    if spec is None:
        raise UnknownProfilePromptVersionError(
            f"unsupported prompt_version: {key}"
        )
    return spec


def current_profile_prompt() -> ProfilePromptSpec:
    return resolve_profile_prompt(CURRENT_PROFILE_PROMPT_VERSION)
