"""Integrations: marketplace stock push and webhook subscriptions (per organization)."""

from __future__ import annotations

import secrets
import uuid
from collections import defaultdict
from typing import Any

import structlog
from app.core.config import Settings
from app.db.ch import insert_values_sql, utc_now
from app.models.integrations import (
    StockUpdateItem,
    StockUpdateResult,
    WebhookLog,
    WebhookSubscription,
    WebhookSubscriptionCreate,
    WebhookSubscriptionUpdate,
    WebhookSubscriptionWithSecret,
)
from app.services.marketplace_credentials import connections, scoped_settings
from app.services.task_queue import send_task
from clickhouse_connect.driver import Client

from collectors.marketplace_actions import OzonActionsClient, WbActionsClient, YmActionsClient
from common.secret_box import encrypt_secret
from common.url_safety import validate_outbound_url
from common.webhooks import EVENT_TYPES, WILDCARD_EVENT

LOGGER = structlog.get_logger(__name__)

DISPATCH_TASK = "tasks.webhooks.dispatch_event"
DELIVER_TASK = "tasks.webhooks.deliver_to_subscription"

_SUB_COLUMNS: tuple[tuple[str, str], ...] = (
    ("subscription_id", "String"),
    ("organization_id", "String"),
    ("name", "String"),
    ("endpoint_url", "String"),
    ("secret", "String"),
    ("events", "Array(String)"),
    ("is_active", "UInt8"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_SUB_COLS = ", ".join(name for name, _ in _SUB_COLUMNS)
_SUB_INSERT = insert_values_sql("webhook_subscriptions", _SUB_COLUMNS)
_LOG_COLS = (
    "log_id, organization_id, subscription_id, event_id, event_type, attempt, status,"
    " request_body, response_body, response_status, success, duration_ms, next_retry_at,"
    " created_at"
)


class InvalidSubscriptionError(ValueError):
    """Raised for unsupported events or unsafe endpoint URLs."""


class IntegrationsService:
    def __init__(self, ch: Client, settings: Settings, organization_id: str) -> None:
        self._ch = ch
        self._settings = settings
        self._org = organization_id

    # -- Stock Update ------------------------------------------------------------

    def push_stock(
        self,
        items: list[StockUpdateItem],
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> list[StockUpdateResult]:
        from app.services.bridge_service import BridgeService, _parse_sync_options

        bridge = BridgeService(self._ch, self._settings, self._org)
        conn = bridge.get_connection()
        if conn and conn.get("status") == "active":
            opts = _parse_sync_options(conn.get("sync_options_json"))
            if opts.delegate_fbs_stocks:
                targets = [
                    mp for mp in ("wb", "ozon", "ym") if marketplace is None or marketplace == mp
                ]
                try:
                    bridge.delegate_fbs_stock_to_sklad(
                        [item.model_dump() for item in items],
                        marketplace=marketplace,
                        account_id=account_id,
                    )
                    delegated_results = [
                        StockUpdateResult(marketplace=mp, success=True) for mp in targets
                    ]
                except Exception as exc:
                    LOGGER.warning("bridge_fbs_delegation_failed", error=str(exc))
                    delegated_results = [
                        StockUpdateResult(marketplace=mp, success=False, errors=[str(exc)])
                        for mp in targets
                    ]
                self.emit_event(
                    "stock.update.completed",
                    {
                        "items": len(items),
                        "delegated_to": "bormosklad",
                        "results": [result.model_dump() for result in delegated_results],
                    },
                )
                return delegated_results

        cfg, snapshots = scoped_settings(self._ch, self._settings, self._org)
        # Keep the original cached settings untouched; this service is per request.
        resolved = IntegrationsService(self._ch, cfg, self._org)
        results: list[StockUpdateResult] = []
        if not cfg.marketplace_actions_enabled:
            return [
                StockUpdateResult(
                    marketplace=mp, success=False, errors=["Marketplace actions are disabled"]
                )
                for mp in ("wb", "ozon", "ym")
                if marketplace is None or marketplace == mp
            ]
        if marketplace is None or marketplace == "wb":
            results.append(resolved._push_wb_stock(items, account_id=account_id))
        if marketplace is None or marketplace == "ozon":
            results.append(resolved._push_ozon_stock(items, account_id=account_id))
        if marketplace is None or marketplace == "ym":
            results.append(
                resolved._push_ym_stock(items, account_id=account_id, ym_conn=snapshots.get("ym"))
            )
        self.emit_event(
            "stock.update.completed",
            {
                "items": len(items),
                "results": [result.model_dump() for result in results],
            },
        )
        return results

    def _push_wb_stock(
        self, items: list[StockUpdateItem], account_id: str | None = None
    ) -> StockUpdateResult:
        token = self._settings.wb_marketplace_token
        if not token:
            return StockUpdateResult(
                marketplace="wb", success=False, errors=["WB_TOKEN_MARKETPLACE not configured"]
            )
        resolved_aid = account_id or getattr(self._settings, "wb_account_id", "") or "default"
        accounts = self._ch.query(
            "SELECT count() FROM dim_account FINAL WHERE marketplace = 'wb' "
            "AND account_id = {aid:String} AND organization_id = {oid:String}",
            parameters={"aid": resolved_aid, "oid": self._org},
        )
        if not accounts.result_rows or not accounts.result_rows[0][0]:
            return StockUpdateResult(
                marketplace="wb",
                success=False,
                errors=["Wildberries account is not available to this organization"],
            )

        wh_rows = self._ch.query(
            "SELECT warehouse_id, is_deleting FROM raw_wb_warehouses FINAL "
            "WHERE account_id = {aid:String}",
            parameters={"aid": resolved_aid},
        ).result_rows
        if not wh_rows:
            return StockUpdateResult(
                marketplace="wb",
                success=False,
                errors=[
                    "Склады продавца WB не синхронизированы; "
                    "сначала выполните синхронизацию остатков WB"
                ],
            )
        owned_wb_warehouses = {int(row[0]): int(row[1] or 0) for row in wh_rows}

        by_warehouse: dict[int, list[tuple[int, int]]] = defaultdict(list)
        errors: list[str] = []
        for item in items:
            if item.warehouse_id is None:
                errors.append(f"{item.sku}: warehouse_id is required for WB")
            elif item.warehouse_id <= 0:
                errors.append(
                    "Остатки FBW управляются складами Wildberries; "
                    "выберите склад продавца (FBS/DBS)"
                )
            elif item.warehouse_id not in owned_wb_warehouses:
                errors.append(
                    f"Склад WB {item.warehouse_id} не принадлежит вашему кабинету "
                    "(или является складом FBW)"
                )
            elif owned_wb_warehouses[item.warehouse_id]:
                errors.append(f"Склад WB {item.warehouse_id} находится в процессе удаления")
            elif not item.sku.isdigit():
                errors.append(f"{item.sku}: WB expects the numeric size id (chrtId) as sku")
            else:
                by_warehouse[item.warehouse_id].append((int(item.sku), item.stock))
        if errors or not by_warehouse:
            return StockUpdateResult(marketplace="wb", success=False, errors=errors)
        with WbActionsClient(marketplace_token=token) as client:
            for warehouse_id, amounts in by_warehouse.items():
                result = client.set_stocks(warehouse_id, amounts)
                if not result.ok:
                    LOGGER.warning(
                        "wb_stock_push_failed", status=result.status_code, body=result.body
                    )
                    errors.append(
                        f"warehouse {warehouse_id}: HTTP {result.status_code} {result.body}"
                    )
        return StockUpdateResult(marketplace="wb", success=not errors, errors=errors)

    def _push_ozon_stock(
        self, items: list[StockUpdateItem], account_id: str | None = None
    ) -> StockUpdateResult:
        client_id = self._settings.ozon_client_id
        api_key = self._settings.ozon_api_key
        if not client_id or not api_key:
            return StockUpdateResult(
                marketplace="ozon",
                success=False,
                errors=["OZON_CLIENT_ID or OZON_API_KEY not configured"],
            )
        resolved_aid = account_id or getattr(self._settings, "ozon_account_id", "") or "default"
        accounts = self._ch.query(
            "SELECT count() FROM dim_account FINAL WHERE marketplace = 'ozon' "
            "AND account_id = {aid:String} AND organization_id = {oid:String}",
            parameters={"aid": resolved_aid, "oid": self._org},
        )
        if not accounts.result_rows or not accounts.result_rows[0][0]:
            return StockUpdateResult(
                marketplace="ozon",
                success=False,
                errors=["Ozon account is not available to this organization"],
            )

        wh_rows = self._ch.query(
            "SELECT warehouse_id, status FROM raw_ozon_warehouses FINAL "
            "WHERE account_id = {aid:String}",
            parameters={"aid": resolved_aid},
        ).result_rows
        if not wh_rows:
            return StockUpdateResult(
                marketplace="ozon",
                success=False,
                errors=[
                    "Склады продавца Ozon не синхронизированы; "
                    "сначала выполните синхронизацию остатков Ozon"
                ],
            )
        owned_ozon_warehouses = {int(row[0]): str(row[1] or "").lower() for row in wh_rows}

        stocks: list[tuple[str, int, int]] = []
        errors: list[str] = []
        for item in items:
            if item.warehouse_id is None:
                errors.append("No items with warehouse_id — required for Ozon stock update")
            elif item.warehouse_id <= 0:
                errors.append(
                    "Остатки FBO управляются складами Ozon; выберите склад продавца FBS/rFBS"
                )
            elif item.warehouse_id not in owned_ozon_warehouses:
                fbo_hits = 0
                try:
                    fbo_res = self._ch.query(
                        "SELECT count() FROM raw_ozon_stocks FINAL "
                        "WHERE account_id = {aid:String} AND warehouse_id = {wid:Int64} "
                        "AND fulfillment_model = 'FBO'",
                        parameters={"aid": resolved_aid, "wid": item.warehouse_id},
                    )
                    fbo_hits = int(fbo_res.result_rows[0][0]) if fbo_res.result_rows else 0
                except Exception:
                    fbo_hits = 0
                if fbo_hits > 0:
                    errors.append(
                        "Остатки FBO управляются складами Ozon; выберите склад продавца FBS/rFBS"
                    )
                else:
                    errors.append(f"Склад Ozon {item.warehouse_id} не принадлежит вашему кабинету")
            elif owned_ozon_warehouses[item.warehouse_id] in ("disabled", "archived"):
                errors.append(
                    f"Склад Ozon {item.warehouse_id} отключён "
                    f"({owned_ozon_warehouses[item.warehouse_id]})"
                )
            else:
                stocks.append((item.sku, item.stock, item.warehouse_id))

        if errors or not stocks:
            return StockUpdateResult(marketplace="ozon", success=False, errors=errors)
        with OzonActionsClient(client_id=client_id, api_key=api_key) as client:
            result = client.set_stocks(stocks)
        if not result.ok:
            LOGGER.warning("ozon_stock_push_failed", status=result.status_code, body=result.body)
            return StockUpdateResult(
                marketplace="ozon",
                success=False,
                errors=[f"HTTP {result.status_code} {result.body}"],
            )
        return StockUpdateResult(marketplace="ozon", success=True)

    def _push_ym_stock(
        self,
        items: list[StockUpdateItem],
        account_id: str | None = None,
        ym_conn: Any = None,
    ) -> StockUpdateResult:
        settings = self._settings
        if not settings.marketplace_actions_enabled:
            return StockUpdateResult(
                marketplace="ym",
                success=False,
                errors=["Отправка на маркетплейсы отключена на сервере"],
            )
        if ym_conn is None:
            try:
                ym_conn = connections(self._ch, settings).get("ym")
            except Exception:
                ym_conn = None

        if (
            not settings.ym_api_key
            or not settings.ym_business_id
            or not (settings.ym_campaign_id or (ym_conn is not None and ym_conn.campaign_ids))
        ):
            return StockUpdateResult(
                marketplace="ym",
                success=False,
                errors=["YM_API_KEY or YM_CAMPAIGN_ID not configured"],
            )

        conn_accounts = (
            list(ym_conn.account_ids) if ym_conn is not None and ym_conn.account_ids else []
        )
        if not conn_accounts:
            fallback_aid = settings.ym_account_id or settings.ym_campaign_id or "default"
            conn_accounts = [fallback_aid]

        placement_by_aid: dict[str, str] = {}
        try:
            for aid, ctype in self._ch.query(
                "SELECT account_id, campaign_type FROM raw_ym_campaigns FINAL"
                " WHERE account_id IN {aids:Array(String)}",
                parameters={"aids": conn_accounts},
            ).result_rows:
                if aid and ctype:
                    placement_by_aid[str(aid)] = str(ctype).upper()
        except Exception:
            pass

        if account_id:
            if ym_conn is not None and not ym_conn.permits(account_id, self._org):
                return StockUpdateResult(
                    marketplace="ym",
                    success=False,
                    errors=["Yandex account is not available to this organization"],
                )
            resolved_aid = account_id
        elif len(conn_accounts) == 1:
            resolved_aid = conn_accounts[0]
        else:
            non_fby = [
                aid for aid in conn_accounts if placement_by_aid.get(aid, "").upper() != "FBY"
            ]
            if len(non_fby) == 1:
                resolved_aid = non_fby[0]
            else:
                return StockUpdateResult(
                    marketplace="ym",
                    success=False,
                    errors=[
                        "Подключено несколько кампаний Яндекс Маркета; выберите конкретный "
                        "магазин (account_id) для обновления остатков"
                    ],
                )

        if placement_by_aid.get(resolved_aid, "").upper() == "FBY":
            return StockUpdateResult(
                marketplace="ym",
                success=False,
                errors=[
                    "Остатки FBY управляются складами Яндекс Маркета; выберите "
                    "кампанию FBS/DBS/Express"
                ],
            )

        accounts = self._ch.query(
            "SELECT count() FROM dim_account FINAL WHERE marketplace = 'ym' "
            "AND account_id = {aid:String} AND organization_id = {oid:String}",
            parameters={"aid": resolved_aid, "oid": self._org},
        )
        if not accounts.result_rows or not accounts.result_rows[0][0]:
            return StockUpdateResult(
                marketplace="ym",
                success=False,
                errors=["Yandex account is not available to this organization"],
            )

        target_cid = settings.ym_campaign_id
        if ym_conn is not None and ym_conn.campaign_ids:
            try:
                target_cid = ym_conn.campaign_id_for(resolved_aid)
            except KeyError:
                return StockUpdateResult(
                    marketplace="ym",
                    success=False,
                    errors=["Yandex account is not available to this organization"],
                )

        errors: list[str] = []
        stock_mode = getattr(settings, "ym_stock_mode", "grouped")
        if stock_mode == "partner":
            warehouses = self._ch.query(
                "SELECT DISTINCT warehouse_id FROM raw_ym_stocks FINAL"
                " WHERE account_id = {aid:String}",
                parameters={"aid": resolved_aid},
            ).result_rows
            owned_warehouse_ids = {int(row[0]) for row in warehouses}
            by_warehouse: dict[int, list[tuple[str, int]]] = defaultdict(list)
            for item in items:
                if item.warehouse_id is None:
                    errors.append(f"{item.sku}: warehouse_id is required for Yandex Market")
                elif item.warehouse_id not in owned_warehouse_ids:
                    errors.append(f"{item.sku}: warehouse does not belong to configured campaign")
                else:
                    by_warehouse[item.warehouse_id].append((item.sku, item.stock))
            if errors:
                return StockUpdateResult(marketplace="ym", success=False, errors=errors)
            if not by_warehouse:
                return StockUpdateResult(marketplace="ym", success=False, errors=errors)
            with YmActionsClient(
                api_key=settings.ym_api_key,
                business_id=settings.ym_business_id,
                campaign_id=target_cid,
                stock_mode=stock_mode,
            ) as client:
                for warehouse_id, stocks in by_warehouse.items():
                    result = client.set_stocks(warehouse_id, stocks)
                    if not result.ok:
                        errors.append(
                            f"warehouse {warehouse_id}: HTTP {result.status_code} {result.body}"
                        )
            return StockUpdateResult(marketplace="ym", success=not errors, errors=errors)
        else:
            duplicate_skus = sorted(
                {item.sku for item in items if sum(other.sku == item.sku for other in items) > 1}
            )
            if duplicate_skus:
                return StockUpdateResult(
                    marketplace="ym",
                    success=False,
                    errors=[
                        f"Duplicate SKU in grouped stock request: {sku}" for sku in duplicate_skus
                    ],
                )
            if any(item.warehouse_id is not None for item in items):
                return StockUpdateResult(
                    marketplace="ym",
                    success=False,
                    errors=[
                        "Grouped YM destination is campaign-wide; warehouse_id is not accepted"
                    ],
                )
            stocks_all = [(item.sku, item.stock) for item in items]
            if not stocks_all:
                return StockUpdateResult(
                    marketplace="ym", success=False, errors=["No items to update"]
                )
            with YmActionsClient(
                api_key=settings.ym_api_key,
                business_id=settings.ym_business_id,
                campaign_id=target_cid,
                stock_mode=stock_mode,
            ) as client:
                result = client.set_stocks(0, stocks_all)
                if not result.ok:
                    errors.append(f"HTTP {result.status_code} {result.body}")
            return StockUpdateResult(marketplace="ym", success=not errors, errors=errors)

    # -- Webhook Subscriptions ---------------------------------------------------

    def _validate(self, endpoint_url: str | None, events: list[str] | None) -> None:
        if events is not None:
            unknown = sorted(set(events) - EVENT_TYPES - {WILDCARD_EVENT})
            if unknown:
                raise InvalidSubscriptionError(f"unsupported events: {', '.join(unknown)}")
        if endpoint_url is not None:
            try:
                validate_outbound_url(
                    endpoint_url, allow_private=self._settings.webhook_allow_private_targets
                )
            except ValueError as exc:
                raise InvalidSubscriptionError(f"endpoint_url rejected: {exc}") from exc

    def list_subscriptions(self) -> list[WebhookSubscription]:
        rows = self._ch.query(
            f"SELECT {_SUB_COLS} FROM webhook_subscriptions FINAL"
            " WHERE organization_id = {oid:String} ORDER BY created_at DESC",
            parameters={"oid": self._org},
        )
        return [_row_to_sub(r)[0] for r in rows.named_results()]

    def _get(self, subscription_id: str) -> tuple[WebhookSubscription, str] | None:
        rows = self._ch.query(
            f"SELECT {_SUB_COLS} FROM webhook_subscriptions FINAL"
            " WHERE organization_id = {oid:String} AND subscription_id = {sid:String} LIMIT 1",
            parameters={"oid": self._org, "sid": subscription_id},
        )
        for r in rows.named_results():
            return _row_to_sub(r)
        return None

    def get_subscription(self, subscription_id: str) -> WebhookSubscription | None:
        found = self._get(subscription_id)
        return found[0] if found else None

    def create_subscription(self, data: WebhookSubscriptionCreate) -> WebhookSubscriptionWithSecret:
        self._validate(data.endpoint_url, data.events)
        now = utc_now()
        secret = secrets.token_urlsafe(32)
        sub = WebhookSubscription(
            subscription_id=str(uuid.uuid4()),
            organization_id=self._org,
            name=data.name,
            endpoint_url=data.endpoint_url.strip(),
            events=sorted(set(data.events)),
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        self._write(sub, encrypt_secret(secret, self._settings.webhook_secret_key))
        return WebhookSubscriptionWithSecret(**sub.model_dump(), secret=secret)

    def update_subscription(
        self, subscription_id: str, data: WebhookSubscriptionUpdate
    ) -> WebhookSubscription | None:
        found = self._get(subscription_id)
        if found is None:
            return None
        self._validate(data.endpoint_url, data.events)
        existing, encrypted_secret = found
        changes = data.model_dump(exclude_none=True)
        if "events" in changes:
            changes["events"] = sorted(set(changes["events"]))
        sub = existing.model_copy(update={**changes, "updated_at": utc_now()})
        self._write(sub, encrypted_secret)
        return sub

    def rotate_secret(self, subscription_id: str) -> WebhookSubscriptionWithSecret | None:
        found = self._get(subscription_id)
        if found is None:
            return None
        secret = secrets.token_urlsafe(32)
        sub = found[0].model_copy(update={"updated_at": utc_now()})
        self._write(sub, encrypt_secret(secret, self._settings.webhook_secret_key))
        return WebhookSubscriptionWithSecret(**sub.model_dump(), secret=secret)

    def delete_subscription(self, subscription_id: str) -> bool:
        if self._get(subscription_id) is None:
            return False
        self._ch.command(
            "ALTER TABLE webhook_subscriptions DELETE"
            " WHERE organization_id = {oid:String} AND subscription_id = {sid:String}",
            parameters={"oid": self._org, "sid": subscription_id},
        )
        return True

    def send_test(self, subscription_id: str) -> str | None:
        if self._get(subscription_id) is None:
            return None
        event_id = str(uuid.uuid4())
        send_task(
            self._settings,
            DELIVER_TASK,
            kwargs={
                "organization_id": self._org,
                "subscription_id": subscription_id,
                "event_id": event_id,
                "event_type": "webhook.test",
                "payload": {"message": "BormoStats webhook test delivery"},
            },
        )
        return event_id

    def emit_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Queue fan-out of an event to the organization's subscribers (best effort)."""
        try:
            send_task(
                self._settings,
                DISPATCH_TASK,
                kwargs={
                    "organization_id": self._org,
                    "event_type": event_type,
                    "payload": payload,
                    "event_id": str(uuid.uuid4()),
                },
            )
        except Exception as exc:
            LOGGER.warning("webhook_event_enqueue_failed", event_type=event_type, error=str(exc))

    # -- Webhook Logs ------------------------------------------------------------

    def list_logs(self, limit: int = 200) -> list[WebhookLog]:
        rows = self._ch.query(
            f"SELECT {_LOG_COLS} FROM webhook_logs"
            " WHERE organization_id = {oid:String}"
            " ORDER BY created_at DESC LIMIT {lim:UInt32}",
            parameters={"oid": self._org, "lim": limit},
        )
        return [WebhookLog(**{**r, "success": bool(r["success"])}) for r in rows.named_results()]

    def _write(self, sub: WebhookSubscription, encrypted_secret: str) -> None:
        self._ch.command(
            _SUB_INSERT,
            parameters={
                "subscription_id": sub.subscription_id,
                "organization_id": sub.organization_id,
                "name": sub.name,
                "endpoint_url": sub.endpoint_url,
                "secret": encrypted_secret,
                "events": sub.events,
                "is_active": 1 if sub.is_active else 0,
                "created_at": sub.created_at or utc_now(),
                "updated_at": sub.updated_at or utc_now(),
            },
        )


def _row_to_sub(r: dict[str, Any]) -> tuple[WebhookSubscription, str]:
    encrypted_secret = r.get("secret") or ""
    sub = WebhookSubscription(
        subscription_id=r["subscription_id"],
        organization_id=r["organization_id"],
        name=r["name"],
        endpoint_url=r["endpoint_url"],
        events=list(r.get("events") or []),
        is_active=bool(r.get("is_active", 1)),
        has_secret=bool(encrypted_secret),
        created_at=r.get("created_at"),
        updated_at=r.get("updated_at"),
    )
    return sub, encrypted_secret
