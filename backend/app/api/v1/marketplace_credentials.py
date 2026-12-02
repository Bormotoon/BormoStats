"""Owner-only marketplace connection configuration."""

from __future__ import annotations

from typing import Annotated, Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth
from app.core.deps import ChClientDependency, SettingsDependency
from app.models.organization import OrgMemberRole
from app.services.marketplace_credentials import (
    CredentialConflictError,
    CredentialForbiddenError,
    connections,
    save_connection,
    status_for,
)
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from common.marketplace_credentials import Connection

router = APIRouter(
    prefix="/marketplace-credentials",
    tags=["marketplace-credentials"],
    responses=API_ERROR_RESPONSES,
)
Marketplace = Literal["wb", "ozon", "ym"]


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # JS numbers cannot preserve nanosecond revisions. Transport revisions as strings.
    revision: Annotated[str, Field(pattern=r"^\d{1,20}$")]
    values: dict[str, SecretStr] = Field(default_factory=dict, max_length=20)
    disconnect: bool = False


def _owner(auth: AdminAuth) -> None:
    if auth.role != OrgMemberRole.owner and not auth.is_platform_admin:
        raise HTTPException(status_code=403, detail="owner access required")


def _status(connection: Connection, organization_id: str) -> dict[str, object]:
    result = status_for(connection, organization_id)
    result["revision"] = str(result["revision"])
    return result


@router.get("")
def get_connections(
    ch: ChClientDependency, settings: SettingsDependency, auth: AdminAuth
) -> list[dict[str, object]]:
    _owner(auth)
    return [
        _status(connection, auth.organization_id)
        for connection in connections(ch, settings).values()
    ]


@router.put("/{marketplace}")
def update_connection(
    marketplace: Marketplace,
    body: ConnectionUpdate,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> dict[str, object]:
    _owner(auth)
    values = {key: value.get_secret_value() for key, value in body.values.items()}
    if any(len(value) > 8192 for value in values.values()):
        raise HTTPException(status_code=422, detail="credential too long")
    if body.disconnect and values:
        raise HTTPException(status_code=422, detail="disconnect cannot include credentials")
    try:
        connection = save_connection(
            ch,
            settings,
            auth.organization_id,
            marketplace,
            values,
            int(body.revision),
            disconnect=body.disconnect,
        )
    except CredentialForbiddenError:
        raise HTTPException(
            status_code=403, detail="marketplace account is not available"
        ) from None
    except CredentialConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return _status(connection, auth.organization_id)
