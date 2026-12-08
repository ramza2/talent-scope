"""Invalidate project evidence only when its supported value changes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.modules.evidence.materializer import project_relation_field_name
from app.modules.projects.schemas import ProjectDetail

_SCALAR_FIELDS = (
    "project_name",
    "customer_name",
    "start_date",
    "end_date",
    "duration_months",
    "responsibilities",
    "project_summary",
)
_RELATION_FIELDS = ("jobs", "skills", "expertise", "business_domains", "customer_types")


def project_evidence_values(project: ProjectDetail) -> dict[str, object]:
    """Snapshot business values, excluding provenance, timestamps and code labels."""
    values: dict[str, object] = {
        field: getattr(project, field) for field in _SCALAR_FIELDS
    }
    for field in _RELATION_FIELDS:
        for item in getattr(project, field):
            values[project_relation_field_name(field, item.code)] = (
                item.evidence_type if field == "expertise" else item.code
            )
    return values


def invalidated_project_fields(
    before: Mapping[str, object],
    after: Mapping[str, object],
    linked_fields: Iterable[str | None],
) -> set[str | None]:
    """Keep only unchanged supported values after a real business edit.

    Root (None), unknown legacy fields, removed relations and stale links to
    newly added relations are conservatively invalidated on real edits.
    An unchanged save never invalidates links.
    """
    if before == after:
        return set()
    unchanged = {
        field
        for field, value in before.items()
        if field in after and after[field] == value
    }
    return {field for field in linked_fields if field not in unchanged}
