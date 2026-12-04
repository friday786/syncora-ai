"""Hospitals (tenants) served by this SynCora AI deployment.

SynCora AI runs as a SaaS service: one deployment answers for many hospitals. Each hospital's
HMIS API is registered here with its own HMAC secret, so a token minted by hospital A can never be
used against hospital B, and every tool call goes back to *that* hospital's own API.

Two ways to configure tenants:

1. ``TENANTS_FILE`` points to a JSON file (recommended for SaaS)::

       {"tenants": [
          {"id": "shifa-isb", "name": "Shifa Hospital", "sharedSecret": "...32+ chars...",
           "hmisApiBaseUrl": "https://hmis-api.shifa.internal", "documentsCollection": "shifa_docs",
           "enabled": true}
       ]}

   A secret can be given indirectly as ``"sharedSecretEnv": "SHIFA_SECRET"`` so the file itself
   holds no secrets.

2. No ``TENANTS_FILE``: a single tenant called ``default`` is built from ``ASSISTANT_SHARED_SECRET``
   and ``HMIS_API_BASE_URL`` (handy for local development and single-hospital installs).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

DEFAULT_TENANT = "default"
TENANT_HEADER = "X-Tenant-Id"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


class TenantError(Exception):
    """Unknown, disabled, or badly configured tenant."""


@dataclass(frozen=True)
class Tenant:
    id: str
    name: str
    shared_secret: str
    hmis_base_url: str
    documents_collection: str
    enabled: bool = True


def _tenant_from_dict(raw: Mapping[str, Any], env: Mapping[str, str], default_collection: str) -> Tenant:
    tid = str(raw.get("id") or "").strip().lower()
    if not _ID_RE.match(tid):
        raise TenantError(f"tenant id '{tid}' must be 2-63 chars of a-z, 0-9, '-' or '_'")
    secret = str(raw.get("sharedSecret") or "")
    if not secret and raw.get("sharedSecretEnv"):
        secret = env.get(str(raw["sharedSecretEnv"]), "")
    if len(secret.strip()) < 32:
        raise TenantError(f"tenant '{tid}': shared secret must be at least 32 characters")
    url = str(raw.get("hmisApiBaseUrl") or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise TenantError(f"tenant '{tid}': hmisApiBaseUrl must be an http(s) URL")
    collection = str(raw.get("documentsCollection") or f"{tid.replace('-', '_')}_{default_collection}")
    return Tenant(
        id=tid,
        name=str(raw.get("name") or tid),
        shared_secret=secret.strip(),
        hmis_base_url=url,
        documents_collection=collection,
        enabled=bool(raw.get("enabled", True)),
    )


class TenantRegistry:
    def __init__(self, tenants: list[Tenant]) -> None:
        if not tenants:
            raise TenantError("no tenants configured")
        self._by_id: dict[str, Tenant] = {}
        for t in tenants:
            if t.id in self._by_id:
                raise TenantError(f"duplicate tenant id '{t.id}'")
            self._by_id[t.id] = t

    @property
    def single(self) -> bool:
        return len(self._by_id) == 1

    def all(self) -> list[Tenant]:
        return list(self._by_id.values())

    def resolve(self, tenant_id: str | None) -> Tenant:
        """Pick the tenant for a request. With one tenant the header may be omitted."""
        tid = (tenant_id or "").strip().lower()
        if not tid:
            if self.single:
                tid = next(iter(self._by_id))
            else:
                raise TenantError(f"missing {TENANT_HEADER} header")
        tenant = self._by_id.get(tid)
        if tenant is None or not tenant.enabled:
            raise TenantError("unknown or disabled tenant")
        return tenant

    @classmethod
    def load(
        cls,
        env: Mapping[str, str] | None = None,
        default_collection: str = "hospital_documents",
    ) -> "TenantRegistry":
        env = os.environ if env is None else env
        path = (env.get("TENANTS_FILE") or "").strip()
        if path:
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise TenantError(f"cannot read TENANTS_FILE {path}: {exc}") from exc
            items = data.get("tenants") if isinstance(data, dict) else data
            if not isinstance(items, list):
                raise TenantError("TENANTS_FILE must contain a 'tenants' list")
            return cls([_tenant_from_dict(item, env, default_collection) for item in items])

        return cls([
            _tenant_from_dict(
                {
                    "id": DEFAULT_TENANT,
                    "name": env.get("TENANT_NAME") or "Default hospital",
                    "sharedSecret": env.get("ASSISTANT_SHARED_SECRET") or "",
                    "hmisApiBaseUrl": env.get("HMIS_API_BASE_URL") or "",
                    "documentsCollection": env.get("DOCUMENTS_COLLECTION") or default_collection,
                },
                env,
                default_collection,
            )
        ])
