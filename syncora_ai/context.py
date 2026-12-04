"""Signed user context passed from the .NET gateway.

The browser never talks to this service. The .NET API authenticates the user (JWT), decides
what they may see, and sends a short-lived token in the ``X-Assistant-Context`` header:

    base64url(json_payload) + "." + base64url(HMAC-SHA256(secret, base64url(json_payload)))

Claims: sub, role, roles, cid (company), aud (staff/patient), domains, exp, tid (trace), ten (tenant).

The same token is sent back on every tool call, so the .NET API re-checks permissions with
the *original* user's identity. This service can never widen what a user may see.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any

HEADER = "X-Assistant-Context"
CLOCK_SKEW_SECONDS = 30


class ContextError(Exception):
    """The context token is missing, forged, or expired."""


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class UserContext:
    user_id: str
    role: str
    roles: tuple[str, ...]
    company_id: int
    audience: str  # "staff" | "patient"
    domains: tuple[str, ...]  # data domains the .NET policy allows, e.g. ("patients", "appointments")
    expires_at: int
    trace_id: str = ""
    tenant_id: str = ""  # "ten" claim; must match the X-Tenant-Id the request came in with
    extra: dict[str, Any] = field(default_factory=dict)

    def can(self, domain: str) -> bool:
        return domain in self.domains or "*" in self.domains


def sign(payload: dict[str, Any], secret: str) -> str:
    """Used by tests and tooling; production tokens are minted by the .NET API."""
    body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    mac = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(mac)}"


def verify(token: str | None, secret: str, now: float | None = None) -> UserContext:
    if not token or "." not in token:
        raise ContextError("missing context")
    body, _, mac_part = token.partition(".")
    expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    try:
        given = _b64url_decode(mac_part)
    except (ValueError, TypeError) as exc:
        raise ContextError("bad signature encoding") from exc
    if not hmac.compare_digest(expected, given):
        raise ContextError("bad signature")
    try:
        data = json.loads(_b64url_decode(body))
    except (ValueError, TypeError) as exc:
        raise ContextError("bad payload") from exc

    now = time.time() if now is None else now
    exp = int(data.get("exp") or 0)
    if exp <= 0 or now > exp + CLOCK_SKEW_SECONDS:
        raise ContextError("context expired")

    audience = str(data.get("aud") or "staff")
    if audience not in ("staff", "patient"):
        raise ContextError("unknown audience")

    return UserContext(
        user_id=str(data.get("sub") or ""),
        role=str(data.get("role") or ""),
        roles=tuple(str(r) for r in (data.get("roles") or [])),
        company_id=int(data.get("cid") or 0),
        audience=audience,
        domains=tuple(str(d) for d in (data.get("domains") or [])),
        expires_at=exp,
        trace_id=str(data.get("tid") or ""),
        tenant_id=str(data.get("ten") or "").strip().lower(),
    )
