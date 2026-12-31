"""Environment-driven configuration for QueryGuard."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    db_backend: str = "sqlite"  # "sqlite" or "mysql"
    sqlite_path: Path = Path("data/ops_demo.db")

    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "queryguard_ro"
    mysql_password: str = "readonly_pass_change_me"
    mysql_database: str = "commerce_ops"

    llm_provider: str = "mock"  # "mock" or "openai"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"

    max_retries: int = 3
    max_rows: int = 200
    max_explain_rows: int = 50_000
    query_timeout_ms: int = 5_000
    block_select_star: bool = True

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> "Settings":
        load_dotenv(dotenv_path=env_file)
        return cls(
            db_backend=os.getenv("QG_DB_BACKEND", "sqlite").strip().lower(),
            sqlite_path=Path(os.getenv("QG_SQLITE_PATH", "data/ops_demo.db")),
            mysql_host=os.getenv("QG_MYSQL_HOST", "127.0.0.1"),
            mysql_port=int(os.getenv("QG_MYSQL_PORT", "3306")),
            mysql_user=os.getenv("QG_MYSQL_USER", "queryguard_ro"),
            mysql_password=os.getenv("QG_MYSQL_PASSWORD", "readonly_pass_change_me"),
            mysql_database=os.getenv("QG_MYSQL_DATABASE", "commerce_ops"),
            llm_provider=os.getenv("QG_LLM_PROVIDER", "mock").strip().lower(),
            llm_api_key=os.getenv("QG_LLM_API_KEY", ""),
            llm_base_url=os.getenv("QG_LLM_BASE_URL", "https://api.openai.com/v1"),
            llm_model=os.getenv("QG_LLM_MODEL", "gpt-4o-mini"),
            max_retries=int(os.getenv("QG_MAX_RETRIES", "3")),
            max_rows=int(os.getenv("QG_MAX_ROWS", "200")),
            max_explain_rows=int(os.getenv("QG_MAX_EXPLAIN_ROWS", "50000")),
            query_timeout_ms=int(os.getenv("QG_QUERY_TIMEOUT_MS", "5000")),
            block_select_star=os.getenv("QG_BLOCK_SELECT_STAR", "true").lower() in ("1", "true", "yes"),
        )
