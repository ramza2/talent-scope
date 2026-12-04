"""V42-B: narrow recovery policy for a repeatedly truncated PROJECT page leaf.

Only server-observed length truncation is eligible. No raw/truncated response
content is retained, and the existing extraction call/depth limits stay intact.
"""
from dataclasses import dataclass
from typing import Any

from app.ai.providers.errors import AIResponseTruncatedError
from app.ai.schemas.profile_candidate import ProfileCandidateDocument


@dataclass
class ProjectPartialRecovery:
    failed_chunk_index: int | None = None

    def record_short_leaf(
        self, *, first: Exception, retry: Exception, chunk_index: int,
        body_chars: int, split_depth: int, page_recall: bool,
    ) -> bool:
        if (
            self.failed_chunk_index is not None
            or not page_recall
            or split_depth != 0
            or chunk_index < 0
            or not 0 < body_chars <= 160
            or not isinstance(first, AIResponseTruncatedError)
            or not isinstance(retry, AIResponseTruncatedError)
            or first.meta.get("finish_reason") != "length"
            or retry.meta.get("finish_reason") != "length"
        ):
            return False
        self.failed_chunk_index = chunk_index
        return True

    @property
    def partial(self) -> bool:
        return self.failed_chunk_index is not None

    def has_evidenced_project(self, candidate: ProfileCandidateDocument) -> bool:
        return any(
            project.project_name and any(
                ref.quote_text and ref.quote_text.strip()
                for ref in project.source_refs
            )
            for project in candidate.projects
        )

    def metadata(self) -> dict[str, Any] | None:
        if not self.partial:
            return None
        return {
            "reason": "PROJECT_SHORT_PAGE_LENGTH_EXHAUSTED",
            "failed_chunk_count": 1,
            "failed_page_chunk_index": self.failed_chunk_index,
            "requires_review": True,
        }
