"""Pydantic models for product notes and hypotheses journal."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

NoteType = Literal["hypothesis", "price_change", "content_change", "promo", "ad_change", "other"]
NoteStatus = Literal["active", "confirmed", "rejected", "archived"]
MarketplaceOrAll = Literal["wb", "ozon", "ym", "all"]

_CH_DATE_MIN = date(1970, 1, 1)
_CH_DATE_MAX = date(2149, 6, 6)


class NoteCreate(BaseModel):
    marketplace: MarketplaceOrAll = "all"
    account_id: str = Field(default="", max_length=64)
    product_id: str = Field(default="", max_length=128)
    offer_id: str = Field(default="", max_length=128)
    note_date: date = Field(ge=_CH_DATE_MIN, le=_CH_DATE_MAX)
    note_type: NoteType = "hypothesis"
    title: str = Field(min_length=1, max_length=200)
    hypothesis_text: str = Field(default="", max_length=4000)
    result_text: str = Field(default="", max_length=4000)
    status: NoteStatus = "active"
    ab_hold_enabled: bool = False
    ab_start_date: date | None = Field(default=None, ge=_CH_DATE_MIN, le=_CH_DATE_MAX)
    ab_end_date: date | None = Field(default=None, ge=_CH_DATE_MIN, le=_CH_DATE_MAX)

    @field_validator("account_id", "product_id", "offer_id", mode="before")
    @classmethod
    def _strip_optional_text(cls, value: object) -> str:
        return str(value).strip() if value is not None else ""

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, value: object) -> str:
        cleaned = str(value).strip() if value is not None else ""
        if not cleaned:
            raise ValueError("title must not be empty")
        return cleaned

    @model_validator(mode="after")
    def _validate_ab_dates(self) -> NoteCreate:
        if (
            self.ab_start_date is not None
            and self.ab_end_date is not None
            and self.ab_start_date > self.ab_end_date
        ):
            raise ValueError("ab_start_date must be less than or equal to ab_end_date")
        return self


class NoteUpdate(BaseModel):
    marketplace: MarketplaceOrAll | None = None
    account_id: str | None = Field(default=None, max_length=64)
    product_id: str | None = Field(default=None, max_length=128)
    offer_id: str | None = Field(default=None, max_length=128)
    note_date: date | None = Field(default=None, ge=_CH_DATE_MIN, le=_CH_DATE_MAX)
    note_type: NoteType | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    hypothesis_text: str | None = Field(default=None, max_length=4000)
    result_text: str | None = Field(default=None, max_length=4000)
    status: NoteStatus | None = None
    ab_hold_enabled: bool | None = None
    ab_start_date: date | None = Field(default=None, ge=_CH_DATE_MIN, le=_CH_DATE_MAX)
    ab_end_date: date | None = Field(default=None, ge=_CH_DATE_MIN, le=_CH_DATE_MAX)

    @field_validator("account_id", "product_id", "offer_id", mode="before")
    @classmethod
    def _strip_optional_text(cls, value: object) -> str | None:
        if value is None:
            return None
        return str(value).strip()

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("title must not be empty")
        return cleaned

    @model_validator(mode="after")
    def _validate_ab_dates(self) -> NoteUpdate:
        if (
            self.ab_start_date is not None
            and self.ab_end_date is not None
            and self.ab_start_date > self.ab_end_date
        ):
            raise ValueError("ab_start_date must be less than or equal to ab_end_date")
        return self


class NoteItem(BaseModel):
    note_id: str
    organization_id: str
    marketplace: MarketplaceOrAll
    account_id: str = ""
    product_id: str = ""
    offer_id: str = ""
    note_date: date
    note_type: NoteType
    title: str
    hypothesis_text: str = ""
    result_text: str = ""
    status: NoteStatus
    ab_hold_enabled: bool = False
    ab_start_date: date | None = None
    ab_end_date: date | None = None
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


class NoteTimelineMarker(BaseModel):
    note_id: str
    note_date: date
    note_type: NoteType
    title: str
    status: NoteStatus
    ab_hold_enabled: bool = False
    marketplace: MarketplaceOrAll
    account_id: str = ""
    product_id: str = ""
    offer_id: str = ""
