"""Focused V44 project evidence preservation policy tests."""

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from app.modules.people.schemas import CodeRef
from app.modules.projects.evidence_policy import (
    invalidated_project_fields,
    project_evidence_values,
)
from app.modules.projects.schemas import ProjectDetail, ProjectExpertiseItem


def _project() -> ProjectDetail:
    now = datetime.now(UTC)
    return ProjectDetail(
        id=uuid4(),
        person_id=uuid4(),
        project_name="Project",
        customer_name="Customer",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        duration_months=12,
        responsibilities="Development",
        project_summary="Summary",
        source_type="AI",
        jobs=[CodeRef(code="JOB-1", name="Developer")],
        skills=[
            CodeRef(code="TECH-1", name="Python"),
            CodeRef(code="TECH-2", name="Java"),
        ],
        expertise=[
            ProjectExpertiseItem(code="EXP-1", name="RAG", evidence_type="EXPLICIT")
        ],
        business_domains=[CodeRef(code="BIZ-1", name="Public")],
        customer_types=[CodeRef(code="CUSTOMER-1", name="Government")],
        created_at=now,
        updated_at=now,
    )


def _invalidated(before, after, extra=()):
    old = project_evidence_values(before)
    new = project_evidence_values(after)
    return invalidated_project_fields(old, new, [*old, None, "legacy", *extra])


def test_noop_preserves_root_unknown_and_field_links():
    before = _project()
    after = before.model_copy(update={"source_type": "USER", "updated_at": datetime.now(UTC)})
    assert _invalidated(before, after) == set()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("project_name", "New name"),
        ("customer_name", None),
        ("start_date", date(2024, 2, 1)),
        ("end_date", None),
        ("duration_months", 10),
        ("responsibilities", "New duties"),
        ("project_summary", None),
    ],
)
def test_scalar_edit_invalidates_only_changed_value_root_and_unknown(field, value):
    before = _project()
    after = before.model_copy(update={field: value})
    assert _invalidated(before, after) == {field, None, "legacy"}


def test_multiple_scalar_changes():
    before = _project()
    after = before.model_copy(update={"customer_name": None, "project_summary": "Changed"})
    assert _invalidated(before, after) == {"customer_name", "project_summary", None, "legacy"}


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("jobs", "JOB-1"),
        ("skills", "TECH-1"),
        ("expertise", "EXP-1"),
        ("business_domains", "BIZ-1"),
        ("customer_types", "CUSTOMER-1"),
    ],
)
def test_removed_relation_invalidates_only_removed_code(field, code):
    before = _project()
    after = before.model_copy(
        update={field: [item for item in getattr(before, field) if item.code != code]}
    )
    assert _invalidated(before, after) == {f"{field}:{code}", None, "legacy"}


def test_added_code_preserves_existing_and_invalidates_any_stale_link():
    before = _project()
    after = before.model_copy(
        update={"skills": [*before.skills, CodeRef(code="TECH-3", name="SQL")]}
    )
    assert _invalidated(before, after) == {None, "legacy"}
    assert _invalidated(before, after, ["skills:TECH-3"]) == {
        None, "legacy", "skills:TECH-3"
    }


def test_reordered_codes_and_changed_labels_preserve_evidence():
    before = _project()
    after = before.model_copy(
        update={"skills": [
            CodeRef(code="TECH-2", name="New label"),
            CodeRef(code="TECH-1", name="Python"),
        ]}
    )
    assert _invalidated(before, after) == set()


def test_expertise_evidence_type_change_invalidates_only_that_relation():
    before = _project()
    after = before.model_copy(
        update={"expertise": [
            ProjectExpertiseItem(code="EXP-1", name="RAG", evidence_type="INFERRED")
        ]}
    )
    assert _invalidated(before, after) == {"expertise:EXP-1", None, "legacy"}


def test_null_scalar_distinct_from_empty_value():
    before = _project().model_copy(update={"project_summary": None})
    after = before.model_copy(update={"project_summary": ""})
    assert _invalidated(before, after) == {"project_summary", None, "legacy"}


def test_no_links_returns_empty_set():
    before = _project()
    after = before.model_copy(update={"project_name": "Other"})
    assert invalidated_project_fields(
        project_evidence_values(before), project_evidence_values(after), []
    ) == set()
