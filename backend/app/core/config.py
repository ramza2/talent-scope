"""Application settings loaded from environment variables / `.env`."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_secret_key: str = "change-me"
    database_url: str = (
        "postgresql+psycopg://talentscope:talentscope@127.0.0.1:5432/talentscope"
    )
    redis_url: str = "redis://127.0.0.1:6379/0"

    s3_endpoint: str = "http://127.0.0.1:9000"
    s3_access_key: str = "change-me"
    s3_secret_key: str = "change-me"
    s3_bucket: str = "talent-scope"
    # Force path-style for MinIO / local S3-compatible endpoints.
    s3_force_path_style: bool = True

    # Upload limits (docs/15 — 413 on exceed)
    upload_max_file_size_mb: int = 50
    upload_max_files_per_session: int = 20
    upload_session_ttl_hours: int = 24

    # Document processing (LibreOffice headless)
    libreoffice_bin: str = "soffice"
    libreoffice_timeout_seconds: int = 120

    llm_base_url: str = "https://gateway.example.test"
    llm_api_key: str = "change-me"
    llm_model: str = "llm-model-alias"

    vlm_base_url: str = "https://gateway.example.test"
    vlm_api_key: str = "change-me"
    vlm_model: str = "vlm-model-alias"

    # Upload identify / AI runtime limits
    ai_request_timeout_seconds: float = 60.0
    identify_max_pages: int = 5
    identify_max_vlm_pages: int = 3
    identify_max_text_chars: int = 20000
    identify_pdf_render_dpi: int = 120

    # Detailed profile analysis limits
    # Structured profile extraction can generate much larger responses than
    # upload identity extraction, so it needs an independent request budget.
    analysis_ai_request_timeout_seconds: float = 180.0
    analysis_max_pages_per_document: int = 10
    analysis_max_vlm_pages: int = 5
    analysis_max_total_text_chars: int = 40000
    analysis_pdf_render_dpi: int = 120
    # Experimental scanned-table row banding. OFF until live read-only validation.
    analysis_vlm_table_banding_enabled: bool = False
    # POC opt-in: re-read already VLM-transcribed PDF tables for a new analysis
    # without replacing their stored DocumentPage text.
    analysis_vlm_table_banding_reprocess_done: bool = False
    # Disabled by default. Only newly created runs pin the v30 opt-in version.
    analysis_source_first_v30_enabled: bool = False
    # V42-D4: default off until isolated document/LLM acceptance.
    analysis_docx_native_inventory_enabled: bool = False
    # V43 opt-in; row relations require verified native inventory authority.
    analysis_docx_native_relations_enabled: bool = False
    analysis_vlm_table_banding_rows_per_band: int = 5
    analysis_vlm_table_banding_max_calls_per_page: int = 6
    analysis_vlm_table_banding_max_calls_total: int = 16
    analysis_code_context_max_chars: int = 12000
    analysis_max_quote_chars: int = 400
    analysis_max_source_refs: int = 5
    # Optional Qwen3 thinking toggle for profile analysis complete_json only.
    # None keeps historical Chat Completions payloads unchanged.
    analysis_llm_enable_thinking: bool | None = None

    # ModelOps capability + adaptive token budgeting (ratios only; no hardcoded windows).
    analysis_capability_timeout_seconds: float = 5.0
    analysis_token_count_timeout_seconds: float = 30.0
    # context_safety_margin_ratio / phase output_reserve_ratio.
    analysis_token_safety_ratio: float = 0.08
    analysis_project_output_ratio: float = 0.35
    analysis_project_split_max_depth: int = 3
    # Multi-page resumes/KOSA may plan 9+ PROJECT chunks before length recovery.
    analysis_project_split_max_calls: int = 16
    analysis_core_output_ratio: float = 0.25
    analysis_core_split_max_depth: int = 3
    # Page-heavy multi-doc CORE splits (e.g. 3+6 pages) need headroom above 8.
    analysis_core_split_max_calls: int = 16
    analysis_token_count_max_attempts: int = 2

    embedding_base_url: str = "https://gateway.example.test"
    embedding_api_key: str = "change-me"
    embedding_model: str = "embedding-model-alias"

    talentscope_host: str = "localhost"

    # Embedding dimension fixed by db/schema.sql (BGE-M3 / VECTOR(1024))
    embedding_dimensions: int = 1024
    # Keep false until a real OpenAI-compatible embedding endpoint is configured.
    embedding_enabled: bool = False
    embedding_request_timeout_seconds: float = 60.0
    embedding_max_input_chars: int = 8000
    embedding_max_retries: int = 3
    embedding_retry_backoff_seconds: int = 60

    # Browser server-session auth (docs/15)
    session_cookie_name: str = "ts_session"
    session_ttl_seconds: int = 28800
    csrf_cookie_name: str = "ts_csrf"
    redis_key_prefix: str = "talentscope"
    # Optional explicit Secure cookie override (SESSION_COOKIE_SECURE).
    # When unset, production remains Secure=True and development Secure=False.
    session_cookie_secure: bool | None = None

    @property
    def is_development(self) -> bool:
        return self.app_env.lower() in {"development", "dev", "local", "test"}

    @property
    def cookie_secure(self) -> bool:
        """Secure cookies in non-dev environments (HTTPS).

        ``SESSION_COOKIE_SECURE`` may force True/False for HTTP internal access.
        When unset, behavior matches the historical production/dev default.
        """
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return not self.is_development


@lru_cache
def get_settings() -> Settings:
    return Settings()
