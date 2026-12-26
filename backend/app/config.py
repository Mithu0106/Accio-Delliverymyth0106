"""Application configuration loaded from environment variables / .env."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # TMS Sandbox
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_rpm: int = 28  # Safety margin under the 30 req/min/key cap
    tms_timeout_seconds: float = 15.0
    tms_max_retries: int = 3

    # AI Provider ("gemini" | "fallback")
    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Database: set DATABASE_URL (Neon / Supabase Postgres) for production persistence;
    # falls back to local SQLite (DATABASE_PATH) when DATABASE_URL is empty.
    database_url: str = ""
    database_path: str = "./dellivery.db"

    # Eval hooks toggle
    eval_mode: bool = True

    # CORS
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Paid-tier cost rates (INR per 1M tokens) for operations reporting.
    # Gemini 3.5 Flash-Lite paid tier: $0.30/1M input, $2.50/1M output (~₹85/USD).
    gemini_input_inr_per_1m: float = 25.5
    gemini_output_inr_per_1m: float = 212.5

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
