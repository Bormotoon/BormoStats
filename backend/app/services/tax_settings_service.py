"""Unified per-account and organization-level tax settings service."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from app.models.tax_settings import TaxSettingItem, TaxSettingsResponse, TaxSettingUpsert
from app.services.tenancy import list_organization_accounts

from common.pnl_tax import (
    VALID_TAX_REGIMES,
    VALID_VAT_MODES,
    TaxProfile,
    env_tax_profile,
)

LOGGER = structlog.get_logger(__name__)

REGIME_CATALOG: list[dict[str, object]] = [
    {
        "id": "none",
        "label": "Без налога",
        "default_rate_pct": 0.0,
        "preset_rates": [0.0],
        "supports_vat": False,
        "supports_min_tax": False,
        "description": "Прибыль рассчитывается до налогообложения.",
    },
    {
        "id": "usn_income",
        "label": "УСН «Доходы»",
        "default_rate_pct": 6.0,
        "preset_rates": [1.0, 4.0, 6.0, 8.0],
        "supports_vat": True,
        "supports_min_tax": False,
        "description": (
            "Налог с базы реализации (за вычетом возвратов). "
            "При необходимости можно добавить НДС 5%, 7%, 10%, 20% или 22%."
        ),
    },
    {
        "id": "usn_income_expense",
        "label": "УСН «Доходы - Расходы»",
        "default_rate_pct": 15.0,
        "preset_rates": [5.0, 7.0, 10.0, 15.0],
        "supports_vat": True,
        "supports_min_tax": True,
        "description": (
            "Налог с прибыли до налогообложения, но не меньше минимального налога "
            "(обычно 1% от доходов). При необходимости можно добавить НДС."
        ),
    },
    {
        "id": "osno",
        "label": "ОСНО (налог на прибыль + НДС)",
        "default_rate_pct": 20.0,
        "preset_rates": [20.0, 25.0],
        "supports_vat": True,
        "supports_min_tax": False,
        "description": (
            "Налог на прибыль (20% / 25%) с прибыли до налогообложения "
            "плюс НДС с базы реализации."
        ),
    },
]

_UPSERT_SQL = (
    "INSERT INTO dim_tax_settings ("
    "organization_id, marketplace, account_id, tax_regime, tax_rate_pct,"
    " vat_enabled, vat_rate_pct, vat_mode, min_tax_rate_pct, enabled,"
    " updated_by, updated_at, is_deleted"
    ") VALUES ("
    "{oid:String}, {mp:String}, {aid:String}, {regime:String}, {rate:Float64},"
    " {vat_enabled:UInt8}, {vat_rate:Float64}, {vat_mode:String},"
    " {min_tax_rate:Float64}, {enabled:UInt8}, {updated_by:String},"
    " {updated_at:DateTime}, {is_deleted:UInt8}"
    ")"
)


def _row_to_profile(row: dict[str, Any], source: str) -> TaxProfile:
    regime = str(row.get("tax_regime") or "none").strip().lower()
    if regime not in VALID_TAX_REGIMES:
        regime = "none"
    enabled = bool(int(row.get("enabled") or 0)) and regime != "none"
    vat_mode = str(row.get("vat_mode") or "included").strip().lower()
    if vat_mode not in VALID_VAT_MODES:
        vat_mode = "included"
    vat_enabled = bool(int(row.get("vat_enabled") or 0)) and enabled
    rate = Decimal(str(row.get("tax_rate_pct") or 0))
    vat_rate = Decimal(str(row.get("vat_rate_pct") or 0)) if vat_enabled else Decimal("0")
    raw_min = row.get("min_tax_rate_pct")
    min_rate = Decimal(str(raw_min if raw_min is not None else 1))
    return TaxProfile(
        enabled=enabled,
        regime=regime if enabled else "none",
        tax_rate_pct=rate if enabled else Decimal("0"),
        vat_enabled=vat_enabled,
        vat_rate_pct=vat_rate,
        vat_mode=vat_mode,
        min_tax_rate_pct=min_rate,
        source=source,
    )


class TaxSettingsService:
    """Loads, resolves, and persists per-account tax profiles in ClickHouse."""

    def __init__(self, ch: Any, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id
        self._rows_cache: dict[tuple[str, str], dict[str, Any]] | None = None

    def _load_db_rows(self) -> dict[tuple[str, str], dict[str, Any]]:
        if self._rows_cache is not None:
            return self._rows_cache
        loaded: dict[tuple[str, str], dict[str, Any]] = {}
        try:
            res = self._ch.query(
                "SELECT marketplace, account_id, tax_regime, tax_rate_pct,"
                " vat_enabled, vat_rate_pct, vat_mode, min_tax_rate_pct,"
                " enabled, updated_by, updated_at, is_deleted"
                " FROM dim_tax_settings FINAL"
                " WHERE organization_id = {oid:String} AND is_deleted = 0",
                parameters={"oid": self._org},
            )
            for r in res.named_results():
                mp = str(r.get("marketplace") or "").strip().lower()
                aid = str(r.get("account_id") or "").strip()
                loaded[(mp, aid)] = dict(r)
        except Exception:
            # Backward compatibility: migration 0080 not yet applied or unit-test mock DB.
            LOGGER.debug("dim_tax_settings_unavailable", organization_id=self._org)
        self._rows_cache = loaded
        return loaded

    def resolve_for_account(self, marketplace: str, account_id: str) -> TaxProfile:
        mp = marketplace.strip().lower()
        aid = account_id.strip()
        rows = self._load_db_rows()
        if (mp, aid) in rows:
            return _row_to_profile(rows[(mp, aid)], source="account")
        if (mp, "") in rows:
            return _row_to_profile(rows[(mp, "")], source="marketplace")
        if ("", "") in rows:
            return _row_to_profile(rows[("", "")], source="organization")
        return env_tax_profile(self._org, mp, aid)

    def resolve_many(
        self, accounts: list[tuple[str, str]]
    ) -> dict[tuple[str, str], TaxProfile]:
        return {(mp, aid): self.resolve_for_account(mp, aid) for mp, aid in accounts}

    def list_settings(self) -> TaxSettingsResponse:
        rows = self._load_db_rows()
        org_row = rows.get(("", ""))
        if org_row is not None:
            default_profile = _row_to_profile(org_row, source="organization")
            default_item = TaxSettingItem(
                organization_id=self._org,
                marketplace="",
                account_id="",
                account_name="По умолчанию для организации",
                enabled=default_profile.is_active,
                tax_regime=default_profile.regime,  # type: ignore[arg-type]
                tax_rate_pct=float(default_profile.tax_rate_pct),
                vat_enabled=default_profile.vat_enabled,
                vat_rate_pct=float(default_profile.vat_rate_pct),
                vat_mode=default_profile.vat_mode,  # type: ignore[arg-type]
                min_tax_rate_pct=float(default_profile.min_tax_rate_pct),
                source="organization",
                summary_label=default_profile.summary_label(),
                updated_by=str(org_row.get("updated_by") or ""),
                updated_at=org_row.get("updated_at"),
            )
        else:
            default_item = TaxSettingItem(
                organization_id=self._org,
                marketplace="",
                account_id="",
                account_name="По умолчанию для организации",
                enabled=False,
                tax_regime="none",
                tax_rate_pct=0.0,
                vat_enabled=False,
                vat_rate_pct=0.0,
                vat_mode="included",
                min_tax_rate_pct=1.0,
                source="disabled",
                summary_label="Не задано (используются настройки кабинетов / ENV)",
            )

        org_accounts = list_organization_accounts(self._ch, self._org)
        items: list[TaxSettingItem] = []
        seen: set[tuple[str, str]] = set()
        for acc in org_accounts:
            mp = str(acc.get("marketplace") or "").strip().lower()
            aid = str(acc.get("account_id") or "").strip()
            if not mp or not aid:
                continue
            seen.add((mp, aid))
            profile = self.resolve_for_account(mp, aid)
            raw_row = rows.get((mp, aid)) or rows.get((mp, "")) or org_row
            items.append(
                TaxSettingItem(
                    organization_id=self._org,
                    marketplace=mp,
                    account_id=aid,
                    account_name=str(acc.get("name") or aid),
                    enabled=profile.is_active,
                    tax_regime=profile.regime,  # type: ignore[arg-type]
                    tax_rate_pct=float(profile.tax_rate_pct),
                    vat_enabled=profile.vat_enabled,
                    vat_rate_pct=float(profile.vat_rate_pct),
                    vat_mode=profile.vat_mode,  # type: ignore[arg-type]
                    min_tax_rate_pct=float(profile.min_tax_rate_pct),
                    source=profile.source,  # type: ignore[arg-type]
                    summary_label=profile.summary_label(),
                    updated_by=str(raw_row.get("updated_by") or "") if raw_row else "",
                    updated_at=raw_row.get("updated_at") if raw_row else None,
                )
            )

        # Also surface any explicit DB rows whose account is no longer listed
        for (mp, aid), raw_row in sorted(rows.items()):
            if not mp or not aid or (mp, aid) in seen:
                continue
            profile = _row_to_profile(raw_row, source="account")
            items.append(
                TaxSettingItem(
                    organization_id=self._org,
                    marketplace=mp,
                    account_id=aid,
                    account_name=aid,
                    enabled=profile.is_active,
                    tax_regime=profile.regime,  # type: ignore[arg-type]
                    tax_rate_pct=float(profile.tax_rate_pct),
                    vat_enabled=profile.vat_enabled,
                    vat_rate_pct=float(profile.vat_rate_pct),
                    vat_mode=profile.vat_mode,  # type: ignore[arg-type]
                    min_tax_rate_pct=float(profile.min_tax_rate_pct),
                    source="account",
                    summary_label=profile.summary_label(),
                    updated_by=str(raw_row.get("updated_by") or ""),
                    updated_at=raw_row.get("updated_at"),
                )
            )

        return TaxSettingsResponse(
            organization_id=self._org,
            default_setting=default_item,
            accounts=items,
            regimes=REGIME_CATALOG,
        )

    def upsert(self, body: TaxSettingUpsert, updated_by: str = "") -> TaxSettingItem:
        now = datetime.now(UTC).replace(tzinfo=None)
        mp = body.marketplace.strip().lower()
        aid = body.account_id.strip()
        self._ch.command(
            _UPSERT_SQL,
            parameters={
                "oid": self._org,
                "mp": mp,
                "aid": aid,
                "regime": body.tax_regime,
                "rate": float(body.tax_rate_pct),
                "vat_enabled": 1 if body.vat_enabled else 0,
                "vat_rate": float(body.vat_rate_pct) if body.vat_enabled else 0.0,
                "vat_mode": body.vat_mode,
                "min_tax_rate": float(body.min_tax_rate_pct),
                "enabled": 1 if body.enabled else 0,
                "updated_by": updated_by,
                "updated_at": now,
                "is_deleted": 0,
            },
        )
        self._rows_cache = None
        source = "account" if (mp and aid) else ("marketplace" if mp else "organization")
        profile = TaxProfile(
            enabled=body.enabled,
            regime=body.tax_regime,
            tax_rate_pct=Decimal(str(body.tax_rate_pct)),
            vat_enabled=body.vat_enabled,
            vat_rate_pct=Decimal(str(body.vat_rate_pct)) if body.vat_enabled else Decimal("0"),
            vat_mode=body.vat_mode,
            min_tax_rate_pct=Decimal(str(body.min_tax_rate_pct)),
            source=source,
        )
        return TaxSettingItem(
            organization_id=self._org,
            marketplace=mp,
            account_id=aid,
            account_name=aid or "По умолчанию для организации",
            enabled=profile.is_active,
            tax_regime=profile.regime,  # type: ignore[arg-type]
            tax_rate_pct=float(profile.tax_rate_pct),
            vat_enabled=profile.vat_enabled,
            vat_rate_pct=float(profile.vat_rate_pct),
            vat_mode=profile.vat_mode,  # type: ignore[arg-type]
            min_tax_rate_pct=float(profile.min_tax_rate_pct),
            source=source,  # type: ignore[arg-type]
            summary_label=profile.summary_label(),
            updated_by=updated_by,
            updated_at=now,
        )

    def reset_account(self, marketplace: str, account_id: str, updated_by: str = "") -> bool:
        now = datetime.now(UTC).replace(tzinfo=None)
        mp = marketplace.strip().lower()
        aid = account_id.strip()
        self._ch.command(
            _UPSERT_SQL,
            parameters={
                "oid": self._org,
                "mp": mp,
                "aid": aid,
                "regime": "none",
                "rate": 0.0,
                "vat_enabled": 0,
                "vat_rate": 0.0,
                "vat_mode": "included",
                "min_tax_rate": 1.0,
                "enabled": 0,
                "updated_by": updated_by,
                "updated_at": now,
                "is_deleted": 1,
            },
        )
        self._rows_cache = None
        return True
