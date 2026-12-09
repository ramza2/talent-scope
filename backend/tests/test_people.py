"""People core API tests — only cleans data created by each test."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://talentscope:talentscope@127.0.0.1:5432/talentscope",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("APP_SECRET_KEY", "test-secret")
os.environ.setdefault("APP_ENV", "test")


@pytest.fixture()
def redis_prefix() -> str:
    return f"talentscope:test:{uuid.uuid4().hex}"


@pytest.fixture()
def client(redis_prefix: str) -> Generator[TestClient, None, None]:
    os.environ["REDIS_KEY_PREFIX"] = redis_prefix
    os.environ["APP_ENV"] = "test"

    from app.core.config import get_settings
    from app.core.redis import get_redis
    from app.main import create_app

    get_settings.cache_clear()
    get_redis.cache_clear()
    application = create_app()
    with TestClient(application) as test_client:
        yield test_client

    redis = get_redis()
    keys = list(redis.scan_iter(match=f"{redis_prefix}:*"))
    if keys:
        redis.delete(*keys)
    get_settings.cache_clear()
    get_redis.cache_clear()


@pytest.fixture()
def db_session():
    from app.db.session import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _create_user(db_session, *, login_id: str, password: str, role: str = "USER"):
    from app.core.security import hash_password
    from app.db.models.user import AppUser

    user = AppUser(
        login_id=login_id,
        password_hash=hash_password(password),
        name="Tester",
        role=role,
        status="ACTIVE",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _cleanup_user(db_session, user_id) -> None:
    from app.db.models.revision import AuditLog
    from app.db.models.user import AppUser

    db_session.execute(delete(AuditLog).where(AuditLog.user_id == user_id))
    db_session.execute(delete(AuditLog).where(AuditLog.target_id == user_id))
    db_session.execute(delete(AppUser).where(AppUser.id == user_id))
    db_session.commit()


def _ensure_code(db_session, code: str, code_type: str, name: str) -> None:
    from app.db.models.code import CodeMaster

    existing = db_session.get(CodeMaster, code)
    if existing is None:
        db_session.add(
            CodeMaster(
                code=code,
                code_type=code_type,
                name=name,
                sort_order=0,
                is_active=True,
            )
        )
        db_session.commit()


def _cleanup_person(db_session, person_id) -> None:
    from app.db.models.person import (
        Person,
        PersonExpertise,
        PersonJob,
        PersonProfile,
        PersonSkill,
    )
    from app.db.models.revision import AuditLog, ProfileRevision
    from app.db.models.search import SearchIndexJob

    db_session.execute(delete(SearchIndexJob).where(SearchIndexJob.person_id == person_id))
    db_session.execute(delete(ProfileRevision).where(ProfileRevision.person_id == person_id))
    db_session.execute(
        delete(AuditLog).where(
            AuditLog.target_type == "PERSON", AuditLog.target_id == person_id
        )
    )
    db_session.execute(delete(PersonJob).where(PersonJob.person_id == person_id))
    db_session.execute(delete(PersonSkill).where(PersonSkill.person_id == person_id))
    db_session.execute(
        delete(PersonExpertise).where(PersonExpertise.person_id == person_id)
    )
    db_session.execute(delete(PersonProfile).where(PersonProfile.person_id == person_id))
    db_session.execute(delete(Person).where(Person.id == person_id))
    db_session.commit()


def _login(client: TestClient, login_id: str, password: str = "Secret123!") -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"login_id": login_id, "password": password},
    )
    assert response.status_code == 200, response.text
    csrf = client.cookies.get("ts_csrf")
    assert csrf
    return csrf


def test_people_list_permissions(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = _create_user(db_session, login_id=f"u_{suffix}", password="Secret123!", role="USER")
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    try:
        assert client.get("/api/v1/people").status_code == 401
        _login(client, user.login_id)
        assert client.get("/api/v1/people").status_code == 200
        csrf = client.cookies.get("ts_csrf")
        client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        _login(client, admin.login_id)
        assert client.get("/api/v1/people").status_code == 200
    finally:
        _cleanup_user(db_session, user.id)
        _cleanup_user(db_session, admin.id)


def test_people_name_sort_uses_explicit_korean_collation() -> None:
    """Verify the SQL contract even on a database whose default order happens to agree."""
    from unittest.mock import MagicMock

    from sqlalchemy.dialects import postgresql

    from app.modules.people.repository import PeopleRepository

    db = MagicMock()
    db.execute.return_value.scalar_one.return_value = 0
    db.execute.return_value.all.return_value = []
    repo = PeopleRepository(db)

    for sort, expected in (
        (
            "name_asc",
            'person_profile.name COLLATE "ko-KR-x-icu" ASC, '
            "person.updated_at DESC, person.id ASC",
        ),
        ("updated_asc", "person.updated_at ASC"),
        ("updated_desc", "person.updated_at DESC"),
    ):
        db.reset_mock()
        assert repo.list_people(
            q=None,
            status=None,
            job_codes=None,
            grade=None,
            tech_codes=None,
            exp_codes=None,
            affiliation=None,
            analysis_status=None,
            sort=sort,
            page=2,
            page_size=10,
            include_deleted=False,
            is_admin=True,
        ) == ([], 0)
        assert db.execute.call_count == 2
        stmt = db.execute.call_args_list[1].args[0]
        compiled = stmt.compile(dialect=postgresql.dialect())
        sql = str(compiled)
        assert sql.split("ORDER BY ", 1)[1].split(" LIMIT", 1)[0].strip() == expected
        assert compiled.params["param_1"] == 10
        assert compiled.params["param_2"] == 10


def test_people_name_sort_korean_and_pagination(client: TestClient, db_session) -> None:
    """Exercise Korean/Latin names and exact ties through the authenticated list API."""
    from datetime import UTC, datetime, timedelta

    from app.db.models.person import Person, PersonProfile

    suffix = uuid.uuid4().hex[:8]
    affiliation = f"sorttest_{suffix}"
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_ids = []
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    tie_ids = sorted([uuid.uuid4(), uuid.uuid4()])
    # Deliberately insert in a different order than the expected result.
    fixtures = [
        (uuid.uuid4(), "Alpha", 6, affiliation, "ACTIVE"),
        (tie_ids[1], "가가", 2, affiliation, "ACTIVE"),
        (uuid.uuid4(), "한가", 5, affiliation, "ACTIVE"),
        (uuid.uuid4(), "가가", 1, affiliation, "ACTIVE"),
        (uuid.uuid4(), "나가", 4, affiliation, "ACTIVE"),
        (tie_ids[0], "가가", 2, affiliation, "ACTIVE"),
        (uuid.uuid4(), "김가", 3, affiliation, "ACTIVE"),
        (uuid.uuid4(), "가나", 7, affiliation, "DELETED"),
        (uuid.uuid4(), "가다", 8, f"outside_{suffix}", "ACTIVE"),
    ]
    try:
        for person_id, name, offset, company, status in fixtures:
            when = stamp + timedelta(days=offset)
            db_session.add(Person(
                id=person_id,
                status=status,
                updated_at=when,
                deleted_at=when if status == "DELETED" else None,
            ))
            person_ids.append(person_id)
        db_session.flush()
        for person_id, name, _, company, _ in fixtures:
            db_session.add(PersonProfile(
                person_id=person_id, name=name, affiliation_company=company,
            ))
        db_session.commit()

        assert client.get("/api/v1/people", params={"sort": "name_asc"}).status_code == 401
        _login(client, admin.login_id)

        def fetch(sort, page=1, size=100):
            response = client.get("/api/v1/people", params={
                "affiliation": affiliation,
                "sort": sort,
                "page": page,
                "page_size": size,
            })
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["meta"]["total"] == 7
            assert payload["meta"]["page"] == page
            assert payload["meta"]["page_size"] == size
            return payload["data"]

        expected_ids = [str(i) for i in (
            tie_ids[0], tie_ids[1], fixtures[3][0], fixtures[6][0],
            fixtures[4][0], fixtures[2][0], fixtures[0][0],
        )]
        full = fetch("name_asc")
        assert [r["name"] for r in full] == [
            "가가", "가가", "가가", "김가", "나가", "한가", "Alpha",
        ]
        assert [r["id"] for r in full] == expected_ids
        for size in (1, 2, 3):
            paged = [
                r["id"]
                for page in range(1, (7 + size - 1) // size + 1)
                for r in fetch("name_asc", page, size)
            ]
            assert paged == expected_ids
        assert fetch("name_asc", 8, 1) == []

        for sort, reverse in (("updated_asc", False), ("updated_desc", True)):
            rows = fetch(sort)
            assert {r["id"] for r in rows} == set(expected_ids)
            timestamps = [r["updated_at"] for r in rows]
            assert timestamps == sorted(timestamps, reverse=reverse)
    finally:
        db_session.rollback()
        for person_id in person_ids:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_create_profile_sets_revision_and_index_job(client: TestClient, db_session) -> None:
    from app.db.models.revision import AuditLog, ProfileRevision
    from app.db.models.search import SearchIndexJob

    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        response = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={
                "name": f"홍길동_{suffix}",
                "technical_grade": "EXPERT",
                "career_confirmed_months": 120,
                "affiliation_company": f"ABC_{suffix}",
            },
        )
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        person_id = uuid.UUID(data["id"])
        assert data["profile_version"] == 1
        assert data["profile"]["name"].startswith("홍길동_")
        assert "password" not in str(data)

        rev = db_session.execute(
            select(ProfileRevision).where(ProfileRevision.person_id == person_id)
        ).scalar_one()
        assert rev.revision_no == 1
        assert rev.source_type == "USER"
        assert "profile" in rev.snapshot_json

        job = db_session.execute(
            select(SearchIndexJob).where(SearchIndexJob.person_id == person_id)
        ).scalar_one()
        assert job.action == "REBUILD_PERSON"
        assert job.status == "PENDING"
        assert job.idempotency_key == f"people:{person_id}:profile:1:rebuild"

        audits = list(
            db_session.execute(
                select(AuditLog).where(
                    AuditLog.target_id == person_id,
                    AuditLog.action_type == "PERSON_CREATE",
                )
            ).scalars()
        )
        assert audits
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_user_cannot_mutate_people(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = _create_user(db_session, login_id=f"u_{suffix}", password="Secret123!", role="USER")
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": f"P_{suffix}"},
        )
        person_id = uuid.UUID(created.json()["data"]["id"])
        client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})

        ucsrf = _login(client, user.login_id)
        assert (
            client.post(
                "/api/v1/people",
                headers={"X-CSRF-Token": ucsrf},
                json={"name": "Nope"},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/v1/people/{person_id}/profile",
                headers={"X-CSRF-Token": ucsrf},
                json={"expected_profile_version": 1, "name": "X"},
            ).status_code
            == 403
        )
        assert client.get(f"/api/v1/people/{person_id}").status_code == 200
        assert client.get(f"/api/v1/people/{person_id}/revisions").status_code == 403
        assert (
            client.get(f"/api/v1/people/{person_id}/revisions/1/comparison").status_code
            == 403
        )
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, user.id)
        _cleanup_user(db_session, admin.id)


def test_profile_optimistic_lock(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": f"Lock_{suffix}"},
        )
        person_id = uuid.UUID(created.json()["data"]["id"])

        ok = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 1, "name": f"Lock2_{suffix}"},
        )
        assert ok.status_code == 200
        assert ok.json()["data"]["profile_version"] == 2

        stale = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 1, "name": "Stale"},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "PROFILE_VERSION_CONFLICT"
        assert client.get(f"/api/v1/people/{person_id}").json()["data"]["profile"]["name"].startswith(
            "Lock2_"
        )
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_jobs_skills_expertise_and_filters(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    job = f"JOB-AI-{suffix}"
    tech = f"TECH-PY-{suffix}"
    exp = f"EXP-RAG-{suffix}"
    _ensure_code(db_session, job, "JOB", "AI개발자")
    _ensure_code(db_session, tech, "TECH", "Python")
    _ensure_code(db_session, exp, "EXP", "RAG")
    # inactive code still displayable when linked
    inactive_tech = f"TECH-OLD-{suffix}"
    _ensure_code(db_session, inactive_tech, "TECH", "Legacy")
    from app.db.models.code import CodeMaster

    row = db_session.get(CodeMaster, inactive_tech)
    row.is_active = False
    db_session.add(row)
    db_session.commit()

    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={
                "name": f"Filter_{suffix}",
                "affiliation_company": f"Corp_{suffix}",
                "technical_grade": "ADVANCED",
            },
        )
        person_id = uuid.UUID(created.json()["data"]["id"])

        jobs = client.put(
            f"/api/v1/people/{person_id}/jobs",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 1,
                "jobs": [{"job_code": job, "job_type": "PRIMARY", "sort_order": 0}],
            },
        )
        assert jobs.status_code == 200, jobs.text
        assert jobs.json()["data"]["profile_version"] == 2

        bad_type = client.put(
            f"/api/v1/people/{person_id}/skills",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 2,
                "skills": [{"tech_code": exp}],
            },
        )
        assert bad_type.status_code == 400
        assert bad_type.json()["code"] == "INVALID_TECH_CODE"

        skills = client.put(
            f"/api/v1/people/{person_id}/skills",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 2,
                "skills": [
                    {
                        "tech_code": tech,
                        "experience_months": 60,
                        "is_representative": True,
                    },
                    {"tech_code": inactive_tech, "is_representative": False},
                ],
            },
        )
        assert skills.status_code == 200, skills.text

        expertise = client.put(
            f"/api/v1/people/{person_id}/expertise",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 3,
                "expertise": [{"exp_code": exp, "evidence_type": "EXPLICIT"}],
            },
        )
        assert expertise.status_code == 200, expertise.text
        assert expertise.json()["data"]["profile_version"] == 4

        detail = client.get(f"/api/v1/people/{person_id}").json()["data"]
        assert any(s["code"] == inactive_tech for s in detail["skills"])
        assert any(e["code"] == exp and e["name"] == "RAG" for e in detail["expertise"])
        assert detail["jobs"] and detail["jobs"][0].get("id")
        assert detail["skills"] and all(s.get("id") for s in detail["skills"])
        assert detail["expertise"] and all(e.get("id") for e in detail["expertise"])

        listed = client.get(
            "/api/v1/people",
            params={
                "q": f"Filter_{suffix}",
                "job_codes": job,
                "tech_codes": tech,
                "exp_codes": exp,
                "grade": "ADVANCED",
                "affiliation": f"Corp_{suffix}",
            },
        )
        assert listed.status_code == 200
        assert any(item["id"] == str(person_id) for item in listed.json()["data"])

        # AND across categories: wrong tech should exclude
        miss = client.get(
            "/api/v1/people",
            params={"job_codes": job, "tech_codes": "TECH-NOPE"},
        )
        assert miss.status_code == 200
        assert all(item["id"] != str(person_id) for item in miss.json()["data"])

        # duplicate skill rejected
        dup = client.put(
            f"/api/v1/people/{person_id}/skills",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 4,
                "skills": [{"tech_code": tech}, {"tech_code": tech}],
            },
        )
        assert dup.status_code == 400
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        for code in (job, tech, exp, inactive_tech):
            from app.db.models.code import CodeAlias, CodeMaster

            db_session.execute(delete(CodeAlias).where(CodeAlias.code == code))
            db_session.execute(delete(CodeMaster).where(CodeMaster.code == code))
        db_session.commit()
        _cleanup_user(db_session, admin.id)


def test_status_soft_delete_and_csrf(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": f"Del_{suffix}"},
        )
        person_id = uuid.UUID(created.json()["data"]["id"])

        no_csrf = client.patch(
            f"/api/v1/people/{person_id}",
            json={"status": "ARCHIVED"},
        )
        assert no_csrf.status_code == 403

        archived = client.patch(
            f"/api/v1/people/{person_id}",
            headers={"X-CSRF-Token": csrf},
            json={"status": "ARCHIVED"},
        )
        assert archived.status_code == 200
        assert archived.json()["data"]["profile_version"] == 1

        deleted = client.patch(
            f"/api/v1/people/{person_id}",
            headers={"X-CSRF-Token": csrf},
            json={"status": "DELETED"},
        )
        assert deleted.status_code == 200
        from app.db.models.person import Person

        person = db_session.get(Person, person_id)
        assert person.status == "DELETED"
        assert person.deleted_at is not None

        default_list = client.get("/api/v1/people", params={"q": f"Del_{suffix}"})
        assert all(item["id"] != str(person_id) for item in default_list.json()["data"])
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_revisions_latest_first(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": f"Rev_{suffix}"},
        )
        person_id = uuid.UUID(created.json()["data"]["id"])
        client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 1, "profile_summary": "updated"},
        )
        revs = client.get(f"/api/v1/people/{person_id}/revisions")
        assert revs.status_code == 200
        data = revs.json()["data"]
        assert [r["revision_no"] for r in data] == [2, 1]
        assert data[0]["snapshot"]["profile"]["profile_summary"] == "updated"
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_revision_comparison_exact_pair_and_pagination(client: TestClient, db_session) -> None:
    """Use only synthetic rows for two test people; no production fixtures."""
    from app.db.models.revision import AuditLog, ProfileRevision
    from app.db.models.search import SearchIndexJob

    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_ids = []
    try:
        unknown = uuid.uuid4()
        assert client.get(f"/api/v1/people/{unknown}/revisions/1/comparison").status_code == 401
        csrf = _login(client, admin.login_id)
        for label in ("Main", "Other"):
            response = client.post(
                "/api/v1/people",
                headers={"X-CSRF-Token": csrf},
                json={"name": f"{label}_{suffix}"},
            )
            assert response.status_code == 201, response.text
            person_ids.append(uuid.UUID(response.json()["data"]["id"]))
        person_id, other_id = person_ids

        # Deliberately omit v2 for the main person, and create enough history
        # that v16 and v15 lie on opposite sides of a ten-row page boundary.
        db_session.add_all(
            [
                ProfileRevision(
                    person_id=person_id,
                    revision_no=no,
                    source_type="AI_CONFIRMED" if no == 16 else "USER",
                    created_by=admin.id if no != 15 else None,
                    snapshot_json={"profile": {"name": f"synthetic-{no}", "profile_version": no}},
                )
                for no in range(3, 26)
            ]
        )
        # A different person has v2 only. It must never be used as the
        # predecessor of the main person's v3.
        db_session.execute(
            delete(ProfileRevision).where(ProfileRevision.person_id == other_id)
        )
        db_session.add(
            ProfileRevision(
                person_id=other_id,
                revision_no=2,
                source_type="MIGRATION",
                snapshot_json={"profile": {"name": "other-only"}},
            )
        )
        db_session.commit()

        def counts():
            from sqlalchemy import func

            return tuple(
                db_session.scalar(select(func.count()).select_from(model).where(predicate))
                for model, predicate in (
                    (ProfileRevision, ProfileRevision.person_id.in_(person_ids)),
                    (AuditLog, AuditLog.target_id.in_(person_ids)),
                    (SearchIndexJob, SearchIndexJob.person_id.in_(person_ids)),
                )
            )

        before = counts()
        root = f"/api/v1/people/{person_id}/revisions"

        def compare(no):
            response = client.get(f"{root}/{no}/comparison")
            assert response.status_code == 200, response.text
            return response.json()["data"]

        page1 = client.get(root, params={"page": 1, "page_size": 10}).json()
        page2 = client.get(root, params={"page": 2, "page_size": 10}).json()
        assert page1["meta"]["total"] == 24
        assert [r["revision_no"] for r in page1["data"]] == list(range(25, 15, -1))
        assert page2["data"][0]["revision_no"] == 15

        pair = compare(16)
        assert pair["current"] == page1["data"][-1]
        assert pair["previous"] == page2["data"][0]
        assert pair["current"]["source_type"] == "AI_CONFIRMED"
        assert pair["current"]["created_by_name"] == "Tester"
        assert pair["previous"]["created_by"] is None
        assert pair["previous"]["created_by_name"] is None
        assert pair["previous"]["snapshot"]["profile"]["name"] == "synthetic-15"

        # Insert a newer revision: selected historical pair must not shift.
        db_session.add(
            ProfileRevision(
                person_id=person_id,
                revision_no=26,
                source_type="SYSTEM",
                snapshot_json={"profile": {"profile_version": 26}},
            )
        )
        db_session.commit()
        after_insert = counts()
        assert after_insert == (before[0] + 1, before[1], before[2])
        assert compare(16) == pair
        assert compare(26)["previous"]["revision_no"] == 25

        gap = compare(3)
        assert gap["current"]["revision_no"] == 3
        assert gap["previous"]["revision_no"] == 1
        assert compare(1)["previous"] is None

        other_root = f"/api/v1/people/{other_id}/revisions"
        other = client.get(f"{other_root}/2/comparison")
        assert other.status_code == 200, other.text
        assert other.json()["data"]["previous"] is None
        assert other.json()["data"]["current"]["snapshot"]["profile"]["name"] == "other-only"

        for url in (
            f"{root}/2/comparison",
            f"{root}/27/comparison",
            f"{other_root}/25/comparison",
            f"/api/v1/people/{unknown}/revisions/1/comparison",
        ):
            assert client.get(url).status_code == 404

        for no in ("0", "-1", "2147483648", "abc"):
            assert client.get(f"{root}/{no}/comparison").status_code in (400, 422)

        assert counts() == after_insert
    finally:
        db_session.rollback()
        for person_id in person_ids:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_profile_patch_name_and_length_validation(client: TestClient, db_session) -> None:
    """Omit vs explicit null for name; VARCHAR max lengths rejected as 4xx."""
    from app.db.models.person import PersonProfile

    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    original_name = f"Keep_{suffix}"
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": original_name, "email": "a@example.com"},
        )
        assert created.status_code == 201, created.text
        person_id = uuid.UUID(created.json()["data"]["id"])

        omit = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 1, "profile_summary": "summary-only"},
        )
        assert omit.status_code == 200, omit.text
        assert omit.json()["data"]["profile"]["name"] == original_name
        assert omit.json()["data"]["profile_version"] == 2

        renamed = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 2, "name": f"New_{suffix}"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["data"]["profile"]["name"] == f"New_{suffix}"
        assert renamed.json()["data"]["profile_version"] == 3

        for bad_name in (None, "", "   "):
            bad = client.patch(
                f"/api/v1/people/{person_id}/profile",
                headers={"X-CSRF-Token": csrf},
                json={"expected_profile_version": 3, "name": bad_name},
            )
            assert bad.status_code == 422, bad.text
            db_session.expire_all()
            profile = db_session.get(PersonProfile, person_id)
            assert profile is not None
            assert profile.name == f"New_{suffix}"
            assert profile.profile_version == 3

        email_ok = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 3, "email": "e" * 243 + "@example.com"},
        )
        assert email_ok.status_code == 200, email_ok.text
        assert len(email_ok.json()["data"]["profile"]["email"]) == 255
        assert email_ok.json()["data"]["profile_version"] == 4

        email_over = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 4, "email": "x" * 256},
        )
        assert email_over.status_code == 422, email_over.text

        aff_over = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 4, "affiliation_company": "A" * 301},
        )
        assert aff_over.status_code == 422, aff_over.text

        phone_over = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={"expected_profile_version": 4, "phone": "1" * 51},
        )
        assert phone_over.status_code == 422, phone_over.text

        # Failed validation must not leave the session unusable.
        recover = client.patch(
            f"/api/v1/people/{person_id}/profile",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 4,
                "department": f"Dept_{suffix}",
            },
        )
        assert recover.status_code == 200, recover.text
        assert recover.json()["data"]["profile_version"] == 5
        assert recover.json()["data"]["profile"]["name"] == f"New_{suffix}"
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)


def test_deleted_person_detail_rbac_and_restore(client: TestClient, db_session) -> None:
    """USER cannot see DELETED detail; ADMIN can view and restore via status."""
    from app.db.models.person import Person

    suffix = uuid.uuid4().hex[:8]
    admin = _create_user(db_session, login_id=f"a_{suffix}", password="Secret123!", role="ADMIN")
    user = _create_user(db_session, login_id=f"u_{suffix}", password="Secret123!", role="USER")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": f"Gone_{suffix}"},
        )
        assert created.status_code == 201, created.text
        person_id = uuid.UUID(created.json()["data"]["id"])

        deleted = client.patch(
            f"/api/v1/people/{person_id}",
            headers={"X-CSRF-Token": csrf},
            json={"status": "DELETED"},
        )
        assert deleted.status_code == 200, deleted.text

        admin_detail = client.get(f"/api/v1/people/{person_id}")
        assert admin_detail.status_code == 200, admin_detail.text
        assert admin_detail.json()["data"]["status"] == "DELETED"

        # Switch to USER session
        admin_csrf = client.cookies.get("ts_csrf")
        client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": admin_csrf})
        _login(client, user.login_id)

        user_detail = client.get(f"/api/v1/people/{person_id}")
        assert user_detail.status_code == 404, user_detail.text

        user_list = client.get("/api/v1/people", params={"q": f"Gone_{suffix}"})
        assert user_list.status_code == 200
        assert all(item["id"] != str(person_id) for item in user_list.json()["data"])

        user_deleted_filter = client.get("/api/v1/people", params={"status": "DELETED"})
        assert user_deleted_filter.status_code == 400, user_deleted_filter.text

        user_csrf = client.cookies.get("ts_csrf")
        client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": user_csrf})
        csrf = _login(client, admin.login_id)

        restored = client.patch(
            f"/api/v1/people/{person_id}",
            headers={"X-CSRF-Token": csrf},
            json={"status": "ACTIVE"},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["data"]["status"] == "ACTIVE"

        db_session.expire_all()
        person = db_session.get(Person, person_id)
        assert person is not None
        assert person.status == "ACTIVE"
        assert person.deleted_at is None

        # USER can see restored person again
        admin_csrf = client.cookies.get("ts_csrf")
        client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": admin_csrf})
        _login(client, user.login_id)
        assert client.get(f"/api/v1/people/{person_id}").status_code == 200
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        _cleanup_user(db_session, admin.id)
        _cleanup_user(db_session, user.id)


def test_replace_jobs_rejects_multiple_primary(client: TestClient, db_session) -> None:
    suffix = uuid.uuid4().hex[:8]
    job_a = f"JOB-A-{suffix}"
    job_b = f"JOB-B-{suffix}"
    job_c = f"JOB-C-{suffix}"
    _ensure_code(db_session, job_a, "JOB", "직무A")
    _ensure_code(db_session, job_b, "JOB", "직무B")
    _ensure_code(db_session, job_c, "JOB", "직무C")

    admin = _create_user(db_session, login_id=f"pj_{suffix}", password="Secret123!", role="ADMIN")
    person_id = None
    try:
        csrf = _login(client, admin.login_id)
        created = client.post(
            "/api/v1/people",
            headers={"X-CSRF-Token": csrf},
            json={"name": f"JobGuard_{suffix}"},
        )
        assert created.status_code == 201, created.text
        person_id = uuid.UUID(created.json()["data"]["id"])

        ok = client.put(
            f"/api/v1/people/{person_id}/jobs",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 1,
                "jobs": [
                    {"job_code": job_a, "job_type": "PRIMARY", "sort_order": 0},
                    {"job_code": job_b, "job_type": "SECONDARY", "sort_order": 1},
                    {"job_code": job_c, "job_type": "SECONDARY", "sort_order": 2},
                ],
            },
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["data"]["profile_version"] == 2
        types = [j["job_type"] for j in ok.json()["data"]["jobs"]]
        assert types.count("PRIMARY") == 1

        bad = client.put(
            f"/api/v1/people/{person_id}/jobs",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_profile_version": 2,
                "jobs": [
                    {"job_code": job_a, "job_type": "PRIMARY", "sort_order": 0},
                    {"job_code": job_b, "job_type": "PRIMARY", "sort_order": 1},
                ],
            },
        )
        assert bad.status_code == 400
        assert bad.json()["code"] == "VALIDATION_ERROR"
        assert "주직무" in bad.json()["detail"]

        detail = client.get(f"/api/v1/people/{person_id}").json()["data"]
        assert detail["profile_version"] == 2
        assert [j["job_type"] for j in detail["jobs"]].count("PRIMARY") == 1
        assert {j["code"] for j in detail["jobs"]} == {job_a, job_b, job_c}
    finally:
        if person_id:
            _cleanup_person(db_session, person_id)
        for code in (job_a, job_b, job_c):
            from app.db.models.code import CodeAlias, CodeMaster

            db_session.execute(delete(CodeAlias).where(CodeAlias.code == code))
            db_session.execute(delete(CodeMaster).where(CodeMaster.code == code))
        db_session.commit()
        _cleanup_user(db_session, admin.id)
