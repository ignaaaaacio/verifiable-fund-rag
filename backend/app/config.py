"""Application settings, read from environment variables (Twelve-Factor style)."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # .env next to the backend, or backend/.env when a script is run from the repo root.
    model_config = SettingsConfigDict(
        env_file=(".env", "backend/.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "FundRAG"
    environment: str = "development"

    # Supabase Postgres connection string, e.g.
    # postgresql+psycopg://postgres:<password>@db.<project>.supabase.co:5432/postgres
    database_url: str = "sqlite:///./local.db"
    # SQLAlchemy pool. Session mode on the Supabase pooler holds one server connection
    # per client, and the default pool size is 15 on Nano through Medium.
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # OpenAI
    openai_api_key: str = ""
    llm_model: str = "gpt-6-luna"

    # Embeddings / NLI (run locally on the CPU)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    nli_model: str = "cross-encoder/nli-deberta-v3-xsmall"
    nli_window_tokens: int = 350
    # G3. "llm" asks the model; "nli" uses the local entailment model; "off" skips the gate.
    # G3_ENABLED=false forces off, whichever mode is set.
    g3_mode: Literal["llm", "nli", "off"] = "llm"
    g3_enabled: bool = True
    g3_min_entailment: float = 0.5

    # Limits
    rate_limit_per_minute: int = 60
    # Text-route gate: the top passage must reach this reciprocal-rank score.
    g4_min_score: float = 0.015
    # Extra browser origins, comma-separated. localhost:5173 is always allowed.
    cors_origins: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
