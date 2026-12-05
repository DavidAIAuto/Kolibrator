"""Application settings loaded from environment / .env (see repo-root .env.example)."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_JWT_PLACEHOLDER = "replace-with-64-char-random-hex"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # App & Security
    environment: Literal["development", "test", "staging", "production"] = "development"
    jwt_secret_key: SecretStr = SecretStr(_JWT_PLACEHOLDER)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_access_expire_minutes: int = Field(default=15, gt=0)
    jwt_refresh_expire_days: int = Field(default=7, gt=0)
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    # Public URL of the web app, used for links in alert emails and Telegram messages.
    app_url: str | None = "http://localhost:3000"
    # "none" is needed when the web app and the API are on different sites (e.g. Vercel +
    # Railway); the refresh cookie is then always sent with Secure.
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    # Run the ARQ worker (scheduled syncs, grading, alerts) inside the API process instead
    # of a separate one: one small machine for both, e.g. on a free hosting allowance.
    run_worker_in_api: bool = False

    # Database & Cache
    database_url: str = "postgresql+asyncpg://aether:aether_pass@localhost:5432/aether_quant"
    redis_url: str = "redis://localhost:6379/0"
    db_pool_size: int = 10
    db_echo: bool = False

    # LLM Reasoning
    llm_provider: Literal["anthropic", "openai"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    llm_model_name: str = "claude-sonnet-5-5"  # used when llm_provider == "anthropic"
    openai_model_name: str = "gpt-5.5"  # used when llm_provider == "openai"

    # Market & Sports Providers
    twelvedata_api_key: SecretStr | None = None
    oanda_api_key: SecretStr | None = None
    oanda_account_id: str | None = None
    oanda_env: Literal["practice", "live"] = "practice"
    fmp_api_key: SecretStr | None = None
    massive_api_key: SecretStr | None = None
    apifootball_api_key: SecretStr | None = None
    odds_api_key: SecretStr | None = None
    # football-data.org (free key): live and today's scores for the live goals page.
    football_data_org_api_key: SecretStr | None = None
    fred_api_key: SecretStr | None = None

    # Notifications
    resend_api_key: SecretStr | None = None
    email_from: str = "alerts@kolibrator.local"
    telegram_bot_token: SecretStr | None = None

    @field_validator(
        "anthropic_api_key",
        "openai_api_key",
        "twelvedata_api_key",
        "oanda_api_key",
        "fmp_api_key",
        "massive_api_key",
        "apifootball_api_key",
        "odds_api_key",
        "football_data_org_api_key",
        "fred_api_key",
        "resend_api_key",
        "telegram_bot_token",
        "oanda_account_id",
        "app_url",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, v: object) -> object:
        return None if v == "" else v

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, v: object) -> object:
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @model_validator(mode="after")
    def _check_secrets(self) -> "Settings":
        if self.environment not in ("development", "test"):
            key = self.jwt_secret_key.get_secret_value()
            if key == _JWT_PLACEHOLDER or len(key) < 32:
                raise ValueError(
                    "JWT_SECRET_KEY must be set to a strong secret outside development"
                )
        return self

    @property
    def is_dev(self) -> bool:
        return self.environment == "development"


@lru_cache
def get_settings() -> Settings:
    return Settings()
