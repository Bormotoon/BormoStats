"""Pydantic models for BormoBridge v1 (BormoStats <-> BormoSklad)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from app.models.pricing import OFFER_ID_MAX
from pydantic import BaseModel, Field


class BridgeSyncOptions(BaseModel):
    sync_cogs: bool = True
    sync_fbo_stocks: bool = True
    delegate_fbs_stocks: bool = True
    sync_realization: bool = True
    sync_opex_expenses: bool = True
    sync_supply_planning: bool = True
    sync_pim_catalog: bool = True


class BridgeDiscoverResponse(BaseModel):
    product: Literal["bormostats"] = "bormostats"
    version: str = "1.6.0"
    bridge_protocol: Literal["v1"] = "v1"
    auto_link_ready: bool = False


class BridgePairingCodeResponse(BaseModel):
    pairing_code: str
    expires_at: datetime


class BridgeConnectRequest(BaseModel):
    peer_base_url: str | None = None
    pairing_code: str | None = None
    peer_tenant_id: str | None = None
    peer_bridge_token: str | None = None
    hmac_secret: str | None = None
    sync_options: BridgeSyncOptions = Field(default_factory=BridgeSyncOptions)


class BridgeStatusRead(BaseModel):
    connected: bool
    status: Literal["active", "paused", "disconnected"]
    peer_base_url: str | None = None
    peer_tenant_id: str | None = None
    auto_discovered_peer_url: str | None = None
    sync_options: BridgeSyncOptions = Field(default_factory=BridgeSyncOptions)
    linked_skus_count: int = 0
    fbo_mirror_warehouses_count: int = 0
    synced_cogs_count: int = 0
    synced_opex_count: int = 0
    last_synced_at: datetime | None = None
    last_error: str | None = None


class BridgeCogsPushItem(BaseModel):
    assortment_id: str = ""
    offer_id: str = Field(min_length=1, max_length=OFFER_ID_MAX)
    marketplace: str = "*"
    accounting_unit_cost_minor: int | None = None
    replacement_unit_cost_minor: int | None = None
    cost_price_rub: float = Field(ge=0, le=100_000_000)
    replacement_cost_rub: float | None = Field(default=None, ge=0, le=100_000_000)
    erp_available_qty: float = 0.0
    erp_intransit_qty: float = 0.0
    effective_day: date | None = None


class BridgeCogsPushBatch(BaseModel):
    organization_id: str = "default"
    items: list[BridgeCogsPushItem] = Field(min_length=1, max_length=10_000)


class BridgeOpexPushItem(BaseModel):
    external_ref: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=100)
    amount_rub: float = Field(ge=0, le=1_000_000_000_000)
    expense_date: date
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    description: str = Field(default="", max_length=500)
    is_deleted: bool = False


class BridgeOpexPushBatch(BaseModel):
    organization_id: str = "default"
    items: list[BridgeOpexPushItem] = Field(min_length=1, max_length=10_000)


class BridgeRealizationPushRequest(BaseModel):
    marketplace: Literal["wb", "ozon", "ym"]
    account_id: str = "default"
    date_from: date
    date_to: date
    period_key: str | None = None


class BridgeErpDraftLineRequest(BaseModel):
    offer_id: str = Field(min_length=1, max_length=OFFER_ID_MAX)
    assortment_id: str | None = None
    quantity: float = Field(gt=0, le=1_000_000)
    price_rub: float = Field(default=0.0, ge=0)
    plan_id: str | None = None


class BridgeErpDraftCreateRequest(BaseModel):
    draft_type: Literal["purchaseorder", "move", "productiontask"] = "purchaseorder"
    offer_id: str | None = Field(default=None, min_length=1, max_length=OFFER_ID_MAX)
    assortment_id: str | None = None
    quantity: float = Field(default=1.0, gt=0, le=1_000_000)
    price_rub: float = Field(default=0.0, ge=0)
    plan_id: str | None = None
    warehouse_id: str | None = None
    target_wh_id: str | None = None
    counterparty_id: str | None = None
    lines: list[BridgeErpDraftLineRequest] | None = None


class BridgeSyncSummary(BaseModel):
    status: str
    cogs_synced: int = 0
    opex_synced: int = 0
    fbo_stocks_pushed: int = 0
    error: str | None = None
