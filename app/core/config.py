"""All application settings live here (CLAUDE.md rule 3).

Values are read from environment variables / the `.env` file.
Defaults are safe for local development. Secrets have no usable default;
`make setup` generates them into `.env`.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- App ---
    app_name: str = "Enterprise Knowledge Assistant"
    app_env: str = "development"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    log_level: str = "INFO"
    request_id_header: str = "X-Request-ID"
    request_id_max_length: int = 128

    # --- Readiness checks ---
    ready_check_timeout_seconds: float = 3.0

    # --- Postgres ---
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "knowledge"
    postgres_user: str = "knowledge"
    postgres_password: SecretStr = SecretStr("")

    # --- Redis ---
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: SecretStr = SecretStr("")
    redis_db: int = 0

    # --- Qdrant ---
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "knowledge"

    # --- Ollama / models ---
    # Ollama runs natively on the Mac (GPU). Processes on the Mac use ollama_base_url;
    # Docker containers (e.g. the worker) use ollama_docker_base_url.
    ollama_base_url: str = "http://localhost:11434"
    ollama_docker_base_url: str = "http://host.docker.internal:11434"
    llm_model: str = "qwen3:8b"
    llm_fallback_model: str = "qwen2.5:7b-instruct"
    embedding_model: str = "BAAI/bge-m3"
    reranker_model: str = "BAAI/bge-reranker-v2-m3"

    # --- Document storage and upload limits ---
    upload_dir: Path = Path("data/uploads")
    max_upload_mb: int = 50
    supported_extensions: list[str] = [
        ".pdf", ".docx", ".pptx", ".html", ".htm", ".png", ".jpg", ".jpeg", ".tif", ".tiff",
        ".csv", ".xlsx",
    ]  # fmt: skip
    departments: list[str] = ["General", "HR", "IT", "Finance", "Sales", "Legal", "Operations"]
    default_allowed_roles: list[str] = ["all"]
    default_uploaded_by: str = "system"

    # --- Parsing (Docling + OCR) ---
    ocr_enabled: bool = True
    ocr_engine: str = "tesseract"  # tesseract (in the worker image) or "auto" (Docling's choice)
    ocr_languages: list[str] = ["eng"]
    docling_table_structure: bool = True
    docling_num_threads: int = 4
    parser_fallback_enabled: bool = True  # Unstructured, if Docling fails on a file
    parser_fallback_types: list[str] = ["docx", "pptx", "html"]  # its PDF extra is too heavy
    preview_max_chars: int = 20000

    # --- Cleaning ---
    # A text block repeated on at least this many pages (and this share of pages) is a
    # page header/footer and gets removed.
    boilerplate_min_pages: int = 3
    boilerplate_min_page_ratio: float = 0.5

    # --- Duplicate detection ---
    near_duplicate_enabled: bool = True
    near_duplicate_max_hamming: int = 3  # SimHash bits that may differ (out of 64)
    near_duplicate_min_chars: int = 200  # shorter texts are not compared

    # --- Personal data masking at ingestion ---
    # Business contact details (office phones, work emails) are kept on purpose: the
    # assistant must answer "who is the Head of IT?". High-risk identifiers are masked.
    pii_masking_enabled: bool = True
    pii_entities: list[str] = [
        "CREDIT_CARD", "IBAN_CODE", "UK_NINO", "UK_NHS", "US_SSN", "UK_PASSPORT",
        "PERSONAL_EMAIL",
    ]  # fmt: skip
    pii_min_score: float = 0.5
    pii_context_window_chars: int = 40  # hint words ("passport", "NI number") this close before
    pii_context_boost: float = 0.4  # ...raise a weak pattern match by this much
    pii_personal_email_domains: list[str] = [
        "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "hotmail.com",
        "hotmail.co.uk", "outlook.com", "live.com", "icloud.com", "me.com", "aol.com",
        "proton.me", "protonmail.com", "gmx.com", "gmx.de",
    ]  # fmt: skip
    pii_mask_template: str = "<{entity}>"

    # --- Web page (URL) ingestion ---
    url_fetch_timeout_seconds: float = 20.0
    url_fetch_max_bytes: int = 10_000_000
    url_fetch_max_redirects: int = 5
    url_fetch_allow_private_hosts: bool = False  # blocks localhost / internal addresses
    url_fetch_user_agent: str = "KnowledgeAssistantBot/0.1"

    # --- Background worker (arq on Redis) ---
    ingest_queue_name: str = "ingestion"
    worker_max_jobs: int = 1  # Docling is memory-hungry; one file at a time on a 16 GB Mac
    worker_job_timeout_seconds: int = 900
    worker_max_tries: int = 2
    worker_warmup: bool = True  # load Docling models when the worker starts
    ingest_wait_timeout_seconds: int = 1800  # used by `make ingest` while waiting for jobs
    ingest_poll_seconds: float = 2.0

    # --- Chunking (Step 2) ---
    # Chunks follow sections and never cross one. Sizes are in embedding-model tokens.
    chunk_target_tokens: int = 400
    chunk_overlap_ratio: float = 0.15  # share of a chunk repeated at the start of the next one
    # A table above this many tokens is split into row groups, each repeating the header row.
    chunk_table_max_tokens: int = 2000
    # A short lead-in just before a table ("The hotel caps are:") goes into the table's chunk.
    chunk_table_intro_max_tokens: int = 60

    # --- Embeddings (bge-m3: dense + sparse in one pass; runs on the Mac, Apple GPU if present) ---
    embedding_device: str = "auto"  # auto (mps → cuda → cpu), mps, cuda or cpu
    embedding_fp16: bool = True  # half precision on a GPU (ignored on the CPU)
    embedding_batch_size: int = 8
    embedding_max_length: int = 2048  # tokens per chunk sent to the model (bge-m3 allows 8192)
    embedding_query_max_length: int = 512
    embedding_dense_dim: int = 1024

    # --- Vector store (Qdrant) ---
    qdrant_dense_vector: str = "dense"
    qdrant_sparse_vector: str = "sparse"
    qdrant_upsert_batch: int = 64
    qdrant_timeout_seconds: int = 30

    # --- Search preview (`make search`; full retrieval comes in Step 3) ---
    search_top_k: int = 5
    search_prefetch_limit: int = 20  # candidates taken from each of dense and sparse before fusion
    search_snippet_chars: int = 600

    # --- Retrieval (Step 3): rewrite → filtered hybrid search → re-rank → cut-off → cache ---
    retrieval_candidates: int = 20  # passages from hybrid search handed to the re-ranker
    rerank_top_k: int = 5  # passages kept after re-ranking
    # Re-ranker score (0..1) below which a passage is dropped. Calibrated on the 25 README
    # questions: the best passage of every answerable one scores >= 0.066 (lowest: "which
    # laptop do developers get"), clearly off-topic ones <= 0.04 (CEO colour 0.002, share price
    # 0.040). Re-tuned in Step 9's settings sweep.
    rerank_min_score: float = 0.05
    reranker_device: str = "auto"  # auto (mps → cuda → cpu), mps, cuda or cpu
    reranker_fp16: bool = True
    reranker_batch_size: int = 8
    reranker_max_length: int = 1024  # tokens for question + passage
    rewrite_history_turns: int = 6  # most recent chat messages used to rewrite a follow-up
    rewrite_max_chars: int = 500  # a longer rewrite is rejected (the original question is used)
    retrieval_cache_enabled: bool = True
    retrieval_cache_ttl_seconds: int = 3600
    retrieval_cache_prefix: str = "retrieval:cache:"
    retrieval_index_version_key: str = "retrieval:index_version"

    # --- LLM calls (Ollama) ---
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 60.0
    llm_retries: int = 2
    llm_keep_alive: str = "10m"  # how long Ollama keeps the model in memory after a call
    llm_max_tokens: int = 700  # longest reply Ollama may write (num_predict)

    # --- Answers with citations (Step 4) ---
    answer_prompt: str = "answer_v1"  # file in prompts/ (without .yaml)
    # A sentence is kept only if it cites at least one real passage [S#] and that passage
    # supports it: every number and capitalised name in the sentence appears in a cited passage
    # (or in the question), and at least this share of its content words (compared by their
    # first `citation_stem_chars` letters, so "closed" matches "closure") do too.
    citation_overlap_check: bool = True
    citation_min_word_overlap: float = 0.5
    citation_stem_chars: int = 4
    # Fewer supported sentences than this → the whole answer becomes the polite refusal.
    # Nothing is streamed until this many sentences have passed the check.
    answer_min_supported_sentences: int = 1
    source_snippet_chars: int = 300
    source_file_url: str = "/api/v1/documents/{doc_id}/file"  # link to the original file
    source_text_max_chars: int = 6000  # full passage text shown when a citation is clicked

    # --- REST API, login and chat (Step 5) ---
    api_prefix: str = "/api/v1"
    # Address people's browsers use to reach the API (file links in sources are made absolute).
    public_api_url: str = "http://localhost:8000"
    jwt_secret: SecretStr = SecretStr("")  # generated into .env by `make setup`
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "knowledge-assistant"
    jwt_expire_minutes: int = 480  # a login lasts one working day
    file_link_expire_minutes: int = 60  # signed links to original files in answers
    password_min_length: int = 8
    bcrypt_rounds: int = 12
    # Roles allowed to upload and delete documents.
    document_admin_roles: list[str] = ["admin"]
    chat_question_max_chars: int = 1000
    chat_history_messages: int = 6  # earlier messages of the conversation used for follow-ups
    conversation_title_chars: int = 80
    conversation_list_limit: int = 50
    feedback_comment_max_chars: int = 2000
    # After an upload, the API waits for the worker and then indexes the document itself
    # (embedding runs on the Mac), so the new file can be asked about without `make index`.
    auto_index_after_upload: bool = True
    auto_index_poll_seconds: float = 2.0
    auto_index_timeout_seconds: int = 1800

    # --- Chainlit chat screen (Step 5) ---
    ui_host: str = "127.0.0.1"
    ui_port: int = 8001
    ui_api_url: str = "http://localhost:8000"  # how the chat screen reaches the API
    ui_request_timeout_seconds: float = 180.0
    ui_upload_poll_seconds: float = 2.0
    ui_upload_wait_seconds: int = 600
    ui_upload_ask_timeout_seconds: int = 300
    ui_feedback_comment_timeout_seconds: int = 120
    ui_upload_role_choices: list[str] = ["all", "staff", "hr", "finance", "it", "admin"]
    # One-click example questions on the welcome message; each is shown only to users who may
    # read its department.
    ui_example_questions: list[dict] = [
        {"department": "HR",
         "question": "How long is parental leave at full pay for the primary carer?"},
        {"department": "Finance",
         "question": "What is the maximum hotel cost per night in London?"},
        {"department": "IT", "question": "What should I do if my laptop is stolen?"},
        {"department": "General", "question": "When is the Manchester office closed, and why?"},
        {"department": "IT", "question": "What is the VPN server address?"},
    ]  # fmt: skip
    ui_example_questions_shown: int = 3

    # --- Prompts ---
    prompts_dir: Path = Path("prompts")

    # --- Users and access groups ---
    # A user may read a passage only if BOTH match: one of the user's roles is in the
    # document's allowed_roles (or the document allows "all"), AND the document's department
    # is one of the user's departments (or the user's departments include "all").
    everyone_role: str = "all"
    all_departments: str = "all"
    # Demo/test users created by `make seed-users`. Their passwords are public demo logins, so
    # they are set ONLY when app_env is "development" (never on a real server).
    demo_users: list[dict] = [
        {"username": "hr_manager", "display_name": "HR Manager", "password": "hr-demo-2026",
         "roles": ["hr", "admin"], "departments": ["all"]},
        {"username": "staff_member", "display_name": "Staff Member",
         "password": "staff-demo-2026", "roles": ["staff"], "departments": ["General", "IT"]},
    ]  # fmt: skip

    @property
    def database_url(self) -> str:
        """SQLAlchemy async URL (asyncpg driver)."""
        return self.postgres_dsn.replace("postgresql://", "postgresql+asyncpg://", 1)

    @property
    def redis_url(self) -> str:
        password = self.redis_password.get_secret_value()
        auth = f":{password}@" if password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password.get_secret_value()}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
