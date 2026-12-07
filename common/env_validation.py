"""Runtime configuration validation helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

PLACEHOLDER_VALUES = frozenset(
    {
        "...",
        "change_me",
        "replace_me",
        "replace-me",
        "replace-with-long-random-admin-key",
        "replace-with-real-ozon-api-key",
        "replace-with-real-ozon-client-id",
        "replace-with-real-yandex-market-api-key",
        "replace-with-real-wb-analytics-token",
        "replace-with-real-wb-statistics-token",
        "replace-with-strong-clickhouse-password",
        "replace-with-strong-bootstrap-clickhouse-password",
        "replace-with-strong-readonly-password",
        "replace-with-strong-value",
    }
)
PLACEHOLDER_PREFIXES = ("replace-with-", "change-me", "changeme")
INSECURE_CLICKHOUSE_USERS = frozenset({"admin", "default"})
STRICT_ENVIRONMENTS = frozenset({"prod", "production", "stage", "staging"})
# These are optional integrations, independent of infrastructure startup.
MARKETPLACE_CREDENTIAL_GROUPS = {
    "ozon_seller": ("OZON_CLIENT_ID", "OZON_API_KEY"),
    "ozon_performance": ("OZON_PERF_CLIENT_ID", "OZON_PERF_CLIENT_SECRET"),
    "yandex_market": ("YM_API_KEY", "YM_BUSINESS_ID", "YM_CAMPAIGN_ID"),
}
MARKETPLACE_CREDENTIAL_KEYS = (
    "WB_TOKEN_STATISTICS",
    "WB_TOKEN_ANALYTICS",
    "WB_TOKEN_FINANCE",
    "WB_TOKEN_MARKETPLACE",
    "WB_TOKEN_PRICES",
    "WB_TOKEN_PROMOTION",
    "WB_TOKEN_CONTENT",
    "WB_TOKEN_FEEDBACKS",
    "YM_API_KEY_PRICING",
    "YM_API_KEY_REVIEWS",
    *(key for keys in MARKETPLACE_CREDENTIAL_GROUPS.values() for key in keys),
)


class InvalidConfigurationError(RuntimeError):
    """Raised when required runtime configuration is missing or unsafe."""


def _normalized(value: str | None) -> str:
    return (value or "").strip()


def is_placeholder(value: str | None) -> bool:
    normalized = _normalized(value).casefold()
    return (
        not normalized
        or normalized in PLACEHOLDER_VALUES
        or normalized.startswith(PLACEHOLDER_PREFIXES)
    )


def configured_credential(value: str | None) -> str:
    """Treat blank and example credentials as absent, never as live API keys."""
    return "" if is_placeholder(value) else _normalized(value)


MARKETPLACE_SOURCE_LABELS = {
    "ozon_seller": ("ozon", "Ozon Seller"),
    "ozon_performance": ("ozon", "Ozon Performance"),
    "yandex_market": ("ym", "Яндекс Маркет"),
}


def collect_marketplace_warnings(env: Mapping[str, str | None]) -> list[dict[str, Any]]:
    """Return structured warnings for partially configured marketplace integrations."""
    warnings: list[dict[str, Any]] = []
    for name, keys in MARKETPLACE_CREDENTIAL_GROUPS.items():
        present = [key for key in keys if configured_credential(env.get(key))]
        if present and len(present) != len(keys):
            missing = [key for key in keys if key not in present]
            source, label = MARKETPLACE_SOURCE_LABELS.get(name, (name, name))
            if len(missing) == 1:
                msg = f"{label} ({source}): не задан обязательный параметр {missing[0]}"
            else:
                msg = f"{label} ({source}): не заданы обязательные параметры {', '.join(missing)}"
            warnings.append({"source": source, "group": name, "missing": missing, "message": msg})
    # Secondary YM keys (pricing / reviews) require base YM business & campaign IDs.
    if any(configured_credential(env.get(k)) for k in ("YM_API_KEY_PRICING", "YM_API_KEY_REVIEWS")):
        missing_ym = [
            k for k in ("YM_BUSINESS_ID", "YM_CAMPAIGN_ID") if not configured_credential(env.get(k))
        ]
        if missing_ym:
            warnings.append(
                {
                    "source": "ym",
                    "group": "yandex_market_secondary",
                    "missing": missing_ym,
                    "message": (
                        "Яндекс Маркет (ym): не заданы обязательные параметры "
                        + ", ".join(missing_ym)
                    ),
                }
            )
    return warnings


def collect_marketplace_issues(env: Mapping[str, str | None]) -> list[str]:
    """Report incomplete optional integrations during explicit credential checks."""
    return [str(item["message"]) for item in collect_marketplace_warnings(env)]


def is_strict_environment(env: Mapping[str, str | None]) -> bool:
    """Stage and prod must not start with blank secrets for shared infrastructure."""
    return _normalized(env.get("APP_ENV")).casefold() in STRICT_ENVIRONMENTS


def _collect_shared_secret_issues(env: Mapping[str, str | None]) -> list[str]:
    if not is_strict_environment(env):
        return []
    issues: list[str] = []
    if is_placeholder(env.get("REDIS_PASSWORD")):
        issues.append("REDIS_PASSWORD must be set to a strong value in stage/prod")
    if is_placeholder(env.get("WEBHOOK_SECRET_KEY")):
        issues.append("WEBHOOK_SECRET_KEY must be set to a strong value in stage/prod")
    if _normalized(env.get("PUBLIC_READ_API")).casefold() in {"1", "true", "yes", "on"}:
        issues.append("PUBLIC_READ_API must be disabled in stage/prod")
    if _normalized(env.get("WEBHOOK_ALLOW_PRIVATE_TARGETS")).casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        issues.append("WEBHOOK_ALLOW_PRIVATE_TARGETS must be disabled in stage/prod")
    return issues


def _collect_clickhouse_runtime_issues(env: Mapping[str, str | None]) -> list[str]:
    issues: list[str] = []

    ch_user = _normalized(env.get("CH_USER"))
    if is_placeholder(ch_user):
        issues.append("CH_USER is required and cannot be blank or a placeholder")
    elif ch_user.casefold() in INSECURE_CLICKHOUSE_USERS:
        issues.append("CH_USER must be a dedicated application user, not 'default' or 'admin'")

    if is_placeholder(env.get("CH_PASSWORD")):
        issues.append("CH_PASSWORD must be set to a strong non-placeholder value")

    ch_ro_user = _normalized(env.get("CH_RO_USER"))
    ch_ro_password = _normalized(env.get("CH_RO_PASSWORD"))
    if ch_ro_user or ch_ro_password:
        if is_placeholder(ch_ro_user):
            issues.append(
                "CH_RO_USER must be set when a read-only ClickHouse password is configured"
            )
        if is_placeholder(ch_ro_password):
            issues.append("CH_RO_PASSWORD must be set to a strong non-placeholder value")

    return issues


def collect_backend_startup_issues(env: Mapping[str, str | None]) -> list[str]:
    issues = _collect_clickhouse_runtime_issues(env)
    issues.extend(_collect_shared_secret_issues(env))

    if is_placeholder(env.get("ADMIN_API_KEY")):
        issues.append("ADMIN_API_KEY must be set to a strong non-placeholder value")

    return issues


def collect_worker_startup_issues(env: Mapping[str, str | None]) -> list[str]:
    issues = _collect_clickhouse_runtime_issues(env)
    issues.extend(_collect_shared_secret_issues(env))

    if (env.get("YM_STOCK_MODE") or "grouped") not in {"grouped", "partner"}:
        issues.append("YM_STOCK_MODE must be grouped or partner")

    return issues


def collect_bootstrap_issues(env: Mapping[str, str | None]) -> list[str]:
    issues = _collect_clickhouse_runtime_issues(env)
    bootstrap_user = _normalized(env.get("BOOTSTRAP_CH_ADMIN_USER"))
    if is_placeholder(bootstrap_user):
        issues.append("BOOTSTRAP_CH_ADMIN_USER must be set before bootstrap")
    elif bootstrap_user.casefold() in INSECURE_CLICKHOUSE_USERS:
        issues.append(
            "BOOTSTRAP_CH_ADMIN_USER must be a dedicated bootstrap user, not 'default' or 'admin'"
        )

    if is_placeholder(env.get("BOOTSTRAP_CH_ADMIN_PASSWORD")):
        issues.append("BOOTSTRAP_CH_ADMIN_PASSWORD must be set before bootstrap")

    if is_placeholder(env.get("ADMIN_API_KEY")):
        issues.append("ADMIN_API_KEY must be set before bootstrap")

    if is_placeholder(env.get("REDIS_PASSWORD")):
        issues.append("REDIS_PASSWORD must be set before bootstrap")

    issues.extend(_collect_shared_secret_issues(env))
    if (env.get("YM_STOCK_MODE") or "grouped") not in {"grouped", "partner"}:
        issues.append("YM_STOCK_MODE must be grouped or partner")

    return issues


def raise_for_issues(context: str, issues: Sequence[str]) -> None:
    if not issues:
        return

    details = "\n".join(f"- {issue}" for issue in issues)
    raise InvalidConfigurationError(f"Unsafe {context} configuration:\n{details}")
