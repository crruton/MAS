"""Проверка доступа: ключи, права и заголовок Host.

Правила (ADR 0016):
- главный токен из файла ``api-token`` даёт право ``admin``;
- ключи сервисов лежат в базе как SHA-256 и дают только свои права;
- все эндпоинты, кроме ``/health`` и статики ``/app/``, требуют ключ;
- запрос с чужим ``Host`` получает 421: это защита от DNS rebinding.
"""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass, field

from fastapi import HTTPException, Request, WebSocket

SCOPES = (
    "recordings:read",
    "recordings:write",
    "transcribe",
    "calls:write",
    "webhooks:manage",
    "admin",
)

DEFAULT_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")
# Пути без ключа: проверка живости и статика PWA (данных в ней нет).
PUBLIC_PREFIXES = ("/health", "/app", "/favicon.ico")


@dataclass(frozen=True)
class Principal:
    """Кто делает запрос: главный токен или ключ сервиса."""

    id: str
    name: str
    scopes: frozenset[str] = field(default_factory=frozenset)
    # Источники записей, которые видит ключ (API-16). None — все.
    sources: frozenset[str] | None = None

    def allows(self, scope: str) -> bool:
        return "admin" in self.scopes or scope in self.scopes

    def can_see(self, source: str | None) -> bool:
        return self.sources is None or (source or "desktop") in self.sources


def allowed_hosts() -> set[str]:
    extra = os.environ.get("MAS_ALLOWED_HOSTS", "")
    hosts = {item.strip().lower() for item in extra.split(",") if item.strip()}
    return set(DEFAULT_HOSTS) | hosts


def host_allowed(host_header: str | None, hosts: set[str] | None = None) -> bool:
    if not host_header:
        return False
    value = host_header.strip().lower()
    if value.startswith("["):
        name = value.split("]")[0] + "]"
    else:
        name = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    allowed = hosts if hosts is not None else allowed_hosts()
    return name in allowed or value in allowed or "*" in allowed


def _extract(headers, query) -> str | None:
    header = headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    key = headers.get("x-api-key")
    if key:
        return key.strip()
    token = query.get("token")
    return token.strip() if token else None


def resolve(app, value: str | None) -> Principal | None:
    """Находит владельца ключа или возвращает None."""
    if not value:
        return None
    master = getattr(app.state, "api_token", None)
    if master and hmac.compare_digest(str(value), str(master)):
        return Principal("master", "главный токен", frozenset({"admin"}))
    store = getattr(app.state, "store", None)
    if store is None or not value.startswith("mas_"):
        return None
    found = store.find_api_key(value)
    if not found:
        return None
    sources = found.get("sources")
    return Principal(
        found["id"],
        found["name"],
        frozenset(found["scopes"]),
        frozenset(sources) if sources is not None else None,
    )


def principal_for(request: Request) -> Principal | None:
    cached = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    principal = resolve(request.app, _extract(request.headers, request.query_params))
    request.state.principal = principal
    return principal


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Нужен ключ: Authorization: Bearer <ключ>. Главный токен лежит в файле api-token в папке данных MAS.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require(scope: str):
    """Зависимость FastAPI: ключ с правом ``scope``."""

    def dependency(request: Request) -> Principal:
        principal = principal_for(request)
        if principal is None:
            raise unauthorized()
        if not principal.allows(scope):
            raise HTTPException(status_code=403, detail=f"У ключа нет права {scope}")
        return principal

    dependency.__name__ = f"require_{scope.replace(':', '_')}"
    return dependency


def require_any(request: Request) -> Principal:
    principal = principal_for(request)
    if principal is None:
        raise unauthorized()
    return principal


def websocket_principal(websocket: WebSocket) -> Principal | None:
    return resolve(websocket.app, _extract(websocket.headers, websocket.query_params))


def is_public(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in PUBLIC_PREFIXES) or path == "/"
