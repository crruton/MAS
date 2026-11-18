"""Тесты остатка бэклога 0.3.0: корзина, ключи, аудит, предел частоты,
резервная копия, шаблоны и длинные заметки, живой текст, согласие."""

from __future__ import annotations

import json
import sqlite3
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mas_sidecar import notes as notes_module
from mas_sidecar import processing
from mas_sidecar.live import LiveTranscriber
from mas_sidecar.models import DEFAULT_MODEL_ID
from mas_sidecar.notes import LLMConfig, generate_note, split_lines
from mas_sidecar.ratelimit import RateLimiter
from mas_sidecar.server import create_app
from mas_sidecar.types import AsrSegment

from test_api_v2 import FakePool, FakeProvider, wav_bytes


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(processing, "create_provider", lambda *a, **k: FakeProvider())
    monkeypatch.delenv("MAS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = create_app(tmp_path, start_workers=False)
    app.state.pool = FakePool()
    with TestClient(app) as test_client:
        test_client.token = (tmp_path / "api-token").read_text(encoding="utf-8").strip()
        test_client.headers["Authorization"] = f"Bearer {test_client.token}"
        yield test_client


def upload(client, **data) -> str:
    response = client.post("/api/v2/recordings", data=data, files={"file": ("a.wav", wav_bytes(), "audio/wav")})
    assert response.status_code == 202, response.text
    client.app.state.processor.drain()
    return response.json()["recording"]["id"]


def bearer(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


# --- UX-17: корзина ---


def test_trash_restore_and_purge(client):
    recording_id = upload(client)
    assert client.delete(f"/api/v2/recordings/{recording_id}").status_code == 204
    assert client.get(f"/api/v2/recordings/{recording_id}").status_code == 404
    assert client.get("/api/v2/recordings").json()["items"] == []
    trash = client.get("/api/v2/recordings?deleted=true").json()["items"]
    assert [item["id"] for item in trash] == [recording_id]
    assert client.get("/api/v2/search?q=тестовая").json()["items"] == []
    restored = client.post(f"/api/v2/recordings/{recording_id}/restore")
    assert restored.status_code == 200 and restored.json()["id"] == recording_id
    assert len(client.get("/api/v2/search?q=тестовая").json()["items"]) == 1
    # Очистка корзины по сроку.
    client.delete(f"/api/v2/recordings/{recording_id}")
    store = client.app.state.store
    store._conn.execute("UPDATE recordings SET deleted_at = 1 WHERE id = ?", (recording_id,))
    store._conn.commit()
    client.app.state.processor.maintenance(now=10**10)
    assert store.get_recording(recording_id) is None
    assert not store.audio_path(recording_id, "system").exists()
    types = [item["type"] for item in client.get("/api/v2/events?stream=false&limit=500").json()["items"]]
    assert "recording.restored" in types


def test_internal_delete_goes_to_trash(client):
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID}).json()
    client.post(f"/recordings/{created['id']}/chunk?channel=mic", content=np.full(4800, 900, dtype="<i2").tobytes())
    client.post(f"/recordings/{created['id']}/stop")
    client.app.state.processor.drain()
    deleted = client.delete(f"/recordings/{created['id']}").json()
    assert deleted["permanent"] is False and deleted["trash_days"] == 30
    assert client.get(f"/recordings/{created['id']}").status_code == 404
    assert [item["id"] for item in client.get("/trash").json()["recordings"]] == [created["id"]]
    assert client.post(f"/recordings/{created['id']}/restore").status_code == 200
    assert client.delete(f"/recordings/{created['id']}?permanent=true").json()["permanent"] is True
    assert client.get("/trash").json()["recordings"] == []


def test_permanent_delete_v2(client):
    recording_id = upload(client)
    assert client.delete(f"/api/v2/recordings/{recording_id}?permanent=true").status_code == 204
    assert client.app.state.store.get_recording(recording_id) is None


# --- SEC-12, API-16: срок ключа, источники, аудит ---


def test_key_expiry(client):
    created = client.post("/api/v2/keys", json={"name": "temp", "scopes": ["recordings:read"], "expires_in_days": 1}).json()
    assert created["expires_at"] > time.time()
    assert client.get("/api/v2/recordings", headers=bearer(created["key"])).status_code == 200
    client.app.state.store._conn.execute("UPDATE api_keys SET expires_at = 1 WHERE id = ?", (created["id"],))
    client.app.state.store._conn.commit()
    assert client.get("/api/v2/recordings", headers=bearer(created["key"])).status_code == 401
    listed = {item["id"]: item for item in client.get("/api/v2/keys").json()["items"]}
    assert listed[created["id"]]["expired"] is True


def test_key_sources_restrict_visibility(client):
    phone = upload(client, source="mobile")
    office = upload(client, source="api")
    key = client.post("/api/v2/keys", json={"name": "crm", "scopes": ["recordings:read", "recordings:write"], "sources": ["mobile"]}).json()["key"]
    headers = bearer(key)
    ids = [item["id"] for item in client.get("/api/v2/recordings", headers=headers).json()["items"]]
    assert ids == [phone]
    assert client.get(f"/api/v2/recordings/{office}", headers=headers).status_code == 404
    assert client.get(f"/api/v2/recordings/{office}/transcript", headers=headers).status_code == 404
    found = client.get("/api/v2/search?q=тестовая", headers=headers).json()["items"]
    assert {item["recording_id"] for item in found} == {phone}
    events = client.get("/api/v2/events?stream=false&limit=500", headers=headers).json()["items"]
    assert {item["data"]["recording"]["id"] for item in events} == {phone}
    denied = client.post("/api/v2/recordings", headers=headers, data={"source": "api"}, files={"file": ("a.wav", wav_bytes(), "audio/wav")})
    assert denied.status_code == 403
    assert client.post("/api/v2/calls", headers=headers, json={}).status_code == 403
    bad = client.post("/api/v2/keys", json={"name": "x", "scopes": ["recordings:read"], "sources": ["fax"]})
    assert bad.status_code == 422


def test_audit_log(client):
    key = client.post("/api/v2/keys", json={"name": "a", "scopes": ["transcribe"]}).json()
    client.delete(f"/api/v2/keys/{key['id']}")
    hook = client.post("/api/v2/webhooks", json={"url": "https://example.com/h"}).json()
    client.delete(f"/api/v2/webhooks/{hook['id']}")
    actions = [item["action"] for item in client.get("/api/v2/audit").json()["items"]]
    assert actions[:4] == ["webhook.delete", "webhook.create", "key.revoke", "key.create"]
    reader = client.post("/api/v2/keys", json={"name": "r", "scopes": ["recordings:read"]}).json()["key"]
    assert client.get("/api/v2/audit", headers=bearer(reader)).status_code == 403


# --- API-14: предел частоты ---


def test_rate_limit_for_service_keys(client):
    client.app.state.ratelimiter = RateLimiter(per_minute=3)
    key = client.post("/api/v2/keys", json={"name": "fast", "scopes": ["recordings:read"]}).json()["key"]
    codes = [client.get("/api/v2/recordings", headers=bearer(key)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    limited = client.get("/api/v2/recordings", headers=bearer(key))
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.json()["code"] == "rate_limited"
    # Главный токен и /health без предела.
    assert all(client.get("/api/v2/recordings").status_code == 200 for _ in range(5))


def test_rate_limiter_refills():
    limiter = RateLimiter(per_minute=60)
    for _ in range(60):
        assert limiter.check("k", now=0.0) == 0
    assert limiter.check("k", now=0.0) > 0
    assert limiter.check("k", now=2.0) == 0
    assert RateLimiter(per_minute=0).check("k") == 0


# --- OPS-5: резервная копия ---


def test_backup_creates_consistent_copy(client, monkeypatch):
    upload(client)
    monkeypatch.setenv("MAS_BACKUP_KEEP", "2")
    paths = [client.post("/api/v2/admin/backup").json()["path"] for _ in range(3)]
    copy = sqlite3.connect(paths[-1])
    assert copy.execute("SELECT COUNT(*) FROM recordings").fetchone()[0] == 1
    copy.close()
    backups = sorted((client.app.state.store.db_path.parent / "backups").glob("mas-*.db"))
    assert len(backups) <= 2


# --- NOTES-1, NOTES-2: шаблоны и длинные встречи ---


class FakeLLM:
    def __init__(self):
        self.calls: list[list[dict]] = []

    def post(self, url, headers, json, timeout, verify):  # noqa: A002
        self.calls.append(json["messages"])

        class Response:
            status_code = 200
            text = ""

            def json(self_inner):
                return {"choices": [{"message": {"content": f"## Итог {len(self.calls)}"}}]}

        return Response()


def segments(count: int, length: int = 50) -> list[dict]:
    return [{"channel": "mic" if i % 2 else "system", "start": float(i), "text": "слово " * (length // 6)} for i in range(count)]


def test_template_and_speakers_reach_prompt():
    llm = FakeLLM()
    config = LLMConfig(base_url="http://x", model="m", api_key="k")
    generate_note(segments(3), "Звонок", config=config, client=llm, template="call", speakers={"mic": "Оператор", "system": "Клиент"})
    system, user = llm.calls[0]
    assert "телефонному звонку" in system["content"]
    assert "Оператор:" in user["content"] and "Клиент:" in user["content"]


def test_long_meeting_is_summarized_by_parts(monkeypatch):
    monkeypatch.setenv("MAS_LLM_MAX_CHARS", "2000")
    llm = FakeLLM()
    config = LLMConfig(base_url="http://x", model="m", api_key="k")
    result = generate_note(segments(200), "Длинная", config=config, client=llm)
    assert len(llm.calls) >= 3
    final_user = llm.calls[-1][1]["content"]
    assert "черновые заметки" in final_user and "### Часть 1" in final_user
    assert result.startswith("## Итог")
    assert all(len(part) <= 2000 for part in split_lines(["a" * 100] * 50, 2000))


def test_note_template_api(client, monkeypatch):
    captured = {}

    def fake(segments_, title, **kwargs):
        captured.update(kwargs)
        return "## Заметки"

    monkeypatch.setenv("MAS_LLM_API_KEY", "key")
    monkeypatch.setattr(processing, "generate_note", fake)
    templates = client.get("/api/v2/note-templates").json()
    assert {item["id"] for item in templates["items"]} == {"meeting", "call", "interview"}
    recording_id = upload(client, source="telephony", speakers=json.dumps({"mic": "Оператор", "system": "Клиент"}))
    assert captured["template"] == "call"  # звонок по умолчанию
    assert captured["speakers"]["mic"] == "Оператор"
    client.post(f"/api/v2/recordings/{recording_id}/note", json={"template": "interview"})
    client.app.state.processor.drain()
    assert captured["template"] == "interview"
    assert client.post(f"/api/v2/recordings/{recording_id}/note", json={"template": "poem"}).status_code == 422
    internal = client.post(f"/recordings/{recording_id}/note?template=meeting").json()
    assert internal["template"] == "meeting"


# --- UX-19: живой текст ---


def test_live_transcriber_produces_segments():
    live = LiveTranscriber(FakePool(), DEFAULT_MODEL_ID, 48000)
    for _ in range(60):
        live.feed("mic", np.full(4800, 0.1, dtype=np.float32))
    live.close()
    snapshot = live.snapshot()
    assert snapshot["segments"] and snapshot["segments"][0]["channel"] == "mic"
    assert snapshot["active"] is False


def test_live_text_endpoint(client):
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID, "live": True}).json()
    frame = np.full(4800, 3000, dtype="<i2").tobytes()
    for _ in range(60):
        client.post(f"/recordings/{created['id']}/chunk?channel=mic", content=frame)
    deadline = time.monotonic() + 5
    body = {}
    while time.monotonic() < deadline:
        body = client.get(f"/recordings/{created['id']}/live").json()
        if body["segments"]:
            break
        time.sleep(0.05)
    assert body["active"] is True and body["segments"]
    client.post(f"/recordings/{created['id']}/stop")
    assert client.get(f"/recordings/{created['id']}/live").json()["active"] is False


def test_live_text_lags_without_blocking(monkeypatch):
    from mas_sidecar import live as live_module

    monkeypatch.setattr(live_module, "MAX_BACKLOG_SECONDS", 0.05)

    class SlowPool(FakePool):
        def transcribe(self, *args):
            time.sleep(0.2)
            return super().transcribe(*args)

        def locked(self, provider):
            class Slow:
                def transcribe(self_inner, samples, rate, channel):
                    time.sleep(0.2)
                    return provider.transcribe(samples, rate, channel)

            return Slow()

    live = LiveTranscriber(SlowPool(), DEFAULT_MODEL_ID, 48000)
    started = time.monotonic()
    for _ in range(100):
        live.feed("mic", np.zeros(4800, dtype=np.float32))
    assert time.monotonic() - started < 0.5
    assert live.snapshot()["lagging"] is True
    live.close(timeout=10)


# --- TEL-10: согласие ---


def test_call_carries_consent_notice(client, monkeypatch):
    monkeypatch.setenv("MAS_CONSENT_NOTICE", "Скажите клиенту о записи.")
    body = client.post("/api/v2/calls", json={}).json()
    assert body["consent_notice"] == "Скажите клиенту о записи."
    started = [item for item in client.get("/api/v2/events?stream=false").json()["items"] if item["type"] == "call.started"]
    assert started[0]["data"]["consent_notice"] == "Скажите клиенту о записи."


def test_unused_imports_guard():
    assert notes_module.TEMPLATES and AsrSegment
