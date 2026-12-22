"""Application settings."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.env_validation import (
    STRICT_ENVIRONMENTS,
    collect_backend_startup_issues,
    configured_credential,
    parse_ym_campaign_ids,
    raise_for_issues,
)
from common.file_secrets import load_file_secrets
from common.redis_url import build_redis_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = Field(default="dev", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    tz: str = Field(default="Europe/Warsaw", alias="TZ")

    ch_host: str = Field(default="localhost", alias="CH_HOST")
    ch_port: int = Field(default=8123, alias="CH_PORT")
    ch_user: str = Field(default="default", alias="CH_USER")
    ch_password: str = Field(default="", alias="CH_PASSWORD")
    ch_db: str = Field(default="mp_analytics", alias="CH_DB")
    ch_pool_maxsize: int = Field(default=16, alias="CH_POOL_MAXSIZE")
    ch_connect_timeout_seconds: int = Field(default=5, alias="CH_CONNECT_TIMEOUT_SECONDS")
    ch_query_timeout_seconds: int = Field(default=30, alias="CH_QUERY_TIMEOUT_SECONDS")

    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    redis_username: str = Field(default="", alias="REDIS_USERNAME")
    redis_password: str = Field(default="", alias="REDIS_PASSWORD")
    admin_api_key: str = Field(default="", alias="ADMIN_API_KEY")
    admin_allowed_networks: str = Field(
        default="",
        alias="ADMIN_ALLOWED_NETWORKS",
        description="Comma-separated CIDRs allowed to use the master admin key; empty = any",
    )
    public_read_api: bool = Field(
        default=False,
        alias="PUBLIC_READ_API",
        description="Legacy mode: allow anonymous reads of default-org analytics (dev only)",
    )
    auth_cache_ttl_seconds: int = Field(default=30, alias="AUTH_CACHE_TTL_SECONDS")
    metrics_bearer_token: str = Field(default="", alias="METRICS_BEARER_TOKEN")
    metrics_refresh_seconds: int = Field(default=30, alias="METRICS_REFRESH_SECONDS")
    readiness_cache_seconds: float = Field(default=5.0, alias="READINESS_CACHE_SECONDS")
    query_cache_ttl_seconds: int = Field(
        default=300,
        alias="QUERY_CACHE_TTL_SECONDS",
        description="TTL of cached analytics query results in Redis; 0 disables the cache",
    )
    query_cache_max_entry_bytes: int = Field(
        default=1_048_576,
        alias="QUERY_CACHE_MAX_ENTRY_BYTES",
        description="Results larger than this are served but not cached",
    )
    webhook_secret_key: str = Field(default="", alias="WEBHOOK_SECRET_KEY")
    webhook_allow_private_targets: bool = Field(
        default=False,
        alias="WEBHOOK_ALLOW_PRIVATE_TARGETS",
        description="Allow webhook URLs resolving to private/loopback IPs (dev only)",
    )
    openapi_enabled: bool = Field(default=True, alias="OPENAPI_ENABLED")
    cors_origins: str = Field(
        default="",
        alias="CORS_ORIGINS",
        description="Comma-separated allowed origins for CORS",
    )

    ai_api_url: str = Field(default="", alias="AI_API_URL")
    ai_api_key: str = Field(default="", alias="AI_API_KEY")
    ai_model: str = Field(default="gpt-4o-mini", alias="AI_MODEL")
    llama_cpp_url: str = Field(default="", alias="LLAMA_CPP_URL")
    llama_cpp_api_key: str = Field(default="", alias="LLAMA_CPP_API_KEY")
    llama_cpp_model: str = Field(default="local-model", alias="LLAMA_CPP_MODEL")
    llama_cpp_timeout_seconds: float = Field(default=90.0, alias="LLAMA_CPP_TIMEOUT_SECONDS")

    wb_account_id: str = Field(default="default", alias="WB_ACCOUNT_ID")
    ozon_account_id: str = Field(default="default", alias="OZON_ACCOUNT_ID")
    wb_finance_token: str = Field(default="", alias="WB_TOKEN_FINANCE")
    wb_prices_token: str = Field(default="", alias="WB_TOKEN_PRICES")
    wb_promotion_token: str = Field(default="", alias="WB_TOKEN_PROMOTION")
    ozon_perf_client_id: str = Field(default="", alias="OZON_PERF_CLIENT_ID")
    ozon_perf_client_secret: str = Field(default="", alias="OZON_PERF_CLIENT_SECRET")
    wb_statistics_token: str = Field(default="", alias="WB_TOKEN_STATISTICS")
    wb_analytics_token: str = Field(default="", alias="WB_TOKEN_ANALYTICS")
    wb_marketplace_token: str = Field(default="", alias="WB_TOKEN_MARKETPLACE")
    wb_content_token: str = Field(default="", alias="WB_TOKEN_CONTENT")
    wb_feedbacks_token: str = Field(
        default="",
        alias="WB_TOKEN_FEEDBACKS",
        description="Token with the 'Вопросы и отзывы' category; falls back to WB_TOKEN_CONTENT",
    )
    marketplace_actions_enabled: bool = Field(
        default=False,
        alias="MARKETPLACE_ACTIONS_ENABLED",
        description="The workers' kill switch for price and bid writes; shown in the UI",
    )
    review_auto_reply_actions_enabled: bool | None = Field(
        default=None,
        alias="REVIEW_AUTO_REPLY_ACTIONS_ENABLED",
        description="Override for review replies; falls back to MARKETPLACE_ACTIONS_ENABLED",
    )
    ozon_client_id: str = Field(default="", alias="OZON_CLIENT_ID")
    ozon_api_key: str = Field(default="", alias="OZON_API_KEY")
    ym_api_key: str = Field(default="", alias="YM_API_KEY")
    ym_api_key_pricing: str = Field(default="", alias="YM_API_KEY_PRICING")
    ym_api_key_reviews: str = Field(default="", alias="YM_API_KEY_REVIEWS")
    ym_business_id: str = Field(default="", alias="YM_BUSINESS_ID")
    ym_campaign_id: str = Field(default="", alias="YM_CAMPAIGN_ID")
    ym_campaign_ids_raw: str = Field(default="", alias="YM_CAMPAIGN_IDS")
    ym_account_id: str = Field(default="", alias="YM_ACCOUNT_ID")
    ym_stock_mode: str = Field(
        default="grouped", alias="YM_STOCK_MODE", pattern="^(grouped|partner)$"
    )
    ym_allow_business_wide_ads: bool = Field(default=False, alias="YM_ALLOW_BUSINESS_WIDE_ADS")

    rate_limit_per_minute: str = Field(default="100/minute", alias="RATE_LIMIT_PER_MINUTE")
    admin_rate_limit_per_minute: str = Field(
        default="20/minute", alias="ADMIN_RATE_LIMIT_PER_MINUTE"
    )

    bormosklad_peer_url: str = Field(default="", alias="BORMOSKLAD_PEER_URL")
    bridge_self_url: str = Field(default="", alias="BORMO_BRIDGE_SELF_URL")
    bridge_shared_secret: str = Field(default="", alias="BORMO_BRIDGE_SHARED_SECRET")
    bridge_allow_private_targets: bool = Field(
        default=False, alias="BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS"
    )

    @field_validator("review_auto_reply_actions_enabled", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "wb_finance_token",
        "wb_prices_token",
        "wb_promotion_token",
        "ozon_perf_client_id",
        "ozon_perf_client_secret",
        "wb_statistics_token",
        "wb_analytics_token",
        "wb_marketplace_token",
        "wb_content_token",
        "wb_feedbacks_token",
        "ozon_client_id",
        "ozon_api_key",
        "ym_api_key",
        "ym_api_key_pricing",
        "ym_api_key_reviews",
        "ym_business_id",
        "ym_campaign_id",
        "ym_campaign_ids_raw",
        mode="before",
    )
    @classmethod
    def normalize_marketplace_credential(cls, value: str | None) -> str:
        return configured_credential(value)

    @property
    def is_strict_env(self) -> bool:
        return self.app_env.strip().casefold() in STRICT_ENVIRONMENTS

    @property
    def ym_campaign_ids(self) -> tuple[str, ...]:
        raw = self.ym_campaign_id or self.ym_campaign_ids_raw
        try:
            return parse_ym_campaign_ids(raw)
        except ValueError:
            return ()

    @property
    def authenticated_redis_url(self) -> str:
        return build_redis_url(self.redis_url, self.redis_password, self.redis_username)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_file_secrets()
    settings = Settings()
    raise_for_issues(
        "backend startup",
        collect_backend_startup_issues(
            {
                "APP_ENV": settings.app_env,
                "ADMIN_API_KEY": settings.admin_api_key,
                "CH_USER": settings.ch_user,
                "CH_PASSWORD": settings.ch_password,
                "REDIS_PASSWORD": settings.redis_password,
                "WEBHOOK_SECRET_KEY": settings.webhook_secret_key,
                "PUBLIC_READ_API": "1" if settings.public_read_api else "",
                "WEBHOOK_ALLOW_PRIVATE_TARGETS": (
                    "1" if settings.webhook_allow_private_targets else ""
                ),
            }
        ),
    )
    return settings
