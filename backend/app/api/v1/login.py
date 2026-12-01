"""Sign-in with e-mail and password for the web UI; API keys stay for scripts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import (
    ApiKeyHeader,
    AuthContextDependency,
    AuthMethod,
    UserAdminAuth,
    invalidate_auth_cache,
    require_platform_admin,
    role_allows,
)
from app.core.config import Settings
from app.core.deps import ChClientDependency, SettingsDependency
from app.models.organization import OrgMemberRole
from app.models.user import UserCreate, UserRole
from app.services.session_service import (
    MIN_PASSWORD_LENGTH,
    SessionService,
    parse_session_token,
)
from app.services.user_service import UserService
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from redis import Redis
from redis.exceptions import LockError

router = APIRouter(prefix="/auth", tags=["auth"], responses=API_ERROR_RESPONSES)

PasswordField = Annotated[str, Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)]


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    token: str
    expires_at: datetime
    name: str
    email: str


class PasswordChange(BaseModel):
    current_password: str = Field(default="", max_length=256)
    new_password: PasswordField


class PasswordSet(BaseModel):
    password: PasswordField


class FirstOwnerRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    password: PasswordField


class RecoveryRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: PasswordField


def _has_users(ch: ChClientDependency) -> bool:
    # Inactive accounts count too: an existing installation never reopens setup.
    return bool(ch.query("SELECT count() FROM dim_user FINAL").result_rows[0][0])


@router.get("/setup")
def setup_status(ch: ChClientDependency) -> dict[str, bool]:
    return {"required": not _has_users(ch)}


@contextmanager
def _password_mutation(settings: Settings) -> Iterator[None]:
    # An abandoned lock intentionally requires operator inspection; do not expire
    # it during an uncertain ClickHouse write and admit a second password writer.
    with Redis.from_url(
        settings.authenticated_redis_url, socket_timeout=5, socket_connect_timeout=5
    ) as redis:
        lock = redis.lock("bormostats:password-mutation", blocking=False)
        if not lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="password operation in progress")
        try:
            yield
        finally:
            try:
                lock.release()
            except LockError:
                raise HTTPException(
                    status_code=503, detail="password operation lock lost"
                ) from None


@router.post("/setup", dependencies=[Depends(require_platform_admin)])
def setup_owner(
    body: FirstOwnerRequest, ch: ChClientDependency, settings: SettingsDependency
) -> dict[str, bool]:
    """Claim a new installation using the server-held installation key."""
    with _password_mutation(settings):
        if _has_users(ch):
            raise HTTPException(status_code=409, detail="installation already configured")
        email = body.email.strip().lower()
        name = body.name.strip()
        if not name or "@" not in email:
            raise HTTPException(status_code=422, detail="invalid name or e-mail")
        user = UserService(ch).create_user(
            UserCreate(name=name, email=email, role=UserRole.admin, org_role=OrgMemberRole.owner),
            "default",
        )
        SessionService(ch).set_password(user.user_id, body.password)
        invalidate_auth_cache()
    return {"created": True}


@router.post("/recover", dependencies=[Depends(require_platform_admin)])
def recover_password(
    body: RecoveryRequest, ch: ChClientDependency, settings: SettingsDependency
) -> dict[str, bool]:
    """Recover via possession of the server-held master key; never expose a password."""
    with _password_mutation(settings):
        rows = ch.query(
            "SELECT user_id FROM dim_user FINAL"
            " WHERE lower(email) = lower({email:String}) AND is_active = 1 LIMIT 2",
            parameters={"email": body.email.strip()},
        ).result_rows
        if len(rows) != 1:
            raise HTTPException(status_code=409, detail="account not uniquely available")
        user_id = str(rows[0][0])
        service = SessionService(ch)
        service.set_password(user_id, body.password)
        # The generation change invalidates old sessions even if this cleanup fails.
        service.revoke_all_for_user(user_id)
        invalidate_auth_cache()
    return {"changed": True}


@router.post("/login")
def login(body: LoginRequest, ch: ChClientDependency) -> LoginResponse:
    """Open a 30-day session; the token goes into ``X-API-Key`` like an API key."""
    service = SessionService(ch)
    verified = service.verify_login(body.email, body.password)
    if verified is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="wrong e-mail or password"
        )
    user_id, generation = verified
    user = UserService(ch).get_user(user_id, None)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
    session = service.create_session(user_id, generation)
    return LoginResponse(
        token=session.token, expires_at=session.expires_at, name=user.name, email=user.email
    )


@router.post("/logout")
def logout(
    auth: AuthContextDependency, ch: ChClientDependency, x_api_key: ApiKeyHeader = ""
) -> dict[str, bool]:
    """End the current session on the server (API keys are revoked under /users)."""
    revoked = False
    if auth.auth_method == AuthMethod.session:
        revoked = SessionService(ch).revoke(x_api_key)
        invalidate_auth_cache()
    return {"revoked": revoked}


@router.post("/password")
def change_password(
    body: PasswordChange,
    auth: AuthContextDependency,
    ch: ChClientDependency,
    settings: SettingsDependency,
    x_api_key: ApiKeyHeader = "",
) -> dict[str, bool]:
    """Change the caller's own password (the current one is required once it is set)."""
    if auth.auth_method not in (AuthMethod.session, AuthMethod.user_key):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="not a user")
    with _password_mutation(settings):
        service = SessionService(ch)
        stored = ch.query(
            "SELECT count() FROM dim_user_credential FINAL WHERE user_id = {uid:String}",
            parameters={"uid": auth.principal_id},
        ).result_rows[0][0]
        if auth.auth_method == AuthMethod.session and not service.is_current(x_api_key):
            raise HTTPException(status_code=401, detail="session expired")
        if stored and not service.check_password(auth.principal_id, body.current_password):
            raise HTTPException(status_code=400, detail="current password is wrong")
        generation = service.set_password(auth.principal_id, body.new_password)
        parsed = parse_session_token(x_api_key) if auth.auth_method == AuthMethod.session else None
        if parsed is not None and service.rebind_session(x_api_key, auth.principal_id, generation):
            service.revoke_other_sessions(auth.principal_id, parsed.session_id)
        else:
            service.revoke_all_for_user(auth.principal_id)
        invalidate_auth_cache()
    return {"changed": True}


@router.put("/users/{user_id}/password")
def set_user_password(
    user_id: str,
    body: PasswordSet,
    auth: UserAdminAuth,
    ch: ChClientDependency,
    settings: SettingsDependency,
    x_api_key: ApiKeyHeader = "",
) -> dict[str, bool]:
    """An owner/admin (or the platform key) sets a user's password."""
    with _password_mutation(settings):
        users = UserService(ch)
        target = users.get_user(user_id, auth.platform_organization_filter)
        if target is None or not target.is_active:
            raise HTTPException(status_code=404, detail="user not found")
        if not auth.is_platform_admin:
            target_role = users.get_member_role(target.organization_id, user_id)
            if (
                user_id == auth.principal_id
                or target_role is None
                or not role_allows(auth.role, target_role)
            ):
                raise HTTPException(status_code=403, detail="password reset not permitted")
        if auth.auth_method == AuthMethod.session and not SessionService(ch).is_current(x_api_key):
            raise HTTPException(status_code=401, detail="session expired")
        session_service = SessionService(ch)
        session_service.set_password(user_id, body.password)
        session_service.revoke_all_for_user(user_id)
        invalidate_auth_cache()
    return {"changed": True}
