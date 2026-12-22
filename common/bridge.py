"""BormoBridge v1 protocol helpers: HMAC signatures, pairing codes, URL safety, and secret box."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from common.secret_box import SecretBoxError, decrypt_secret, encrypt_secret
from common.url_safety import (
    MAX_URL_LENGTH,
    ResolvedTarget,
    UnsafeUrlError,
    is_always_forbidden_ip,
    resolve_host,
    validate_outbound_url,
)

_PAIRING_PREFIX = "bbp_"
_SIG_PREFIX = "v1="
_METADATA_HOSTS = frozenset({"169.254.169.254", "metadata.google.internal", "metadata.goog"})


class BridgeProtocolError(ValueError):
    """Raised when a bridge pairing code, signature, or peer URL is invalid."""


def compute_bridge_signature(hmac_secret: str, timestamp: int, body: bytes) -> str:
    """Compute ``v1=<hex>`` HMAC-SHA256 signature for ``f'{timestamp}.' + body``."""
    if not hmac_secret:
        raise BridgeProtocolError("hmac_secret must not be empty")
    message = f"{timestamp}.".encode("ascii") + body
    digest = hmac.new(hmac_secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"{_SIG_PREFIX}{digest}"


def verify_bridge_signature(
    hmac_secret: str,
    timestamp: int,
    body: bytes,
    signature: str,
    *,
    max_skew_seconds: int = 300,
    now_ts: int | None = None,
) -> bool:
    """Verify ``v1=<hex>`` HMAC-SHA256 signature and timestamp replay window."""
    if not hmac_secret or not signature.startswith(_SIG_PREFIX):
        return False
    current_ts = int(time.time()) if now_ts is None else now_ts
    if abs(current_ts - timestamp) > max_skew_seconds:
        return False
    expected = compute_bridge_signature(hmac_secret, timestamp, body)
    return hmac.compare_digest(expected, signature.strip())


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def generate_pairing_code(
    organization_id: str,
    base_url: str,
    secret: str,
    ttl_seconds: int = 600,
) -> tuple[str, datetime]:
    """Generate a short-lived ``bbp_<b64>.<hmac_hex>`` pairing code."""
    if not secret or not secret.strip():
        raise BridgeProtocolError("pairing secret must be configured")
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
    payload = {
        "org_id": organization_id,
        "url": base_url.rstrip("/"),
        "jti": secrets.token_hex(12),
        "exp": int(expires_at.timestamp()),
    }
    encoded = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    sig_key = secret.encode("utf-8")
    sig = hmac.new(sig_key, encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{_PAIRING_PREFIX}{encoded}.{sig}", expires_at


def decode_pairing_code(
    pairing_code: str,
    secret: str | None = None,
    *,
    verify_signature: bool = True,
) -> dict[str, Any]:
    """Decode and validate a ``bbp_<b64>.<sig>`` pairing code."""
    token = pairing_code.strip()
    if not token.startswith(_PAIRING_PREFIX):
        raise BridgeProtocolError("pairing code must start with 'bbp_'")
    body = token[len(_PAIRING_PREFIX) :]
    if "." not in body:
        raise BridgeProtocolError("malformed pairing code")
    encoded, sig = body.split(".", 1)
    if not encoded or not sig:
        raise BridgeProtocolError("malformed pairing code")

    if verify_signature:
        if not secret or not secret.strip():
            raise BridgeProtocolError("pairing secret is required to verify pairing code")
        expected_sig = hmac.new(
            secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, sig):
            raise BridgeProtocolError("invalid pairing code signature")

    try:
        raw = _b64url_decode(encoded)
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise BridgeProtocolError("pairing code payload is not valid JSON") from exc

    if not isinstance(payload, dict):
        raise BridgeProtocolError("pairing code payload must be a JSON object")

    exp = payload.get("exp")
    if isinstance(exp, int | float) and int(time.time()) > int(exp):
        raise BridgeProtocolError("pairing code has expired")

    return dict(payload)


def resolve_bridge_peer_url(
    url: str,
    *,
    allow_private: bool = False,
    resolve: bool = True,
) -> ResolvedTarget:
    """Validate and DNS-resolve peer base URL, blocking metadata/link-local even in dev mode."""
    cleaned = url.strip()
    if not cleaned or len(cleaned) > MAX_URL_LENGTH:
        raise BridgeProtocolError("peer URL is empty or too long")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise BridgeProtocolError("peer URL contains control characters")

    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise BridgeProtocolError("peer URL scheme must be http or https")
    if parts.username or parts.password:
        raise BridgeProtocolError("credentials in peer URL are not allowed")

    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise BridgeProtocolError("peer URL has no host")
    if host in _METADATA_HOSTS:
        raise BridgeProtocolError("cloud metadata host is forbidden")

    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise BridgeProtocolError("invalid port") from exc

    addresses: tuple[str, ...] = ()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        v4 = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        if str(v4) in _METADATA_HOSTS:
            raise BridgeProtocolError("cloud metadata host is forbidden")
        if is_always_forbidden_ip(v4):
            raise BridgeProtocolError("link-local or reserved addresses are forbidden")
        addresses = (str(ip),)
    elif resolve:
        try:
            addresses = resolve_host(host, port)
        except UnsafeUrlError as exc:
            raise BridgeProtocolError(str(exc)) from exc
        for raw in addresses:
            resolved_ip = ipaddress.ip_address(raw)
            v4 = (
                resolved_ip.ipv4_mapped
                if isinstance(resolved_ip, ipaddress.IPv6Address) and resolved_ip.ipv4_mapped
                else resolved_ip
            )
            if str(v4) in _METADATA_HOSTS or is_always_forbidden_ip(v4):
                raise BridgeProtocolError(f"peer URL resolves to a forbidden address ({raw})")

    if not allow_private:
        try:
            resolved_target = validate_outbound_url(cleaned, allow_private=False, resolve=resolve)
            addresses = resolved_target.addresses or addresses
        except UnsafeUrlError as exc:
            raise BridgeProtocolError(str(exc)) from exc

    return ResolvedTarget(
        url=cleaned.rstrip("/"),
        scheme=scheme,
        host=host,
        port=port,
        addresses=addresses,
    )


def validate_bridge_peer_url(
    url: str,
    *,
    allow_private: bool = False,
    resolve: bool = True,
) -> str:
    """Validate peer base URL, blocking control chars, link-local, and cloud metadata."""
    return resolve_bridge_peer_url(url, allow_private=allow_private, resolve=resolve).url


def _bridge_master_key(master_key: str) -> str:
    if not master_key.strip():
        raise SecretBoxError("WEBHOOK_SECRET_KEY is not configured")
    return hashlib.sha256(f"bormostats-bridge:{master_key}".encode()).hexdigest()


def encode_bridge_secrets(data: dict[str, str], master_key: str) -> str:
    """Encrypt bridge credentials dict using AES-256-GCM via ``secret_box``."""
    plaintext = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return encrypt_secret(plaintext, _bridge_master_key(master_key))


def decode_bridge_secrets(token: str, master_key: str) -> dict[str, str]:
    """Decrypt bridge credentials dict stored in ``sys_bridge_connection``."""
    if not token:
        return {}
    plaintext = decrypt_secret(token, _bridge_master_key(master_key))
    raw = json.loads(plaintext)
    if not isinstance(raw, dict):
        raise SecretBoxError("decrypted bridge payload is not an object")
    return {str(k): str(v) for k, v in raw.items()}
