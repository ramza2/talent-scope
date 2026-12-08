"""V46 B: bounded, read-only reconstruction candidate inventory. No apply mode.

Run in the pinned backend environment. Output counts only, never business values,
document text, identifiers or credentials. SAFE_CANDIDATE means eligible for
further review, not proof of an actual historical link or approval to insert.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
import re

CUTOFF = datetime.fromisoformat("2026-12-08T16:11:02+09:00")
SCALARS = ("project_name", "customer_name", "start_date", "end_date",
           "duration_months", "responsibilities", "project_summary")
IDENTITY = SCALARS[:4]
RELATIONS = {
    "jobs": ("JOB", "job_codes"),
    "skills": ("TECH", "tech_codes"),
    "expertise": ("EXP", "exp_codes"),
    "business_domains": ("BIZ", "biz_codes"),
    "customer_types": ("CUSTOMER_TYPE", "customer_type_codes"),
}
MISSING = object()


def project_value(project, field, code=None):
    if not isinstance(project, dict):
        return MISSING
    if field in SCALARS:
        return project.get(field, MISSING)
    rows = project.get(field)
    if not isinstance(rows, list) or any(not isinstance(x, dict) for x in rows):
        return MISSING
    matches = [x for x in rows if x.get("code") == code]
    if len(matches) != 1:
        return MISSING
    if field == "expertise":
        value = matches[0].get("evidence_type")
        return value if value in ("EXPLICIT", "INFERRED") else MISSING
    return code


def parse_diff(d):
    """Only explicit target child diffs; root refs cannot identify nested fields."""
    if d["review_status"] in ("REJECTED", "MODIFIED", "PENDING"):
        return "EXCLUDED", "UNAPPROVED_OR_MODIFIED", None
    if d["review_status"] != "ACCEPTED":
        return "REVIEW_REQUIRED", "OTHER_DECISION", None
    field = d["field_name"]
    path = d["candidate_path"] or ""
    if not field:
        return "REVIEW_REQUIRED", "ROOT_OR_NESTED_MAPPING", None
    if not d["existing_target_id"]:
        return "REVIEW_REQUIRED", "NO_EXPLICIT_TARGET", None
    if d["change_type"] not in ("NEW", "UPDATE", "CONFLICT", "REVIEW"):
        return "REVIEW_REQUIRED", "UNSUPPORTED_CHANGE", None
    value = d["new_value"]
    if not isinstance(value, dict) or not isinstance(value.get("source_refs"), list):
        return "REVIEW_REQUIRED", "NO_FIELD_REFS", None
    if d.get("decided_value") is not None:
        return "REVIEW_REQUIRED", "DECIDED_VALUE_PRESENT", None
    if field in SCALARS:
        if not re.fullmatch(r"projects\[\d+\]\." + re.escape(field), path):
            return "REVIEW_REQUIRED", "PATH_MISMATCH", None
        if set(value) != {"value", "source_refs"}:
            return "REVIEW_REQUIRED", "SCALAR_SHAPE", None
        expected = value["value"]
        # Scalar refs are often inherited from the project root. Only exact
        # nontrivial string literals present in the quote qualify in phase B.
        if not isinstance(expected, str) or len(expected.strip()) < 3:
            return "REVIEW_REQUIRED", "SCALAR_LITERAL_UNPROVEN", None
        if expected != expected.strip():
            return "REVIEW_REQUIRED", "SCALAR_NORMALIZATION", None
        return None, None, (field, None, expected, value["source_refs"])
    if field not in RELATIONS:
        return "EXCLUDED", "UNKNOWN_FIELD", None
    if not re.fullmatch(r"projects\[\d+\]\." + re.escape(field) + r"\[\d+\]", path):
        return "REVIEW_REQUIRED", "PATH_MISMATCH", None
    code = value.get("code")
    if not isinstance(code, str) or not code or code != code.strip():
        return "REVIEW_REQUIRED", "NO_EXACT_CODE", None
    expected = code
    if field == "expertise":
        expected = value.get("evidence_type") or "EXPLICIT"
        if expected not in ("EXPLICIT", "INFERRED"):
            return "REVIEW_REQUIRED", "EXP_TYPE_UNKNOWN", None
    return None, None, (field, code, expected, value["source_refs"])


def stable_history(project_id, field, code, expected, revisions, version, current):
    """Require every profile revision from the original confirm to current."""
    if not revisions or [r["revision_no"] for r in revisions] != list(
        range(revisions[0]["revision_no"], version + 1)
    ):
        return "REVIEW_REQUIRED", "REVISION_GAP"
    origin = revisions[0]["project"]
    if not isinstance(origin, dict):
        return "REVIEW_REQUIRED", "MISSING_CONFIRM_SNAPSHOT"
    anchors = [origin.get(k, MISSING) for k in IDENTITY]
    if MISSING in anchors:
        return "REVIEW_REQUIRED", "IDENTITY_UNPROVEN"
    if not isinstance(current, dict):
        return "EXCLUDED", "PROJECT_NOT_LIVE"
    for project in [r["project"] for r in revisions] + [current]:
        if not isinstance(project, dict) or project.get("id") != project_id:
            return "REVIEW_REQUIRED", "PROJECT_HISTORY_UNPROVEN"
        if [project.get(k, MISSING) for k in IDENTITY] != anchors:
            return "EXCLUDED", "IDENTITY_CHANGED"
        if project_value(project, field, code) != expected:
            return "EXCLUDED", "VALUE_CHANGED_OR_MISSING"
    return None, None


def audit_supports(audit, project_id, person_id, field, code, expected, revisions):
    # Revision and audit timestamps use PostgreSQL transaction now().
    # Both adjacent snapshots must be present; before/after audit agrees too.
    matches = [i for i, r in enumerate(revisions)
               if r["created_at"] == audit["created_at"] and r["source_type"] == "USER"]
    if len(matches) != 1 or matches[0] == 0:
        return False
    for obj in (audit["before_json"], audit["after_json"]):
        if not isinstance(obj, dict):
            return False
        if obj.get("id") != project_id or obj.get("person_id") != person_id:
            return False
        if field in SCALARS:
            if obj.get(field, MISSING) != expected:
                return False
        else:
            codes = obj.get(RELATIONS[field][1])
            if not isinstance(codes, list) or codes.count(code) != 1:
                return False
    return True


def evidence_supports(e, refs, field, expected):
    """Exact direct source ref + live same-document page and parser offsets."""
    if not e["allowed_document"] or not e["live_document"] or not e["same_person"]:
        return False
    quote = e["quote_text"]
    if not isinstance(quote, str) or not quote.strip():
        return False
    if not e["page_matches"] or e["extraction_method"] not in (
        "TEXT_PARSER", "OCR", "HYBRID"
    ):
        return False
    if not e["offset_matches"]:
        return False
    if not any(
        isinstance(r, dict)
        and str(r.get("document_id")) == str(e["document_id"])
        and str(r.get("page_no")) == str(e["page_no"])
        and isinstance(r.get("quote_text"), str)
        and r["quote_text"].strip() == quote
        for r in refs
    ):
        return False
    return field not in SCALARS or expected in quote


CANDIDATES = """
SELECT d.id, d.analysis_run_id, d.existing_target_id, d.field_name,
       d.candidate_path, d.change_type, d.review_status, d.new_value,
       d.decided_value, r.person_id, r.confirmed_at
FROM analysis_diff_item d
JOIN analysis_run r ON r.id = d.analysis_run_id
WHERE d.entity_type = 'PROJECT' AND r.status = 'CONFIRMED'
  AND r.confirmed_at < :cutoff
  AND EXISTS (SELECT 1 FROM analysis_diff_evidence e WHERE e.diff_item_id = d.id)
  AND EXISTS (
      SELECT 1 FROM audit_log a JOIN project p ON p.id = a.target_id
      WHERE a.target_type = 'PROJECT' AND a.action_type = 'PROJECT_UPDATE'
        AND p.person_id = r.person_id
        AND a.created_at > r.confirmed_at AND a.created_at < :cutoff
        AND (d.existing_target_id IS NULL OR d.field_name IS NULL
             OR p.id = d.existing_target_id)
  )
ORDER BY d.id LIMIT :cap
"""
CURRENT = """
SELECT p.id::text AS id, p.project_name, p.customer_name,
       p.start_date::text AS start_date, p.end_date::text AS end_date,
       p.duration_months, p.responsibilities, p.project_summary,
       pp.profile_version,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('code', job_code)), '[]')
        FROM project_job WHERE project_id = p.id) AS jobs,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('code', tech_code)), '[]')
        FROM project_skill WHERE project_id = p.id) AS skills,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('code', exp_code,
                    'evidence_type', evidence_type)), '[]')
        FROM project_expertise WHERE project_id = p.id) AS expertise,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('code', biz_code)), '[]')
        FROM project_business_domain WHERE project_id = p.id) AS business_domains,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('code', customer_type_code)), '[]')
        FROM project_customer_type WHERE project_id = p.id) AS customer_types
FROM project p JOIN person pe ON pe.id = p.person_id
JOIN person_profile pp ON pp.person_id = pe.id
WHERE p.id = :pid AND p.person_id = :person
  AND p.deleted_at IS NULL AND pe.deleted_at IS NULL AND pe.status <> 'DELETED'
"""
EVIDENCES = """
SELECT e.id, e.document_id, e.page_no, e.quote_text, e.extraction_method,
       EXISTS (SELECT 1 FROM analysis_run_document ard
           WHERE ard.analysis_run_id = :run AND ard.document_id = e.document_id)
           AS allowed_document,
       (doc.deleted_at IS NULL AND grp.deleted_at IS NULL AND doc.is_latest
           AND doc.processing_status = 'READY') AS live_document,
       (grp.person_id = :person) AS same_person,
       (pg.id = e.document_page_id AND pg.document_id = e.document_id
           AND pg.page_no = e.page_no) AS page_matches,
       CASE WHEN e.char_start >= 0 AND e.char_end > e.char_start
                 AND e.char_end <= length(pg.extracted_text)
                 AND e.char_end - e.char_start = length(e.quote_text)
            THEN substring(pg.extracted_text FROM e.char_start + 1
                           FOR e.char_end - e.char_start) = e.quote_text
            ELSE FALSE END AS offset_matches,
       (SELECT count(*) FROM evidence_link l
        WHERE l.evidence_id = e.id AND l.target_type = 'PROJECT'
          AND l.target_id = :pid AND l.field_name = :link_field
          AND l.relation_type = 'SUPPORTS') AS existing_links
FROM analysis_diff_evidence de JOIN evidence e ON e.id = de.evidence_id
JOIN document doc ON doc.id = e.document_id
JOIN document_group grp ON grp.id = doc.document_group_id
LEFT JOIN document_page pg ON pg.id = e.document_page_id
WHERE de.diff_item_id = :diff
ORDER BY e.id LIMIT 101
"""


def inventory(conn, limit):
    from sqlalchemy import text

    def rows(sql, **params):
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]

    candidates = rows(CANDIDATES, cutoff=CUTOFF, cap=limit + 1)
    truncated = len(candidates) > limit
    counts = Counter()
    reasons = Counter()
    fields = Counter()
    safe_links = set()
    safe_projects = set()

    def record(status, reason):
        counts[status] += 1
        reasons[reason] += 1

    for d in candidates[:limit]:
        status, reason, parsed = parse_diff(d)
        if status:
            record(status, reason)
            continue
        field, code, expected, refs = parsed
        pid, person, run = d["existing_target_id"], d["person_id"], d["analysis_run_id"]
        current = rows(CURRENT, pid=pid, person=person)
        if len(current) != 1:
            record("EXCLUDED", "PROJECT_NOT_LIVE_OR_OWNED")
            continue
        current = current[0]
        if code is not None:
            catalog = rows("SELECT code FROM code_master WHERE code=:code "
                           "AND code_type=:kind AND is_active IS TRUE",
                           code=code, kind=RELATIONS[field][0])
            if len(catalog) != 1:
                record("EXCLUDED", "CODE_NOT_ACTIVE_OR_WRONG_TYPE")
                continue
        origins = rows("SELECT revision_no FROM profile_revision "
                       "WHERE source_analysis_run_id=:run AND person_id=:person "
                       "AND source_type='AI_CONFIRMED' LIMIT 2", run=run, person=person)
        confirms = rows("SELECT metadata_json FROM audit_log "
                        "WHERE target_type='ANALYSIS_RUN' AND target_id=:run "
                        "AND action_type='ANALYSIS_CONFIRM' LIMIT 2", run=run)
        if len(origins) != 1 or len(confirms) != 1:
            record("REVIEW_REQUIRED", "CONFIRM_PROVENANCE_MISSING")
            continue
        version = origins[0]["revision_no"]
        meta = confirms[0]["metadata_json"]
        if (not isinstance(meta, dict) or meta.get("profile_version") != version
                or meta.get("person_id") != str(person)
                or meta.get("skipped_diff_count") != 0):
            record("REVIEW_REQUIRED", "CONFIRM_AUDIT_UNPROVEN_OR_SKIPPED")
            continue
        latest = current["profile_version"]
        if not 0 <= latest - version < 200:
            record("REVIEW_REQUIRED", "REVISION_RANGE_LIMIT")
            continue
        revisions = rows("""
            SELECT revision_no, created_at, source_type,
                   (SELECT item FROM jsonb_array_elements(
                       CASE WHEN jsonb_typeof(snapshot_json->'projects')='array'
                            THEN snapshot_json->'projects' ELSE '[]'::jsonb END
                   ) item WHERE item->>'id'=CAST(:pid AS text)
                   LIMIT 1) AS project,
                   (SELECT count(*) FROM jsonb_array_elements(
                       CASE WHEN jsonb_typeof(snapshot_json->'projects')='array'
                            THEN snapshot_json->'projects' ELSE '[]'::jsonb END
                   ) item WHERE item->>'id'=CAST(:pid AS text)) AS matches
            FROM profile_revision WHERE person_id=:person
              AND revision_no BETWEEN :version AND :latest
            ORDER BY revision_no
        """, pid=pid, person=person, version=version, latest=latest)
        if not revisions or revisions[0]["revision_no"] != version or any(
            r["matches"] != 1 for r in revisions
        ):
            record("REVIEW_REQUIRED", "SNAPSHOT_MAPPING_UNPROVEN")
            continue
        status, reason = stable_history(str(pid), field, code, expected,
                                        revisions, latest, current)
        if status:
            record(status, reason)
            continue
        audits = rows("""
            SELECT before_json, after_json, created_at FROM audit_log
            WHERE target_type='PROJECT' AND target_id=:pid
              AND action_type='PROJECT_UPDATE'
              AND created_at > :confirmed AND created_at < :cutoff
            ORDER BY created_at, id LIMIT 201
        """, pid=pid, confirmed=d["confirmed_at"], cutoff=CUTOFF)
        if not audits or len(audits) > 200 or not all(
            audit_supports(a, str(pid), str(person), field, code, expected, revisions)
            for a in audits
        ):
            record("REVIEW_REQUIRED", "PRE_V44_UPDATE_UNPROVEN")
            continue
        link_field = field if code is None else f"{field}:{code}"
        evidences = rows(EVIDENCES, run=run, person=person, pid=pid,
                         diff=d["id"], link_field=link_field)
        if len(evidences) > 100:
            record("REVIEW_REQUIRED", "EVIDENCE_LIMIT")
            continue
        valid = 0
        unresolved = 0
        for e in evidences:
            if e["existing_links"]:
                if e["existing_links"] > 1:
                    reasons["EXISTING_DUPLICATE_LINK"] += 1
                continue
            if not evidence_supports(e, refs, field, expected):
                unresolved += 1
                continue
            key = (pid, link_field, e["id"])
            valid += 1
            if key not in safe_links:
                safe_links.add(key)
                safe_projects.add(pid)
                fields[field] += 1
        if valid:
            record("SAFE_CANDIDATE", "MATCHED_HISTORICAL_EVIDENCE")
            if unresolved:
                reasons["OTHER_UNPROVEN_EVIDENCE"] += unresolved
        elif unresolved:
            record("REVIEW_REQUIRED", "EVIDENCE_MAPPING_UNPROVEN")
        else:
            record("EXCLUDED", "LINK_ALREADY_PRESENT_OR_NO_EVIDENCE")
    return {
        "scanned_diffs": min(len(candidates), limit),
        "scan_limit": limit,
        "truncated": truncated,
        "diff_classifications": dict(counts),
        "reason_counts": dict(reasons),
        "unique_candidate_links": len(safe_links),
        "unique_candidate_projects": len(safe_projects),
        "candidate_links_by_field": dict(fields),
        "scope": "EXPLICIT_ACCEPTED_CHILD_DIFFS_ONLY",
        "historical_link_existence_proven": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=200)
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("limit must be 1..1000")
    try:
        from sqlalchemy import text
        from app.db.session import engine
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                ))
                conn.execute(text("SET LOCAL statement_timeout = '5s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                    raise RuntimeError("READ_ONLY_REQUIRED")
                if conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() != "0004_analysis_deferred_status":
                    raise RuntimeError("REVISION_MISMATCH")
                result = inventory(conn, args.limit)
                if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                    raise RuntimeError("READ_ONLY_LOST")
                conn.rollback()
        print("READ_ONLY=PASS")
        print(json.dumps(result, sort_keys=True))
        print("TALENTSCOPE_V46_DRY_RUN_INCOMPLETE" if result["truncated"]
              else "TALENTSCOPE_V46_DRY_RUN_COMPLETE")
        return 2 if result["truncated"] else 0
    except Exception as exc:
        # Never emit exception messages that may include values or DB parameters.
        print("TALENTSCOPE_V46_DRY_RUN_HOLD", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
