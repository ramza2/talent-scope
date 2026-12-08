"""V46 integration: synthetic fixtures ONLY in a fresh isolated migrated DB.

This test writes synthetic rows. The actual inventory runs in a read-only
transaction. Never run with a production database or service environment.
"""
from datetime import date, datetime, timezone
from uuid import uuid4
import os

from sqlalchemy import text
from sqlalchemy.engine import make_url

from v46_project_evidence_dry_run import inventory

DB = "talentscope_v46_test"
URL = make_url(os.environ["DATABASE_URL"])
if (os.environ.get("APP_ENV") != "test" or URL.host != "v46-pg"
        or URL.database != DB or URL.username != "v46test"):
    raise SystemExit("ISOLATED_TEST_DB_REQUIRED")

import app.db.models  # noqa: E402,F401
from app.db.base import Base
from app.db.session import engine

T1 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)
T3 = datetime(2026, 11, 3, 0, 0, tzinfo=timezone.utc)
CODE = "TECH-V46-SYNTHETIC"
DOC = "DOC-V46-SYNTHETIC"


def add(conn, table, **values):
    conn.execute(Base.metadata.tables[table].insert().values(**values))


def fixture(conn, scenario):
    person, pid, run, doc, page, group, evid, diff = (uuid4() for _ in range(8))
    other = uuid4()
    add(conn, "person", id=person)
    add(conn, "person_profile", person_id=person, name="Synthetic",
        profile_version=3 if scenario == "reverted" else 2)
    if scenario == "wrong_owner":
        add(conn, "person", id=other)
    add(conn, "analysis_run", id=run, person_id=person, status="CONFIRMED",
        confirmed_at=T1, created_at=T1)
    add(conn, "project", id=pid, person_id=person, project_name="Synthetic",
        customer_name="Test", start_date=date(2020, 1, 1), end_date=date(2020, 12, 31),
        source_type="USER", source_analysis_run_id=run, project_summary="Edited",
        deleted_at=T3 if scenario == "deleted" else None)
    add(conn, "project_skill", project_id=pid, tech_code=CODE)
    add(conn, "document_group", id=group, person_id=other if scenario == "wrong_owner" else person,
        document_type_code=DOC, title="Synthetic")
    add(conn, "document", id=doc, document_group_id=group, version_no=1,
        is_latest=scenario != "old_document", original_filename="synthetic.docx",
        file_size=1, storage_key="synthetic/" + str(doc), sha256="a"*64,
        processing_status="READY")
    add(conn, "document_page", id=page, document_id=doc, page_no=1,
        extracted_text="Synthetic Oracle task", extraction_method="TEXT_PARSER")
    add(conn, "analysis_run_document", analysis_run_id=run, document_id=doc)
    add(conn, "evidence", id=evid, document_id=doc, document_page_id=page, page_no=1,
        quote_text="Oracle", char_start=10, char_end=15 if scenario == "offset" else 16,
        extraction_method="TEXT_PARSER")
    refs = [{"document_id": str(doc), "page_no": 1, "quote_text": "Oracle"}]
    new = {"code": CODE, "source_refs": refs}
    field, path = "skills", "projects[0].skills[0]"
    if scenario == "root":
        field, path = None, "projects[0]"
    if scenario == "scalar":
        field, path = "customer_name", "projects[0].customer_name"
        new = {"value": "Test", "source_refs": refs}  # quote does not contain Test
    add(conn, "analysis_diff_item", id=diff, analysis_run_id=run,
        entity_type="PROJECT", existing_target_id=pid, field_name=field,
        candidate_path=path, change_type="UPDATE",
        review_status="REJECTED" if scenario == "rejected" else "ACCEPTED",
        new_value=new)
    add(conn, "analysis_diff_evidence", diff_item_id=diff, evidence_id=evid)
    if scenario == "duplicate_diff":
        diff2 = uuid4()
        add(conn, "analysis_diff_item", id=diff2, analysis_run_id=run,
            entity_type="PROJECT", existing_target_id=pid, field_name=field,
            candidate_path=path, change_type="UPDATE", review_status="ACCEPTED", new_value=new)
        add(conn, "analysis_diff_evidence", diff_item_id=diff2, evidence_id=evid)
    if scenario == "existing":
        add(conn, "evidence_link", evidence_id=evid, target_type="PROJECT",
            target_id=pid, field_name="skills:"+CODE, relation_type="SUPPORTS")
    snap = dict(id=str(pid), project_name="Synthetic", customer_name="Test",
                start_date="2020-01-01", end_date="2020-12-31", duration_months=None,
                responsibilities=None, project_summary="Original", skills=[{"code":CODE}],
                jobs=[], expertise=[], business_domains=[], customer_types=[])
    add(conn, "profile_revision", person_id=person, revision_no=1,
        snapshot_json={"projects":[snap]}, source_type="AI_CONFIRMED",
        source_analysis_run_id=run, created_at=T1)
    add(conn, "audit_log", action_type="ANALYSIS_CONFIRM", target_type="ANALYSIS_RUN",
        target_id=run, created_at=T1,
        metadata_json={"person_id":str(person),"profile_version":1,"skipped_diff_count":0})
    before = dict(id=str(pid), person_id=str(person), customer_name="Test",
                  tech_codes=[CODE], project_summary="Original")
    after = dict(before, project_summary="Edited")
    if scenario == "reverted":
        after["tech_codes"] = []
    if scenario != "gap":
        add(conn, "profile_revision", person_id=person, revision_no=2,
            source_type="USER", created_at=T2,
            snapshot_json={"projects":[dict(snap, project_summary="Edited",
                 skills=[] if scenario == "reverted" else snap["skills"])]})
    add(conn, "audit_log", action_type="PROJECT_UPDATE", target_type="PROJECT",
        target_id=pid, created_at=T2, before_json=before, after_json=after)
    if scenario == "reverted":
        add(conn, "profile_revision", person_id=person, revision_no=3,
            source_type="USER", created_at=T3,
            snapshot_json={"projects":[dict(snap, project_summary="Edited")]})
    return pid


def read_inventory(limit):
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            assert conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
            result = inventory(conn, limit)
            assert conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
            conn.rollback()
            return result


def main():
    with engine.begin() as conn:
        assert conn.execute(text("SELECT current_database()")).scalar_one() == DB
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0004_analysis_deferred_status"
        for table in ("person", "project", "analysis_run", "evidence_link"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        add(conn, "code_master", code=CODE, code_type="TECH", name="Synthetic Oracle")
        add(conn, "code_master", code=DOC, code_type="DOC_TYPE", name="Synthetic")
        for scenario in ("safe", "duplicate_diff", "existing", "wrong_owner",
                         "old_document", "offset", "root", "scalar", "rejected",
                         "reverted", "gap", "deleted"):
            fixture(conn, scenario)

    full = read_inventory(200)
    assert full["scanned_diffs"] == 13, full
    assert full["unique_candidate_links"] == 2, full
    assert full["unique_candidate_projects"] == 2, full
    assert full["diff_classifications"] == {
        "SAFE_CANDIDATE": 3, "REVIEW_REQUIRED": 6, "EXCLUDED": 4
    }, full
    assert full["candidate_links_by_field"] == {"skills":2}, full
    assert not full["truncated"], full
    limited = read_inventory(1)
    assert limited["truncated"] and limited["scanned_diffs"] == 1
    assert read_inventory(200) == full
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM evidence_link")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM analysis_diff_evidence")).scalar_one() == 13
    print("V46_POSTGRES_SYNTHETIC_CASES=12")
    print("V46_POSTGRES_CLASSIFICATION=PASS")
    print("V46_DUPLICATE_AND_EXISTING_LINK_GUARD=PASS")
    print("V46_LIMIT_AND_REPEATABILITY=PASS")
    print("V46_READ_ONLY_LINK_COUNTS=PASS")
    print("TALENTSCOPE_V46C_POSTGRES_PASS")


if __name__ == "__main__":
    main()
