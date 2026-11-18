"""Общие настройки тестов sidecar."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _test_env(monkeypatch):
    # TestClient шлёт Host: testserver. В рабочем режиме такое имя запрещено.
    monkeypatch.setenv("MAS_ALLOWED_HOSTS", "testserver")
    # Звонок завершается сразу после закрытия ног: тесты не ждут паузу.
    monkeypatch.setenv("MAS_CALL_END_GRACE_S", "0")
    for name in ("MAS_FETCH_ALLOW", "MAS_EXPORT_DIR", "MAS_WEBHOOK_BACKOFF"):
        monkeypatch.delenv(name, raising=False)


def auth_headers(tmp_path) -> dict:
    token = (tmp_path / "api-token").read_text(encoding="utf-8").strip()
    return {"Authorization": f"Bearer {token}"}
