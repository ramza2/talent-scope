"""V42-B bounded partial-project policy regression; no DB/AI required."""
import pytest

from app.ai.providers.errors import (
    AIProviderError, AIResponseTruncatedError, AIResponseValidationError,
)
from app.ai.schemas.profile_candidate import ProfileCandidateDocument
from app.modules.analysis.project_partial import ProjectPartialRecovery


def truncated(reason="length"):
    return AIResponseTruncatedError(meta={"finish_reason": reason})


def attempt(tracker, **overrides):
    kwargs = {
        "first": truncated(), "retry": truncated(), "chunk_index": 5,
        "body_chars": 124, "split_depth": 0, "page_recall": True,
    }
    kwargs.update(overrides)
    return tracker.record_short_leaf(**kwargs)


def test_observed_short_page_double_truncation_is_only_bounded_recovery():
    tracker = ProjectPartialRecovery()
    assert tracker.metadata() is None
    assert attempt(tracker)
    assert tracker.partial
    assert tracker.metadata() == {
        "reason": "PROJECT_SHORT_PAGE_LENGTH_EXHAUSTED",
        "failed_chunk_count": 1,
        "failed_page_chunk_index": 5,
        "requires_review": True,
    }
    assert not attempt(tracker, chunk_index=4)
    assert tracker.metadata()["failed_page_chunk_index"] == 5


@pytest.mark.parametrize("overrides", [
    {"first": AIProviderError("provider failure")},
    {"retry": AIProviderError("provider failure")},
    {"retry": AIResponseValidationError()},
    {"first": truncated("stop")},
    {"retry": truncated("stop")},
    {"retry": AIResponseTruncatedError()},
    {"body_chars": 0},
    {"body_chars": 161},
    {"split_depth": 1},
    {"page_recall": False},
    {"chunk_index": -1},
])
def test_other_failures_remain_fail_closed(overrides):
    tracker = ProjectPartialRecovery()
    assert not attempt(tracker, **overrides)
    assert tracker.metadata() is None


def test_evidenced_project_survival_required():
    tracker = ProjectPartialRecovery()
    assert attempt(tracker)
    assert not tracker.has_evidenced_project(ProfileCandidateDocument())
    candidate = ProfileCandidateDocument.model_validate({
        "projects": [{"project_name": "Synthetic project"}],
    })
    assert not tracker.has_evidenced_project(candidate)
    candidate = ProfileCandidateDocument.model_validate({
        "projects": [{
            "project_name": "Synthetic project",
            "source_refs": [{
                "document_id": "00000000-0000-0000-0000-000000000001",
                "page_no": 1, "quote_text": "Synthetic project",
            }],
        }],
    })
    assert tracker.has_evidenced_project(candidate)


def test_raw_candidate_cannot_supply_server_diagnostic():
    candidate = ProfileCandidateDocument.model_validate({
        "project_analysis_partial": {"requires_review": True},
    })
    assert "project_analysis_partial" not in candidate.to_storage_dict()
