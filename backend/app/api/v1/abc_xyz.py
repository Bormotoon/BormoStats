from __future__ import annotations

import io
from typing import Any, Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import ManagerAuth
from app.core.deps import ChClientDependency
from app.services.abc_xyz_service import AbcXyzService
from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/abc-xyz", tags=["abc-xyz"], responses=API_ERROR_RESPONSES)


@router.get("")
def get_abc_xyz(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: Literal["wb", "ozon", "ym", "all"] | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    abc_revenue_class: Literal["A", "B", "C"] | None = Query(default=None),
    abc_margin_class: Literal["A", "B", "C", "D"] | None = Query(default=None),
    combined_class: str | None = Query(default=None, max_length=4, pattern=r"^[A-Ca-c][A-Da-d—]$"),
    margin_eaters_only: bool = Query(default=False),
) -> list[dict[str, Any]]:
    normalized_mp = None if marketplace in (None, "all") else marketplace
    return AbcXyzService(ch, auth.organization_id).get_analysis(
        normalized_mp,
        account_id,
        abc_revenue_class=abc_revenue_class,
        abc_margin_class=abc_margin_class,
        combined_class=combined_class,
        margin_eaters_only=margin_eaters_only,
    )


@router.get("/export.xlsx")
def export_abc_xyz_xlsx(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: Literal["wb", "ozon", "ym", "all"] | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    abc_revenue_class: Literal["A", "B", "C"] | None = Query(default=None),
    abc_margin_class: Literal["A", "B", "C", "D"] | None = Query(default=None),
    combined_class: str | None = Query(default=None, max_length=4, pattern=r"^[A-Ca-c][A-Da-d—]$"),
    margin_eaters_only: bool = Query(default=False),
) -> StreamingResponse:
    normalized_mp = None if marketplace in (None, "all") else marketplace
    payload = AbcXyzService(ch, auth.organization_id).export_xlsx(
        normalized_mp,
        account_id,
        abc_revenue_class=abc_revenue_class,
        abc_margin_class=abc_margin_class,
        combined_class=combined_class,
        margin_eaters_only=margin_eaters_only,
    )
    mp_suffix = normalized_mp or "all"
    filename = f"abc_xyz_{mp_suffix}.xlsx"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
