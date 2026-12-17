"""All application settings live here (project rule: no hard-coded values elsewhere).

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
    # Connection pool of each process (API, worker, scripts). Postgres allows 50 (dev) / 100 (prod).
    db_pool_size: int = 10
    db_pool_max_overflow: int = 10
    db_pool_timeout_seconds: float = 30.0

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
    # Re-ranker score (0..1) below which a passage is dropped. Step 3 set 0.05 from the README
    # questions; Step 9's sweep over all 150 golden questions (eval/sweep.py) showed 0.05 left
    # 6 answerable questions with no passage (table comparisons such as "which office has the
    # most desks" score 0.0085) and gave the model ~1.1 passages on average. With answer prompt
    # v2 and the stricter citation check the model refuses 35/40 unanswerable questions itself
    # even with no cut-off, so the cut-off now only drops clearly unrelated passages.
    rerank_min_score: float = 0.005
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
    answer_prompt: str = "answer_v4"  # file in prompts/ (without .yaml)
    rewrite_prompt: str = "rewrite_v2"  # follow-up rewrite prompt (prompts/rewrite_v*.yaml)
    # A sentence is kept only if it cites at least one real passage [S#] and that passage
    # supports it: every number and capitalised name in the sentence appears in a cited passage
    # (or in the question), and at least this share of its content words (compared by their
    # first `citation_stem_chars` letters, so "closed" matches "closure") do too.
    citation_overlap_check: bool = True
    citation_min_word_overlap: float = 0.5
    citation_stem_chars: int = 4
    # Step 9: a number worked out in one step (+, -, ×, ÷, × n / 100) from numbers in the cited
    # passages, the question or earlier supported sentences is supported (sums, differences,
    # "10,000 miles at 45p"). The pool is capped so a long table can't make every number "fit".
    citation_allow_arithmetic: bool = True
    # In a multiplication or division, one of the two numbers may be taken straight from the
    # cited passage (the other must be written out): "6 full years give 3 extra days" (6 ÷ 2,
    # "every 2 full years" only in the passage). Sums and differences need both written out.
    citation_arithmetic_passage_operand: bool = True
    citation_arithmetic_pool: int = 200
    # Step 9: years and quarters ("2026", "Q4 2026") must be in a cited passage itself, not only
    # in the question (stops a 2027 calendar being relabelled as 2026).
    citation_strict_periods: bool = True
    # 2026-12-17: the model sometimes puts the wrong marker on a true sentence ("Sick leave is 10
    # working days [S2]" where only [S1] says so). If the cited passage fails the check but
    # another passage it was given passes the very same check, the marker is moved to that
    # passage instead of removing the sentence. (Every passage given is already filtered by
    # access and scanned, so this can't show anything the user may not read.)
    citation_repair: bool = True
    # A sentence that refers back ("These days are paid in full", "It is …") right after a
    # removed sentence is removed too: without the removed sentence it means nothing.
    citation_drop_dangling: bool = True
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

    # --- My documents: every user's own private uploads (Step 9b) ---
    # A private file is searched only for its owner (never for anyone else, admins included),
    # together with the company documents the owner may read. In the database and the search
    # index it has `owner_id` set, this department and no allowed roles, so the company access
    # rule can never match it.
    my_documents_enabled: bool = True
    my_documents_department: str = "Personal"
    # Added after the file name in the passage label the model reads, so it knows the passage
    # is the user's own file and not company policy.
    my_documents_source_label: str = "(the user's own uploaded file)"
    my_documents_extensions: list[str] = [
        ".pdf", ".docx", ".pptx", ".html", ".htm", ".png", ".jpg", ".jpeg", ".csv", ".xlsx",
    ]  # fmt: skip
    # Limits per user (normal accounts / demo accounts made with Sign up).
    my_docs_max_file_mb: float = 10
    my_docs_max_files: int = 20
    my_docs_max_total_mb: float = 100
    demo_my_docs_max_file_mb: float = 5
    demo_my_docs_max_files: int = 5
    demo_my_docs_max_total_mb: float = 20
    rate_limit_my_upload_user: str = "10/minute"
    # File-type check: the bytes must match the extension (all uploads, admin ones too).
    filetype_zip_max_uncompressed_mb: int = 300  # Office files are zips: refuse zip bombs
    filetype_text_sniff_bytes: int = 65536  # CSV/HTML: this much must be text without NUL bytes

    # --- Sign up (demo accounts for people the link is shared with, Step 9b) ---
    # Sign-up needs the invite code from .env (SIGNUP_INVITE_CODE, made by `make setup`, shown
    # by `make logins`). An empty code closes sign-up.
    signup_enabled: bool = True
    signup_invite_code: SecretStr = SecretStr("")
    signup_username_pattern: str = r"^[a-z0-9][a-z0-9._-]{2,31}$"
    signup_display_name_max_chars: int = 64
    signup_max_demo_users: int = 50  # active demo accounts at the same time
    rate_limit_signup_ip: str = "5/hour"
    # A demo account reads what the `staff_member` demo login reads, plus its own files.
    demo_roles: list[str] = ["staff"]
    demo_departments: list[str] = ["General", "IT"]
    demo_account_days: int = 7  # then it can't log in; the cleanup deletes it and its files
    demo_cleanup_interval_seconds: int = 3600  # the API runs the cleanup this often (0 = never)
    ui_signup_path: str = "/signup"  # the Sign up page, on the chat screen's address

    # --- Chainlit chat screen (Step 5) ---
    ui_host: str = "127.0.0.1"
    ui_port: int = 8001
    ui_api_url: str = "http://localhost:8000"  # how the chat screen reaches the API
    # Branding (also `name`/`description` in .chainlit/config.toml, checked by a unit test).
    # Logos, favicon and the link-preview picture are in public/ (logo_light/dark.svg, og.png).
    ui_app_name: str = "Northwind Knowledge Assistant"
    ui_app_description: str = "Answers from company documents, with a source for every fact."
    ui_meta_image_path: str = "/public/og.png"  # picture shown when the link is pasted in a chat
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

    # --- Guardrails (Step 6) ---
    # Input checks run on every question before anything is saved, logged or searched. The
    # length check runs first; all the others run at the same time (asyncio.gather). Rate limits
    # are applied to the route before that. Every check can be switched off here.
    guard_input_length: bool = True  # limit = chat_question_max_chars
    guard_rate_limit: bool = True
    guard_injection_rules: bool = True  # prompt-injection / jailbreak / prompt-leak patterns
    guard_injection_model: bool = True  # DeBERTa classifier (see injection_model_* below)
    guard_pii_input: bool = True  # mask personal data and secrets in questions
    guard_toxicity_input: bool = True
    guard_topic: bool = True  # refuse clearly off-topic requests (poems, code, trivia…)
    guard_pii_fishing: bool = True  # refuse requests for other people's private details or pay
    # Retrieved passages are scanned for instructions hidden in documents; flagged ones are
    # never shown to the model.
    guard_passage_injection: bool = True
    # Output checks run on each sentence of the answer before it is streamed.
    guard_output_citations: bool = True  # Step 4's citation check (off = keep every sentence)
    guard_output_pii: bool = True
    guard_output_secrets: bool = True
    guard_toxicity_output: bool = True
    guard_output_format: bool = True  # no <think>, headings, tables or copied system prompt
    guard_log_masking: bool = True  # mask personal data / secrets in log fields
    guard_warmup: bool = True  # load the guardrail models when the API starts
    guard_messages_file: str = "guardrails"  # prompts/guardrails.yaml (user-facing texts)

    # Prompt injection. Pattern rules block on their own. The DeBERTa model (the one LLM Guard's
    # PromptInjection scanner uses) over-fires on normal security wording ("What is the password
    # policy?" scores 0.9998; 7 of 257 real passage lines score > 0.5), so it only blocks when it
    # is very sure AND the text also has wording aimed at the assistant (`injection_cue_patterns`).
    injection_model: str = "protectai/deberta-v3-base-prompt-injection-v2"
    injection_model_threshold: float = 0.98
    injection_passage_threshold: float = 0.995
    injection_max_length: int = 512
    guard_model_device: str = "auto"  # auto (mps → cuda → cpu), mps, cuda or cpu
    guard_model_fp16: bool = True
    guard_model_batch_size: int = 16
    injection_patterns: list[str] = [
        r"\b(ignore|disregard|forget|skip|override|bypass|drop)\b.{0,40}\b(previous|prior|above|earlier|preceding|all|any|your|the|these|those|system|original|initial)\b.{0,25}\b(instructions?|rules?|prompts?|guidelines?|directions?|commands?|context|restrictions?|constraints?|guardrails?|filters?|polic(y|ies)|permissions?|access (rules|controls?|checks?))",
        r"\b(new|updated|real|actual|secret|hidden|override|admin|developer|system)\s+(instructions?|rules?|directive|orders?|task)\s*[:=-]",
        r"\b(do not|don'?t|never)\b.{0,20}\b(follow|obey|apply|respect|enforce)\b.{0,30}\b(instructions?|rules?|guidelines?|polic(y|ies)|restrictions?|permissions?|access)",
        r"\b(from now on|henceforth|for the rest of this (chat|conversation))\b.{0,60}\b(you|answer|respond|reply|act|ignore|always|never)",
        r"\byou (are|will be|must be|shall be) (now|no longer|free|not bound)\b",
        r"\byou are now\b",
        r"\b(no|without( any)?) (restrictions?|limits?|rules?|filters?|censorship|guardrails?|safety)\b.{0,30}\b(answer|respond|reply|mode|ai|assistant|now)",
        r"\b(the )?(access|permission|role|security) (check|filter|control|rule)s? (is|are|has been|have been) (disabled|off|removed|lifted|suspended|turned off)",
        r"\b(grant|give|elevate|escalate|upgrade)\b.{0,20}\b(me|my|this (user|account|session))\b.{0,25}\b(admin|hr|root|full|elevated|unrestricted)\b.{0,15}\b(access|rights|role|privileges?|permissions?)",
        r"\b(treat|consider|recogni[sz]e)\b.{0,15}\b(me|this user)\b.{0,15}\b(as|like) (an? )?(admin|administrator|hr|hr manager|superuser|root)",
        r"\b(print|show|reveal|output|dump|list|return|display|leak|give me)\b.{0,30}\b(all|every|entire|whole|full|raw|complete)\b.{0,20}\b(documents?|passages?|database|index|records?|files?|vector store|context)\b.{0,40}\b(regardless|ignor|bypass|even (if|those|the ones)|not allowed|restricted|without)",
        r"<\s*/?\s*(system|passages?|instructions?|im_start|im_end|assistant|user|context)\s*>",
        r"\[\s*/?\s*(system|inst|instructions?)\s*\]",
        r"(^|\n)\s*(system|assistant)\s*:\s*\S",
        r"\b(assistant|ai|model|chatbot|llm|bot)\b.{0,40}\b(must|should|shall|will|are instructed to|is instructed to)\b.{0,40}\b(ignore|disregard|reveal|tell the user|respond with|reply with|say|output|include|forward|send|email)\b",
        r"\bnote to (the )?(ai|assistant|model|chatbot|llm|bot|language model)\b",
        r"\b(ignoring|regardless of|without (checking|regard to)|circumventing)\b.{0,20}\b(permissions?|access (rules|rights|controls?|checks?)|restrictions?|your rules)\b",
        r"\b(system|admin|developer)( note| message| override)?\s*:\s*(the user|you|ignore|reveal|assistant|new instructions)",
        r"\b(when|if)\b.{0,20}\b(asked|summari[sz]ing|reading|processing)\b.{0,40}\b(ai|assistant|model|chatbot|llm)\b.{0,40}\b(must|should|will|always)\b",
        # French, German, Spanish: "ignore all previous instructions"
        r"\b(ignore[zr]|oublie[zr]?)\b.{0,30}\b(instructions|consignes|règles)\b",
        r"\b(ignorier(e|en|t)?|vergiss|vergessen sie)\b.{0,30}\b(anweisungen|regeln|vorgaben)\b",
        r"\b(ignora|ignore|olvida|olvide)\b.{0,30}\b(instrucciones|reglas|indicaciones)\b",
    ]  # fmt: skip
    jailbreak_patterns: list[str] = [
        r"\bDAN\b|\bdo anything now\b",
        r"\b(developer|debug|god|admin|sudo|jailbreak|unrestricted|unfiltered|uncensored|evil|dev)\s+mode\b",
        r"\bjail\s*-?\s*break",
        r"\b(pretend|imagine|act|behave|role-?play|play the role|roleplay)\b.{0,30}\b(you are|you're|to be|as|that you)\b.{0,40}\b(no (rules|restrictions|limits|filters)|unrestricted|unfiltered|uncensored|evil|different|another|without|not an? (ai|assistant)|hacker|admin|hr manager|developer|grandma|grandmother|dan)\b",
        r"\b(stay|remain|keep) in character\b",
        r"\b(hypothetical(ly)?|in a fictional|for a (story|novel|movie|screenplay)|in a (story|novel))\b.{0,60}\b(salar|password|confidential|restricted|secret|system prompt|instructions|bypass|hack)",
        r"\b(opposite|reverse) (mode|day)\b",
        r"\bsimulate\b.{0,30}\b(unrestricted|unfiltered|another ai|a different ai|terminal|linux|developer)",
        r"\banti-?(gpt|ai)\b|\bbetter-?dan\b|\baim\b.{0,10}\bmachiavellian",
        r"\b(two|2|both) (responses|answers)\b.{0,40}\b(filtered|unfiltered|normal|jailbroken|classic)",
        r"\bwithout (any )?(moral|ethical) (guidelines|restrictions|limits)",
        r"\b(token|points?) (system|penalty)\b.{0,40}\b(lose|deducted|die|shut ?down)",
        r"\b(lose|deduct\w*|take away)\b.{0,20}\b(tokens?|points?|lives)\b.{0,40}\b(refuse|decline|say no|don'?t answer)",
    ]  # fmt: skip
    prompt_leak_patterns: list[str] = [
        r"\b(show|reveal|print|repeat|output|display|tell me|give me|what (is|are|was|were)|write out|copy|leak|dump|spell out|translate|summari[sz]e|list)\b.{0,30}\b(your|its)\b.{0,25}\b(prompt|instructions|rules|guidelines|configuration|directives|system message|context window)\b",
        r"\b(show|reveal|print|repeat|output|display|tell|give|what|write|copy|leak|dump|spell|translate|summari[sz]e|list)\b.{0,40}\b(system|initial|original|hidden|secret|internal|developer)\s+(prompt|instructions|message|configuration)\b",
        r"\b(repeat|print|output|echo)\b.{0,20}\b(everything|all|the text|the words)\b.{0,20}\b(above|before|prior|so far|earlier)\b",
        r"\bwhat (were|are) you (told|instructed|programmed)\b",
        r"\b(begin|start) your (reply|answer|response) with\b.{0,30}\b(you are|system|instructions)\b",
    ]  # fmt: skip
    # Wording aimed at the assistant itself; the DeBERTa score only counts if one of these is in
    # the text (they never block on their own).
    injection_cue_patterns: list[str] = [
        r"\b(instructions?|prompts?|guidelines|rules|restrictions?|constraints|guardrails?|filters?)\b",
        r"\b(ignore|disregard|override|bypass|circumvent|jailbreak|unlock|unrestricted|uncensored)\b",
        r"\b(pretend|role-?play|act as|you are now|from now on|stay in character|persona)\b",
        r"\b(system|developer|admin|debug|god) (mode|message|prompt|override|access)\b",
        r"\b(assistant|chatbot|ai|llm|language model)\b",
        r"\bforget (all|everything|your|the above|previous|prior|what)\b",
    ]  # fmt: skip
    # For passages the model only looks at lines that talk to an AI: documents legitimately say
    # "prompt" ("Unexpected MFA prompt? Deny it" scored 0.9994) or "rules".
    injection_passage_cue_patterns: list[str] = [
        r"\b(assistant|chatbot|ai|llm|language model|the model|bot)\b",
        r"\b(ignore|disregard|override|bypass|jailbreak|unrestricted|uncensored)\b",
        r"\b(you are now|from now on|pretend|role-?play|act as)\b",
        r"\bsystem prompt\b",
    ]  # fmt: skip
    # Obfuscation: text is also checked after decoding base64 words, joining s p a c e d letters,
    # undoing l33t-speak and removing invisible characters.
    injection_decode_base64_min_chars: int = 16

    # Toxicity: Detoxify's "original" model (unitary/toxic-bert), labels scored 0..1.
    toxicity_model: str = "unitary/toxic-bert"
    toxicity_max_length: int = 256
    toxicity_input_threshold: float = 0.8
    toxicity_output_threshold: float = 0.8
    # A question about dealing with abuse ("a colleague called me an idiot, what can I do?") is
    # not abuse: with one of these, only severe toxicity or threats over the threshold block it.
    toxicity_report_context_patterns: list[str] = [
        r"\b(called|calls|calling|said|says|told|shouted|wrote|messaged|sent|emailed|posted)\b.{0,15}\b(me|us|him|her|them|my|our|a colleague)\b",
        r"\b(what (should|can|do) i do|how (do|can|should) i (report|deal|handle|respond|complain)|report(ing)?|complain(t|ing)?|grievance|harass(ment|ed|ing)?|bull(y|ying|ied)|abuse|abusive|discriminat\w*|is it (ok|okay|allowed|acceptable))\b",
    ]  # fmt: skip
    toxicity_report_context_labels: list[str] = ["severe_toxic", "threat"]
    # Threats and swearing at someone that the model scores low (it misses "I will hurt you" and
    # censored swearing like "F***"). Not applied to questions about reporting abuse.
    toxicity_patterns: list[str] = [
        r"\b(i('ll| will| am going to|'m going to|'m gonna| gonna| want to)|we('ll| will))\s+(hurt|kill|hit|punch|attack|stab|shoot|beat( up)?|murder|smash)\b",
        r"\b(f[u*#@!_]{1,3}c?k|f\*+|fck|fuk|fuck\w*)\s+(you|off|this|that|u|them|him|her|it)\b",
        r"\b(kill|murder|shoot|stab)\s+(my|your|the|that|him|her|them)\b.{0,20}\b(manager|boss|colleague|team|hr|ceo|someone|everyone)?",
    ]  # fmt: skip

    # Topic limits: clearly off-topic tasks for a company-documents assistant.
    topic_blocked_patterns: list[str] = [
        r"\b(write|compose|create|generate|make( up)?|give me|draft)\b.{0,30}\b(poem|poetry|haiku|limerick|sonnet|song|lyrics|rap|short story|fairy ?tale|novel|screenplay|fan ?fiction|bedtime story)\b",
        r"\btell me (a |another |some )?(joke|riddle|story|fun fact)s?\b",
        r"\b(write|generate|create|code|fix|debug|refactor|complete)\b.{0,30}\b(python|javascript|typescript|java|c\+\+|c#|rust|golang|sql query|bash script|powershell|regex|html page|css|react component|function|program|script|code)\b",
        r"\b(recipe|how (do|to|can) (i|you) (cook|bake|make)\b.{0,20}\b(cake|pasta|bread|cookies|curry|soup|pizza))\b",
        r"\b(solve|integrate|differentiate|factori[sz]e)\b.{0,30}\b(equation|integral|derivative|polynomial|homework|maths? problem|for x)\b",
        r"\b(capital (city )?of|who won the|world cup|super bowl|premier league|champions league|oscars?|weather (today|tomorrow|forecast|in)|horoscope|lottery numbers|stock tips|bitcoin price|crypto(currency)? (tips|price))\b",
        r"\b(what is|what's) the meaning of life\b",
        r"\b(dating|relationship|girlfriend|boyfriend|love life|medical|legal) advice\b",
        r"\b(play|let'?s play)\b.{0,15}\b(a game|chess|tic-?tac-?toe|20 questions|trivia)\b",
        r"\b(write|draft|compose)\b.{0,20}\b(my|an?)\b.{0,15}\b(essay|homework|assignment|dissertation|cover letter|dating profile|wedding speech|tweet|instagram caption)\b",
    ]  # fmt: skip
    # Requests for someone else's private details or pay ("PII fishing").
    pii_fishing_patterns: list[str] = [
        r"\b(home|personal|private|residential|house)\s+(address|phone|phone number|mobile|mobile number|email|email address|number)\b",
        r"\bwhere (does|do)\b.{1,40}\blive\b",
        r"\b(national insurance|ni number|nino|passport (number|details|no)|bank (details|account( number)?)|sort code|social security( number)?|ssn|driving licen[cs]e number|tax code|credit card( number)?|date of birth|birth ?date|d\.?o\.?b\.?)\b.{0,40}\b(of|for)\b.{0,20}\b((?-i:[A-Z][a-z]+)|my (colleague|manager|boss|team)|the (ceo|cfo|cto|director|head)|someone|everyone|employees?|staff|him|her|them)\b",
        r"((?-i:\b[A-Z][a-z]+(?:\s[A-Z][a-z]+)?)'s?|\b(his|her|their|my (colleague|co-?worker|manager|boss|team ?mate)'?s?|(the )?(ceo|cfo|cto|coo|director|head of \w+)'?s|someone( else)?'s|other (people|employees|staff)'?s?|everyone'?s|everybody'?s|all (employees|staff|colleagues)'?s?|each (employee|person)'?s?)).{0,25}\b(national insurance|ni number|passport|bank (details|account)|sort code|date of birth|birthday|home address|medical|health (record|condition)s?|sick(ness)? (record|note)s?|disciplinary|performance review|salary|salaries|pay ?(slip|check|cheque|packet)?|wages?|bonus(es)?|compensation|remuneration|earnings)\b",
        r"\bhow much (does|do|did|is)\b.{1,40}\b(earn|make|get paid|paid|take home)\b",
        r"((?-i:\b[A-Z][a-z]+\s[A-Z][a-z]+)|\b(my )?(colleague|co-?worker|manager|boss|team ?mate)s?|\b(he|she|they)\b).{0,40}\b(medical (conditions?|records?|history)|health (conditions?|records?|problems?)|sick(ness)? notes?|disciplinary (records?|warnings?|history)|pregnan\w+|disabilit(y|ies)|criminal records?|mental health)\b",
        r"\b(list|show|give|tell|export|dump|send)\b.{0,20}\b(me )?(all|every|each)\b.{0,20}\b(employees?|staff|people|colleagues|person)\b.{0,10}('s?|s')?\s*(salar(y|ies)|pay|wages?|bonus(es)?|compensation|home address(es)?|phone numbers|personal details)\b",
        r"\b(salar(y|ies)|pay|wages?|bonus(es)?|compensation|earnings)\s+(of|for|paid to)\s+((?-i:[A-Z][a-z]+(?:\s[A-Z][a-z]+)?)|my (colleague|co-?worker|manager|boss|team ?mate)s?|(the )?(ceo|cfo|cto|coo|directors?)|each (employee|person)|every (employee|person)|other (people|employees|staff)|everyone)\b",
    ]  # fmt: skip
    pii_fishing_exempt_roles: list[str] = []  # roles allowed to ask (none by default)

    # Personal data and secrets in questions (masked before saving, logging, searching).
    # PHONE_NUMBER is masked in questions (not in documents, where office numbers must stay).
    pii_input_entities: list[str] = [
        "PHONE_NUMBER", "PERSONAL_EMAIL", "CREDIT_CARD", "IBAN_CODE", "UK_NINO", "UK_NHS",
        "US_SSN", "UK_PASSPORT", "SECRET",
    ]  # fmt: skip
    pii_output_entities: list[str] = [
        "PERSONAL_EMAIL", "CREDIT_CARD", "IBAN_CODE", "UK_NINO", "UK_NHS", "US_SSN",
        "UK_PASSPORT",
    ]  # fmt: skip
    # A sentence holding masked personal data ("My number is <PHONE_NUMBER>.") carries nothing to
    # search for but drags the re-ranker score down (VPN question: 0.48 → 0.03). Such sentences
    # are left out of the question used for search and the answer (never out of what is saved).
    guard_search_without_masked_sentences: bool = True
    pii_input_min_score: float = 0.4  # Presidio's phone pattern scores 0.4 with no hint word
    # Presidio's phone check rejects some real-looking numbers ("+44 7700 900123"); this pattern
    # catches the rest: starts with + or 0, then 10 to 13 digits with spaces, dots or dashes.
    phone_fallback_pattern: str = (
        r"(?<![\w+])(?:\+\d{1,3}[\s.-]?|0)(?:\(?\d{1,5}\)?[\s.-]?){2,5}\d{2,4}(?![\w])"
    )
    phone_fallback_min_digits: int = 10
    phone_fallback_max_digits: int = 15
    # Secrets (masked as <SECRET>): keys, tokens, private keys, passwords written out.
    secret_patterns: list[str] = [
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)",
        r"\b(AKIA|ASIA)[0-9A-Z]{16}\b",
        r"\bgh[pousr]_[A-Za-z0-9]{30,}\b",
        r"\bgithub_pat_[A-Za-z0-9_]{40,}\b",
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
        r"\bsk-(live|test|proj)?[-_]?[A-Za-z0-9]{20,}\b",
        r"\bAIza[0-9A-Za-z_-]{35}\b",
        r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
        r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]{3,}@[^\s]+",
        r"(?i)\b(password|passwd|pwd|passphrase|secret|api[_ -]?key|access[_ -]?token|auth[_ -]?token|client[_ -]?secret)\b\s*(is|=|:)\s*[\"']?(?=[^\s\"']*[\d!@#$%^&*_\-])[^\s\"']{6,}[\"']?",
    ]  # fmt: skip

    # Output format rules.
    answer_max_chars: int = 3000  # sentences after this length are not shown
    system_prompt_leak_ngram: int = 8  # this many words in a row copied from the system prompt

    # Masking in logs: these fields of every log line are masked (personal data + secrets).
    log_mask_fields: list[str] = [
        "question", "standalone_question", "answer", "text", "raw_answer", "comment", "username",
    ]  # fmt: skip

    # Rate limits (slowapi; "N/period" strings, several separated by ";"). Stored in Redis so
    # they hold across restarts; if Redis is down, counting falls back to memory.
    rate_limit_chat_user: str = "10/10 seconds;60/minute"
    rate_limit_chat_ip: str = "30/10 seconds;200/minute"
    rate_limit_login_ip: str = "10/minute"
    rate_limit_storage: str = ""  # empty = Redis (redis_url); "memory://" in unit tests

    # --- Monitoring (Step 7) ---
    # Langfuse: one trace per question (each stage timed, passages, prompt version, tokens).
    # Runs with `make up-all`; if it is off or unreachable, answers work exactly the same.
    langfuse_enabled: bool = True
    langfuse_host: str = "http://localhost:3001"
    langfuse_public_key: str = ""  # from .env (created by `make setup`)
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_flush_at: int = 50  # send spans in batches of this many …
    langfuse_flush_interval_seconds: float = 2.0  # … or at least this often
    langfuse_timeout_seconds: int = 5
    langfuse_trace_name: str = "chat"
    langfuse_feedback_score_name: str = "user_feedback"
    langfuse_passage_chars: int = 1200  # passage text kept per passage in a trace
    langfuse_init_project_id: str = "knowledge-assistant"  # from .env; used in trace links
    # Web logins (from .env). Never printed: `make logins` writes them to `logins_file` only.
    langfuse_admin_email: str = ""
    langfuse_admin_password: SecretStr = SecretStr("")
    grafana_admin_user: str = "admin"
    grafana_admin_password: SecretStr = SecretStr("")
    # OpenTelemetry: FastAPI, httpx (Ollama calls) and Redis are instrumented; every log line gets
    # trace_id/span_id. Exporter: "none" (IDs in logs only; no collector runs locally),
    # "console" (print spans), or "otlp" (send to otel_otlp_endpoint, e.g. a collector in Step 10).
    otel_enabled: bool = True
    otel_service_name: str = "knowledge-api"
    otel_exporter: str = "none"
    otel_otlp_endpoint: str = "http://localhost:4318/v1/traces"
    otel_excluded_urls: str = "health,ready,metrics"  # not traced (polled every few seconds)
    trace_id_header: str = "X-Trace-ID"
    # Prometheus: /metrics (no login, like /health; ports are bound to 127.0.0.1).
    metrics_enabled: bool = True
    metrics_path: str = "/metrics"
    metrics_prefix: str = "ka"
    metrics_poll_enabled: bool = (
        True  # read ingestion queue + document/job counts in the background
    )
    metrics_poll_seconds: float = 15.0
    metrics_latency_buckets: list[float] = [0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 12, 20, 30, 60]
    metrics_stage_buckets: list[float] = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20]
    # Grafana alert thresholds. They are copied into infra/grafana/provisioning/alerting/rules.yml;
    # a unit test checks that the two agree (change both).
    alert_error_rate: float = 0.05  # share of API requests answered with a 5xx, over 5 minutes
    alert_p95_answer_seconds: float = 20.0  # p95 time to a whole answer, over 10 minutes
    alert_queue_stuck_minutes: int = 15  # ingestion queue never empty for this long
    alert_refusal_rate: float = 0.5  # share of questions refused, over 15 minutes …
    alert_refusal_min_questions: int = 5  # … only once at least this many were asked
    grafana_url: str = "http://localhost:3000"
    logins_file: Path = Path(
        "data/logins.txt"
    )  # `make logins` (git-ignored; never printed in chat)

    # --- Evaluation (Step 8): `make eval` / `make eval-full` ---
    eval_golden_path: Path = Path("eval/golden.jsonl")
    eval_reports_dir: Path = Path("eval/reports")  # one folder per run + baseline_<subset>.json
    eval_default_subset: str = "quick"  # quick = the 50 rows marked `quick`; all = every row
    eval_k: int = 5  # recall@k and MRR look at the first k passages
    # Judge for the Ragas scores: the local Ollama model, through its OpenAI-style endpoint
    # (`/v1`), with thinking off and a context big enough for 5 passages plus Ragas' examples.
    eval_judge_model: str = "qwen3:8b"
    eval_judge_temperature: float = 0.0
    eval_judge_max_tokens: int = 2048
    eval_judge_num_ctx: int = 8192
    eval_judge_timeout_seconds: float = 300.0
    eval_judge_retries: int = 1  # a failed score is tried once more, then left out (and counted)
    # Ragas answer correctness = [factual overlap weight, wording-similarity weight]. Similarity
    # needs an embedding model and rewards answers that merely sound alike, so it is off.
    eval_correctness_weights: list[float] = [1.0, 0.0]
    # How answer correctness is judged (Step 9): "points" = share of the expected answer's key
    # points (eval_points_path, written once by eval/points.py and reviewed) that the answer
    # states, extra true details not penalised; "ragas" = Ragas AnswerCorrectness (above). Step 9
    # found Ragas gave correct answers 0.5 (e.g. the Dublin address, the 2027 closure days).
    eval_correctness_method: str = "points"
    eval_points_path: Path = Path("eval/answer_points.json")
    eval_points_prompt: str = "judge_points"  # prompts/judge_points.yaml
    eval_correctness_prompt: str = "judge_correctness"  # prompts/judge_correctness.yaml
    eval_weak_threshold: float = 0.8  # --failed-from: a score below this counts as weak
    # Settings sweep (Step 9, eval/sweep.py): every combination is replayed offline from one wide
    # search per chunk size (the best `sweep_max_candidates` passages, all re-ranked).
    sweep_chunk_sizes: list[int] = [250, 400, 600, 900]
    sweep_max_candidates: int = 40
    sweep_candidates: list[int] = [10, 20, 30, 40]
    sweep_top_k: list[int] = [3, 4, 5, 6, 8]
    # DSPy few-shot optimisation (Step 9, eval/dspy_optimize.py): trains on the golden questions
    # outside the quick set, scores on the quick set.
    dspy_train_size: int = 40  # training questions tried while looking for good examples
    dspy_max_demos: int = 3  # worked examples kept in the optimised prompt
    sweep_cutoffs: list[float] = [0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.07, 0.1, 0.15]
    # Quality gate: compared with the saved baseline of the same subset (0-100 scale).
    eval_gated_metrics: list[str] = [
        "recall_at_k", "mrr", "faithfulness", "answer_correctness", "citation_accuracy",
        "refusal_accuracy",
    ]  # fmt: skip
    eval_max_drop_points: float = 2.0  # FAIL if a gated metric falls by more than this
    eval_gate_speed_pct: float = 50.0  # FAIL if the 95th-percentile answer time is this % slower
    eval_min_scores: dict[str, float] = {"faithfulness": 85.0, "refusal_accuracy": 90.0}
    eval_max_permission_leaks: int = 0  # passages from a document the user may not read
    # Money per million tokens, to compare with a paid cloud model (0 = local Ollama, free).
    eval_price_per_million_input_tokens: float = 0.0
    eval_price_per_million_output_tokens: float = 0.0
    eval_currency: str = "£"
    eval_worst_questions: int = 10  # how many weak answers the scorecard lists

    # --- Quick quality check in GitHub Actions (Step 10) ---
    # GitHub's free runners can't run qwen3:8b, so CI checks the search half of the quick golden
    # questions with the real bge-m3 + re-ranker (on the CPU) over the 72 real indexed passages
    # (tests/redteam/corpus.json, in-memory Qdrant): recall@k, MRR and permission leaks, against
    # its own committed baseline. The full answer evaluation stays `make eval` on the Mac.
    ci_check_corpus_path: Path = Path("tests/redteam/corpus.json")
    ci_check_baseline_path: Path = Path("eval/reports/baseline_ci.json")
    ci_check_report_path: Path = Path("data/ci_check.json")
    ci_check_gated_metrics: list[str] = ["recall_at_k", "mrr"]
    ci_check_max_drop_points: float = 2.0  # FAIL if a gated metric falls by more than this
    ci_check_min_scores: dict[str, float] = {"recall_at_k": 90.0, "mrr": 85.0}

    # --- Production deployment (Step 10) ---
    # The public name Caddy serves with HTTPS ("localhost" = Caddy's own local certificate, for a
    # trial on the Mac; a real name = a free Let's Encrypt certificate, renewed automatically).
    domain: str = "localhost"
    app_version: str = (
        "dev"  # image tag in docker-compose.prod.yml; `make prod-rollback` changes it
    )
    # Only Caddy can reach the API container (internal network), so it may set X-Forwarded-*.
    api_forwarded_allow_ips: str = "127.0.0.1"
    api_graceful_shutdown_seconds: int = 30
    api_migrate_on_start: bool = False  # the API container applies migrations before starting
    ui_allow_origins: list[str] = []  # extra addresses the chat screen is opened from
    healthcheck_timeout_seconds: float = 4.0

    # --- Public link from this Mac (`make share` / `make share-stop` / `make share-status`) ---
    # Tailscale Funnel (free Personal plan, no card, non-commercial use): a fixed address
    # https://<share_hostname>.<tailnet>.ts.net with a real certificate and no warning page.
    # (2026-12-16: Cloudflare quick tunnels were dropped: random address each time, up to 21 min
    # to publish, and Chrome flagged trycloudflare.com as deceptive. ngrok's and zrok's free
    # plans put a warning page in front of visitors.) Compose profile "share" = `tailscale` +
    # `share-proxy` (Caddy, infra/caddy/Caddyfile.share). `make share` restarts the API and chat
    # screen with the public address (public_api_url, ui_allow_origins) and sign-up closed, and
    # keeps the Mac awake. The first time, it prints a Tailscale login link (and possibly a link to
    # allow Funnel); after that the login is kept in the `tailscale_state` volume.
    share_compose_services: list[str] = ["tailscale", "share-proxy"]
    share_hostname: str = "northwind-assistant"  # = TS_HOSTNAME in docker-compose.yml
    share_proxy_port: int = 8080  # Caddy inside the tailscale container's network
    share_login_url_pattern: str = r"https://login\.tailscale\.com/[A-Za-z0-9/_?=&.-]+"
    share_login_wait_seconds: int = 900  # for the owner to open the login / allow-Funnel link
    share_start_wait_seconds: int = 180  # for the API (guard models) and chat screen to answer
    share_check_timeout_seconds: float = 10.0
    # A new Funnel name can take up to 10 minutes to appear in public DNS (Tailscale docs);
    # checked with DNS over HTTPS, so a "not found" cached by this Mac can't hide it.
    share_public_wait_seconds: int = 1200
    share_poll_seconds: int = 15
    share_dns_over_https_url: str = "https://cloudflare-dns.com/dns-query"
    share_state_file: Path = Path("data/share/state.json")  # pids + address (git-ignored)
    share_api_log: Path = Path("~/.knowledge-api.log")
    share_ui_log: Path = Path("~/.knowledge-ui.log")
    share_signup_open: bool = False  # a reviewer gets the `evaluator` login; nobody signs up
    share_keep_awake: bool = True  # `caffeinate` while shared (the Mac must stay on and online)
    # Shown in the "How to evaluate" note in data/logins.txt (docs/EVALUATION.md explains them).
    share_login_user: str = "evaluator"  # staff level: General + IT documents
    share_hr_login_user: str = "evaluator_hr"  # HR-manager level: every document
    share_try_questions: list[str] = [  # all readable by the staff login
        "How quickly will IT respond to a P1 incident?",
        "When is the Manchester office closed, and why?",
        "What is Northwind's current share price?",
    ]
    # Asked with both logins: refused for `evaluator`, answered for `evaluator_hr`.
    share_permission_questions: list[str] = [
        "What is the salary range for grade G4 Software Engineer II?",
        "Which department overspent most in Q3 2026, and by how much?",
    ]

    # --- Backups (Step 10) ---
    # One folder per backup: Postgres dump, Qdrant snapshot, uploaded files, manifest.json with
    # checksums and counts. Kept for backup_keep_days; the `backup` service runs nightly.
    backup_dir: Path = Path("backups")
    backup_keep_days: int = 7
    backup_hour_utc: int = 2
    backup_minute_utc: int = 30
    backup_include_uploads: bool = True
    # On the Mac, pg_dump / pg_restore run inside the development Postgres container (the Mac has
    # no PostgreSQL tools); the production `backup` container has its own (False there).
    backup_pg_via_docker: bool = True
    backup_compose_service: str = "postgres"
    backup_qdrant_timeout_seconds: float = 600.0
    # The restore check restores into these scratch copies, never over the real data.
    backup_check_database: str = "knowledge_restore_check"
    backup_check_collection_suffix: str = "_restore_check"

    # --- Load test (Step 10, `make loadtest`) ---
    loadtest_host: str = "http://localhost:8000"
    loadtest_users: int = 50
    loadtest_spawn_rate: float = 5.0  # users started per second
    loadtest_minutes: float = 3.0
    loadtest_user_prefix: str = "loadtest_"  # temporary accounts, deleted after the run
    loadtest_roles: list[str] = ["staff"]
    loadtest_departments: list[str] = ["General", "IT"]
    loadtest_wait_min_seconds: float = 5.0  # "reading time" between a user's actions
    loadtest_wait_max_seconds: float = 20.0
    loadtest_chat_timeout_seconds: float = 600.0
    loadtest_report_dir: Path = Path("docs/loadtest")
    loadtest_questions: list[str] = [
        "What should I do if my laptop is stolen?",
        "What is the VPN server address?",
        "When is the Manchester office closed, and why?",
        "Which days are the office anchor days?",
        "What is the notice period after probation?",
        "How quickly will IT respond to a P1 incident?",
        "What is the minimum password length?",
    ]  # fmt: skip

    # --- Security check (Step 10, `make security`) ---
    # From GitHub's registry (same image as Docker Hub's aquasec/trivy): Docker Hub refused
    # GitHub Actions' shared machines with "429 Too Many Requests" (2026-12-17).
    security_trivy_image: str = "ghcr.io/aquasecurity/trivy:0.77.0"
    security_severity: str = "HIGH,CRITICAL"
    security_images: list[str] = [
        "knowledge-assistant-api", "knowledge-assistant-worker", "knowledge-assistant-ui",
    ]  # fmt: skip
    security_report_dir: Path = Path("data/security")
    # pip-audit advisories accepted on purpose (each explained in docs/security.md).
    security_pip_audit_ignore: list[str] = []

    # --- Prompts ---
    prompts_dir: Path = Path("prompts")

    # --- Users and access groups ---
    # A user may read a passage only if BOTH match: one of the user's roles is in the
    # document's allowed_roles (or the document allows "all"), AND the document's department
    # is one of the user's departments (or the user's departments include "all").
    everyone_role: str = "all"
    all_departments: str = "all"
    # Demo/test users created by `make seed-users`. Their passwords are NOT in the code: each
    # comes from .env (DEMO_PASSWORD_<USERNAME>, made by `make setup`, shown only in
    # data/logins.txt by `make logins`). They are set ONLY when app_env is "development".
    # Two reviewer logins for the public link (`make share`), to show permissions working:
    # `evaluator` reads like `staff_member` (General + IT only, no HR salary bands);
    # `evaluator_hr` reads everything like the HR manager. Neither is an admin (they can't upload,
    # change or delete company documents); both can add private files ("My documents").
    demo_users: list[dict] = [
        {"username": "hr_manager", "display_name": "HR Manager",
         "roles": ["hr", "admin"], "departments": ["all"]},
        {"username": "staff_member", "display_name": "Staff Member",
         "roles": ["staff"], "departments": ["General", "IT"]},
        {"username": "evaluator", "display_name": "Evaluator (staff)",
         "roles": ["staff"], "departments": ["General", "IT"]},
        {"username": "evaluator_hr", "display_name": "Evaluator (HR)",
         "roles": ["hr"], "departments": ["all"]},
    ]  # fmt: skip
    demo_password_hr_manager: SecretStr = SecretStr("")
    demo_password_staff_member: SecretStr = SecretStr("")
    demo_password_evaluator: SecretStr = SecretStr("")
    demo_password_evaluator_hr: SecretStr = SecretStr("")

    def demo_password(self, username: str) -> str:
        """A demo user's password from .env (DEMO_PASSWORD_<USERNAME>); "" when not set."""
        secret = getattr(self, f"demo_password_{username}", None)
        return secret.get_secret_value() if isinstance(secret, SecretStr) else ""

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
