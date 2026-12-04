"""One-off server-local V43-E3B replay. No production writes or external export."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from uuid import UUID

DOC = "70801da6-6dfe-4cc1-9c3f-0784e9ac6aa2"
BASE_RUN = "6db0598d-0ef9-482f-929e-ac60c0d450a8"
REVISION = "0004_analysis_deferred_status"
DB_NAME = "tsiso_v43e3"
SEED_ORDER = (
    "code_master", "code_alias", "person", "person_profile",
    "document_group", "document", "document_page", "profile_revision",
)


class GuardError(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise GuardError(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def gateway_settings():
    from urllib.parse import urlsplit
    from app.core.config import get_settings

    cfg = get_settings()
    url = urlsplit(cfg.llm_base_url)
    require(url.scheme == "https" and url.netloc in (
        "modelops-gateway.openlink.kr", "modelops-gateway.openlink.kr:443"
    ) and not url.query and not url.fragment
        and not any(ord(c) <= 32 or ord(c) == 127 or c == chr(92) for c in cfg.llm_base_url),
        "GATEWAY_ORIGIN_CHANGED")
    # PR #164 is now part of the candidate. Key activation is a separate
    # ModelOps-controlled change; do not export or apply it in this replay.
    require(not os.environ.get("MODELOPS_API_KEY", "").strip(), "GATEWAY_AUTH_CHANGED")
    require(cfg.llm_model == "qwen3-14b", "LLM_MODEL_CHANGED")
    settings = {k: v for k, v in cfg.model_dump(mode="json").items()
                if k.startswith(("analysis_", "llm_")) or k == "ai_request_timeout_seconds"}
    client = os.environ.get("MODELOPS_CLIENT_KEY", "")
    return settings, client


def source_data(*, export):
    import psycopg
    from app.core.config import get_settings

    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    cfg = get_settings()
    if export:
        settings, client = gateway_settings()
    with psycopg.connect(url, options="-c default_transaction_read_only=on -c statement_timeout=8000") as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        require(db.execute("SHOW transaction_read_only").fetchone()[0] == "on", "SOURCE_NOT_READONLY")
        require(db.execute("SELECT version_num FROM alembic_version").fetchall() == [(REVISION,)], "SOURCE_SCHEMA")
        def rows(table, where="", args=()):
            # table/where are fixed literals below, never user/model input.
            return [r[0] for r in db.execute(
                f"SELECT to_jsonb(t) FROM {table} t {where} ORDER BY to_jsonb(t)::text",
                args,
            ).fetchall()]
        baseline = rows("analysis_run", "WHERE id=%s", (BASE_RUN,))
        require(len(baseline) == 1, "BASELINE_MISSING")
        baseline = baseline[0]
        require(baseline["status"] == "REVIEWING" and baseline["prompt_version"] == "profile-extract-v25", "BASELINE_STATE")
        person = baseline["person_id"]
        version = baseline["base_profile_version"]
        require(version == 1, "BASELINE_VERSION")
        links = rows("analysis_run_document", "WHERE analysis_run_id=%s", (BASE_RUN,))
        require(len(links) == 1 and links[0]["document_id"] == DOC, "BASELINE_DOCUMENT")
        docs = rows("document", "WHERE id=%s", (DOC,))
        require(len(docs) == 1, "DOCUMENT_MISSING")
        doc = docs[0]
        require(doc["processing_status"] == "READY" and str(doc["extension"]).lower() == "docx" and doc["deleted_at"] is None, "DOCUMENT_NOT_READY")
        groups = rows("document_group", "WHERE id=%s AND person_id=%s", (doc["document_group_id"], person))
        require(len(groups) == 1 and groups[0]["deleted_at"] is None, "GROUP_MISSING")
        require(groups[0]["document_type_code"] in ("DOC-CAREER", "DOC-RESUME"), "DOCUMENT_TYPE")
        pages = rows("document_page", "WHERE document_id=%s", (DOC,))
        require(sorted(p["page_no"] for p in pages) == list(range(1, 7)) and all(p["extracted_text"] for p in pages), "PAGE_SCOPE")
        profiles = rows("person_profile", "WHERE person_id=%s", (person,))
        revisions = rows("profile_revision", "WHERE person_id=%s", (person,))
        require(len(profiles) == len(revisions) == 1 and profiles[0]["profile_version"] == version and revisions[0]["revision_no"] == version, "PROFILE_VERSION")
        people = rows("person", "WHERE id=%s", (person,))
        require(len(people) == 1, "PERSON_MISSING")
        # The hash covers both the existing failed and reviewing runs.
        runs = rows("analysis_run", "WHERE person_id=%s", (person,))
        failed = [r for r in runs if r["id"].startswith("2f87730a-")]
        require(len(failed) == 1 and failed[0]["status"] == "FAILED", "OLD_FAILURE_CHANGED")
        fingerprint = digest([people, profiles, revisions, groups, docs, pages, runs])
        if not export:
            print(fingerprint)
            return
        require(db.execute("SELECT count(*) FROM analysis_run WHERE status IN ('DEFERRED','QUEUED','PROCESSING')").fetchone()[0] == 0, "ACTIVE_ANALYSIS")
        require(cfg.llm_model == "qwen3-14b", "LLM_MODEL_CHANGED")
        seed = {
            "code_master": rows("code_master"),
            "code_alias": rows("code_alias"),
            "person": people, "person_profile": profiles,
            "document_group": groups, "document": docs,
            "document_page": pages, "profile_revision": revisions,
        }
        # Never copy user accounts, credentials, or source analysis references.
        people[0]["created_by"] = None
        doc["uploaded_by"] = None
        revisions[0]["created_by"] = None
        revisions[0]["source_analysis_run_id"] = None

    from app.storage.s3 import get_object_storage
    storage = get_object_storage()
    objects = {}
    for key in dict.fromkeys(k for k in (doc["storage_key"], doc["preview_storage_key"]) if k):
        obj = storage.get(key)
        try:
            data = bytearray()
            for chunk in obj.iter_chunks():
                require(len(data) + len(chunk) <= 32 * 1024 * 1024, "OBJECT_TOO_LARGE")
                data.extend(chunk)
        finally:
            obj.close()
        require(bool(data), "EMPTY_OBJECT")
        if key == doc["storage_key"]:
            require(len(data) == doc["file_size"] and hashlib.sha256(data).hexdigest() == doc["sha256"], "ORIGINAL_HASH")
        objects[key] = base64.b64encode(data).decode("ascii")
    # settings and caller identity were checked against the trusted gateway above.
    # This JSON is redirected only to a private, server-local tmpfs file.
    # No production DB, S3, Redis, user auth, or VLM credentials are exported.
    print(json.dumps({"seed": seed, "objects": objects, "settings": settings,
                      "person_id": person, "version": version, "fingerprint": fingerprint,
                      "modelops_client_key": client}, ensure_ascii=False))


def readiness():
    import psycopg
    gateway_settings()
    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url, options="-c default_transaction_read_only=on -c statement_timeout=8000") as db:
        require(db.execute("SHOW transaction_read_only").fetchone()[0] == "on", "SOURCE_NOT_READONLY")
        require(db.execute("SELECT count(*) FROM analysis_run WHERE status IN ('DEFERRED','QUEUED','PROCESSING')").fetchone()[0] == 0, "ACTIVE_ANALYSIS")
    print("ACTIVE_ANALYSIS_GUARD: PASS")


def isolated_run():
    import psycopg
    from psycopg import sql
    from urllib.parse import urlsplit

    url = os.environ["DATABASE_URL"]
    host = os.environ["ISO_PG_HOST"]
    marker = os.environ["ISO_MARKER"]
    parsed = urlsplit(url.replace("postgresql+psycopg://", "postgresql://", 1))
    require(parsed.hostname == host and host.startswith("ts-v43e3-") and parsed.path == "/" + DB_NAME and parsed.username == "tsiso", "ISOLATED_DB_URL")
    require(os.environ["REDIS_URL"] == f"redis://{os.environ['ISO_REDIS_HOST']}:6379/0", "ISOLATED_REDIS_URL")
    require(os.environ["S3_ENDPOINT"] == "http://127.0.0.1:9", "ISOLATED_STORAGE_URL")

    payload = json.loads(Path("/fixture/input.json").read_text())
    seed = payload["seed"]
    with psycopg.connect(parsed.geturl()) as db:
        require(db.execute("SELECT marker FROM public.ts_v43e3_isolation_guard").fetchall() == [(marker,)], "ISOLATION_MARKER")
        require(db.execute("SELECT version_num FROM alembic_version").fetchall() == [(REVISION,)], "ISOLATED_SCHEMA")
        require(db.execute("SELECT count(*) FROM analysis_run").fetchone()[0] == 0, "NONEMPTY_ANALYSIS")
        require(db.execute("SELECT count(*) FROM app_user").fetchone()[0] == 0, "NONEMPTY_USERS")
        for table in SEED_ORDER:
            require(db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0] == 0, "NONEMPTY_SEED_TABLE")
            db.execute(sql.SQL("INSERT INTO {} SELECT * FROM jsonb_populate_recordset(NULL::{}, %s::jsonb)").format(
                sql.Identifier(table), sql.Identifier(table)), (json.dumps(seed[table], ensure_ascii=False),))
        db.commit()
    print("ISOLATED_SEED_PASS", flush=True)

    from app.core.config import Settings
    from app.db.session import SessionLocal
    from app.storage.memory import MemoryObjectStorage
    from app.ai.providers.llm import OpenAICompatibleLLMProvider
    from app.ai.providers.errors import AIProviderError
    from app.ai.schemas.profile_candidate import ProfileCandidateDocument
    from app.modules.analysis.service import AnalysisService
    from app.modules.analysis.source_builder import DocumentSnapshot, PageSnapshot
    from app.modules.analysis.execution_guard import worker_execution_guard
    from app.modules.analysis.docx_native_row_relations import RELATIONS_SYSTEM_PROMPT, RELATION_FIELDS
    from app.modules.analysis.docx_native_relation_grounding import _cells, _ground

    opts = dict(payload["settings"])
    opts.update(app_env="test", database_url=url, redis_url=os.environ["REDIS_URL"],
                s3_endpoint="http://127.0.0.1:9", s3_access_key="isolated",
                s3_secret_key="isolated", analysis_docx_native_inventory_enabled=True,
                analysis_docx_native_relations_enabled=True)
    cfg = Settings(_env_file=None, **opts)
    require(cfg.llm_model == "qwen3-14b", "MODEL_PIN")
    from app.ai.providers.openai_compat import _is_gateway_origin
    require(_is_gateway_origin(cfg.llm_base_url), "ISOLATED_GATEWAY_ORIGIN")
    require(not os.environ.get("MODELOPS_API_KEY", "").strip(), "ISOLATED_GATEWAY_AUTH")
    os.environ["MODELOPS_CLIENT_KEY"] = payload["modelops_client_key"]
    storage = MemoryObjectStorage()
    for key, value in payload["objects"].items():
        storage.put_bytes(key, base64.b64decode(value, validate=True))

    route = {"entered": False, "recovered": False}
    class SafeLog(logging.Handler):
        def emit(self, record):
            if not isinstance(record.msg, str):
                return
            if record.msg.startswith("analysis native row relations run_id="):
                route["entered"] = True
                route["recovered"] = "RECOVERED_RESPONSE" in record.getMessage()
                print(record.getMessage(), flush=True)
            elif record.msg.startswith(("analysis native row relation response recovered ",
                                        "analysis native row relations failed ",
                                        "analysis native row relations token-plan fallback ",
                                        "analysis native row relations planning fallback ")):
                print(record.getMessage(), flush=True)
            elif record.msg == "analysis failed run_id=%s" and record.exc_info:
                # Exception types only; no raw text, DB values or provider body.
                chain = []
                exc = record.exc_info[1]
                while exc is not None and len(chain) < 5:
                    chain.append(type(exc).__name__)
                    exc = exc.__cause__
                print("ANALYSIS_ERROR_TYPES:", chain, flush=True)
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(SafeLog())
    root.setLevel(logging.INFO)

    class NoVLM:
        attempts = 0
        def transcribe_image(self, **kwargs):
            self.attempts += 1
            raise AIProviderError("unexpected VLM call blocked")
    vlm = NoVLM()

    class MeasuredLLM(OpenAICompatibleLLMProvider):
        def __init__(self, settings):
            super().__init__(settings)
            self.calls = []
            self.count_calls = 0
        def count_prompt_tokens(self, **kwargs):
            self.count_calls += 1
            return super().count_prompt_tokens(**kwargs)
        def complete_json(self, **kwargs):
            ctx = kwargs.get("log_context") or {}
            phase = ctx.get("phase")
            if phase == "projects" and kwargs.get("system_prompt") != RELATIONS_SYSTEM_PROMPT:
                raise AIProviderError("legacy project replay blocked")
            require(phase in ("core", "projects"), "UNEXPECTED_LLM_PHASE")
            info = {"phase": phase, "chunk": ctx.get("chunk_index"),
                    "prompt_tokens": ctx.get("prompt_tokens"),
                    "max_completion_tokens": kwargs.get("max_completion_tokens")}
            self.calls.append(info)
            start = time.monotonic()
            try:
                result = super().complete_json(**kwargs)
                info["ok"] = True
                return result
            except Exception as exc:
                info["ok"] = False
                info["error_type"] = type(exc).__name__
                raise
            finally:
                info["elapsed_s"] = round(time.monotonic() - start, 3)
                print("LLM_CALL:", json.dumps(info), flush=True)
    llm = MeasuredLLM(cfg)
    doc = seed["document"][0]
    group = seed["document_group"][0]
    pid = UUID(payload["person_id"])
    with SessionLocal() as db:
        service = AnalysisService(db, storage=storage, settings=cfg, llm=llm, vlm=vlm)
        # Preflight exact stored source construction; no model call is allowed.
        snap = DocumentSnapshot(
            id=UUID(DOC), original_filename=doc["original_filename"],
            extension=doc["extension"], mime_type=doc["mime_type"],
            storage_key=doc["storage_key"], preview_storage_key=doc["preview_storage_key"],
            document_type_code=group["document_type_code"],
            document_type_name=next(c["name"] for c in seed["code_master"] if c["code"] == group["document_type_code"]),
            version_no=doc["version_no"], person_id=pid,
            pages=[PageSnapshot(page_no=p["page_no"], extracted_text=p["extracted_text"],
                                layout_json=p["layout_json"], extraction_method=p["extraction_method"])
                   for p in sorted(seed["document_page"], key=lambda p: p["page_no"])],
        )
        bundle = service.source_builder.build([snap])
        prompt = bundle.build_prompt_source(int(cfg.analysis_max_total_text_chars))
        authority = service._load_native_docx_authority(snap, prompt.page_texts)
        require(vlm.attempts == 0 and not llm.calls and not bundle.vlm_transcriptions, "PREFLIGHT_AI_ATTEMPT")
        require(authority is not None and len(authority.rows) == 8 and authority.review_indexes() == {0, 1, 7}, "NATIVE_AUTHORITY_PREFLIGHT")
        print("NATIVE_PREFLIGHT: rows=8 review=3 VLM=0", flush=True)
        mode = os.environ.get("REPLAY_MODE")
        require(mode in ("--prepare", "--run"), "INVALID_REPLAY_MODE")
        if mode == "--prepare":
            print("PREPARE_ONLY: no analysis run created, no AI calls", flush=True)
            return 0


        def profile_fingerprint():
            from sqlalchemy import text
            return digest([
                db.execute(text("SELECT to_jsonb(p) FROM person_profile p WHERE person_id=:id"), {"id": pid}).scalar_one(),
                db.execute(text("SELECT to_jsonb(r) FROM profile_revision r WHERE person_id=:id ORDER BY revision_no"), {"id": pid}).scalars().all(),
            ])
        before = profile_fingerprint()
        run = service.repo.create_run(person_id=pid, base_profile_version=payload["version"],
                                      llm_model=cfg.llm_model, vlm_model=None,
                                      prompt_version="profile-extract-v25",
                                      schema_version="profile-candidate-v1")
        run_id = run.id
        service.repo.add_run_documents(run_id, [UUID(DOC)])
        service.repo.add_audit(action_type="ANALYSIS_CREATE", actor_user_id=None, target_id=run_id,
                               after={"status": "QUEUED"})
        db.commit()
        print("ISOLATED_RUN_ID:", run_id, flush=True)
        start = time.monotonic()
        # Exactly one service execution, using the normal worker advisory guard.
        with worker_execution_guard(run_id):
            status = service.run_analysis(run_id)
        elapsed = time.monotonic() - start
        db.expire_all()
        row = service.repo.get_run(run_id)
        require(row is not None and row.status == status, "PERSISTED_STATUS")
        immutable = before == profile_fingerprint()
        print("RESULT:", json.dumps({"status": status, "elapsed_s": round(elapsed, 3),
              "llm_calls": len(llm.calls), "core_calls": sum(x["phase"] == "core" for x in llm.calls),
              "project_calls": sum(x["phase"] == "projects" for x in llm.calls),
              "token_count_calls": llm.count_calls, "vlm_attempts": vlm.attempts,
              "isolated_profile_unchanged": immutable, "v43_path": route["entered"],
              "response_recovered": route["recovered"]}), flush=True)
        require(immutable and vlm.attempts == 0, "ISOLATED_SAFETY")
        if status != "REVIEWING":
            print("STRUCTURAL_QUALITY: FAIL; PERFORMANCE: N/A", flush=True)
            return 2
        candidate = ProfileCandidateDocument.model_validate(row.candidate_json)
        root_pass = authority.preserves_roots(candidate)
        reviews = {d.candidate_path for d in service.repo.list_diffs(run_id, change_types=["REVIEW"], entity_type="PROJECT") if d.field_name is None}
        expected = {f"projects[{i}]" for i in authority.review_indexes()}
        native = row.candidate_json.get("docx_native_project_inventory") or {}
        grounded = 0
        total = 0
        fields = {}
        active = {c.code: c.code_type for c in service.repo.list_active_codes()}
        field_types = dict(zip(RELATION_FIELDS, ("JOB", "TECH", "EXP", "BIZ", "CUSTOMER_TYPE"), strict=True))
        for field in RELATION_FIELDS:
            counts = [len(getattr(p, field)) for p in candidate.projects]
            fields[field] = {"relations": sum(counts), "rows": sum(n > 0 for n in counts),
                             "missing_rows": sum(n == 0 for n in counts)}
            if root_pass:
                for bound, project in zip(authority.rows, candidate.projects, strict=True):
                    for relation in getattr(project, field):
                        total += 1
                        if (active.get(relation.code) == field_types[field] and relation.source_refs
                                and all(r.document_id == authority.document_id
                                    and _ground(authority, bound, r.quote_text or "",
                                                cells=_cells(bound, field),
                                                max_quote_chars=int(cfg.analysis_max_quote_chars)) == r
                                    for r in relation.source_refs)):
                            grounded += 1
        from sqlalchemy import text
        audit = db.execute(text("SELECT action_type FROM audit_log WHERE target_id=:id ORDER BY created_at"), {"id": run_id}).scalars().all()
        structure = (root_pass and route["entered"] and native.get("row_count") == 8
                     and native.get("review_row_count") == 3 and expected == reviews
                     and total == grounded and "ANALYSIS_CREATE" in audit and "ANALYSIS_REVIEWING" in audit)
        print("QUALITY:", json.dumps({"native_rows": native.get("row_count"),
            "project_count": len(candidate.projects), "preserves_roots": root_pass,
            "expected_review_paths_match": expected == reviews, "grounded_relations": grounded,
            "total_relations": total, "fields": fields, "audit": audit,
            "structural_quality": "PASS" if structure else "FAIL",
            "semantic_quality": "REQUIRES_REVIEW"}), flush=True)
        print("PERFORMANCE:", json.dumps({"seconds": round(elapsed, 3), "llm_calls": len(llm.calls),
            "baseline_seconds": 377.624, "baseline_calls": 10,
            "target_met": elapsed <= 180 and len(llm.calls) <= 6,
            "actual_completion_tokens": None}), flush=True)
        return 0 if structure else 3


if __name__ == "__main__":
    try:
        mode = sys.argv[1]
        if mode == "export":
            source_data(export=True)
        elif mode == "fingerprint":
            source_data(export=False)
        elif mode == "config-fingerprint":
            print(digest(gateway_settings()))
        elif mode == "readiness":
            readiness()
        elif mode == "run":
            sys.exit(isolated_run())
        else:
            raise GuardError("INVALID_MODE")
    except Exception as exc:
        # Only explicit guard codes or exception class; never traceback/data.
        message = str(exc) if isinstance(exc, GuardError) else type(exc).__name__
        print("RUNNER_BLOCKER:", message, file=sys.stderr, flush=True)
        sys.exit(1)
