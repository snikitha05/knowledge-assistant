"""All application settings live here (CLAUDE.md rule 3).

Values are read from environment variables / the `.env` file.
Defaults are safe for local development. Secrets have no usable default;
`make setup` generates them into `.env`.
"""

from functools import lru_cache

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

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password.get_secret_value()}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
