"""Connector protocol, Fernet token encryption, PKCE state, and revoke/delete helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.utils import timezone


@dataclass
class SyncResult:
    ok: bool
    provider: str
    synced_count: int = 0
    error: str = ""


@dataclass
class HealthStatus:
    provider: str
    status: str
    last_sync_at: str | None = None
    last_error: str = ""


class Connector(Protocol):
    id: str
    scopes_read: list[str]
    scopes_write: list[str]

    def authorize_url(self, user, state: str, *, mode: str = "read") -> str: ...
    def handle_callback(self, user, code: str, *, code_verifier: str = "") -> None: ...
    def sync(self, user, since: datetime | None = None) -> SyncResult: ...
    def revoke(self, user) -> None: ...
    def health(self, user) -> HealthStatus: ...


def _fernet() -> Fernet:
    raw = os.getenv("NIVA_TOKEN_ENC_KEY", "").strip()
    if raw:
        try:
            return Fernet(raw.encode("utf-8"))
        except Exception:
            pass
    digest = hashlib.sha256(str(settings.SECRET_KEY).encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_tokens(payload: dict[str, Any]) -> bytes:
    raw = json.dumps(payload).encode("utf-8")
    return _fernet().encrypt(raw)


def decrypt_tokens(ciphertext: bytes | memoryview | None) -> dict[str, Any]:
    if not ciphertext:
        return {}
    try:
        data = _fernet().decrypt(bytes(ciphertext))
        out = json.loads(data.decode("utf-8"))
        return out if isinstance(out, dict) else {}
    except (InvalidToken, ValueError, TypeError):
        return {}


def new_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def store_connection(
    user,
    *,
    provider: str,
    tokens: dict[str, Any],
    scopes: list[str],
    mode: str = "read",
    expires_at=None,
):
    from api.models import NivaConnection

    key_id = os.getenv("NIVA_TOKEN_ENC_KEY_ID", "v1").strip() or "v1"
    conn, _ = NivaConnection.objects.update_or_create(
        user=user,
        provider=provider,
        defaults={
            "status": "active",
            "scopes": list(scopes),
            "mode": "write" if mode == "write" else "read",
            "token_ciphertext": encrypt_tokens(tokens),
            "key_id": key_id[:40],
            "token_expires_at": expires_at,
            "last_error": "",
        },
    )
    return conn


def revoke_connection(user, provider: str, *, delete_data: bool = False) -> dict[str, Any]:
    from api.models import (
        ContactRef,
        ExternalEvent,
        ExternalMessageDigest,
        ExternalTransaction,
        HealthDaily,
        NivaConnection,
    )

    conn = NivaConnection.objects.filter(user=user, provider=provider).first()
    if conn:
        conn.status = "revoked"
        conn.token_ciphertext = b""
        conn.save(update_fields=["status", "token_ciphertext", "updated_at"])

    deleted_rows = 0
    if delete_data:
        for model in (ExternalEvent, ExternalMessageDigest, ExternalTransaction, HealthDaily, ContactRef):
            cnt, _ = model.objects.filter(user=user, provider=provider).delete()
            deleted_rows += cnt
    return {"ok": True, "provider": provider, "revoked": bool(conn), "deleted_rows": deleted_rows}


def connector_freshness_label(user, provider: str) -> str:
    from api.models import NivaConnection

    conn = NivaConnection.objects.filter(user=user, provider=provider).first()
    if not conn or not conn.last_sync_at:
        return ""
    age_min = int((timezone.now() - conn.last_sync_at).total_seconds() // 60)
    if age_min < 60:
        return f"synced {age_min}m ago"
    return f"last sync {age_min // 60}h ago"
