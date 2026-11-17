"""Тесты API v2, доступа, очереди, вебхуков, звонков и восстановления.

Модель подменяется заглушкой: тесты проверяют контракт, а не распознавание.
"""

from __future__ import annotations

import io
import json
import socket
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mas_sidecar import processing
from mas_sidecar.models import DEFAULT_MODEL_ID, get_model
from mas_sidecar.server import create_app
from mas_sidecar.store import Store, fts_query
from mas_sidecar.types import AsrResult, AsrSegment
from mas_sidecar.webhooks import WebhookDispatcher, sign, verify


class FakeProvider:
    def __init__(self, text: str = "тестовая речь") -> None:
        self.text = text

    def transcribe(self, samples, sample_rate, channel):
        duration = max(0.1, len(samples) / sample_rate)
        return AsrResult(
            channel=channel,
            # Каналы не пересекаются по времени: merge_channels их не сливает.
            segments=[AsrSegment(text=f"{self.text} {channel}", start=0.0 if channel == "mic" else 0.5,
                                 end=0.4 if channel == "mic" else min(0.9, duration), channel=channel, language="ru")],
            language="ru",
            model_id=DEFAULT_MODEL_ID,
        )

    def release(self) -> None:
        pass


class FakePool:
    def __init__(self) -> None:
        self.provider = FakeProvider()

    def acquire(self, model_id):
        return self.provider, get_model(model_id)

    def locked(self, provider):
        return provider

    def transcribe(self, provider, samples, sample_rate, channel):
        return provider.transcribe(samples, sample_rate, channel)

    def lease(self):
        pass

    def unlease(self):
        pass

    def touch(self):
        pass

    loaded_model = None


def wav_bytes(seconds: float = 1.0, rate: int = 16000, channels: int = 1, freq: float = 220.0) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    tone = (0.3 * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")
    if channels == 2:
        other = (0.3 * np.sin(2 * np.pi * freq * 2 * t) * 32767).astype("<i2")
        tone = np.stack([tone, other], axis=1).reshape(-1)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(tone.tobytes())
    return buffer.getvalue()


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(processing, "create_provider", lambda *a, **k: FakeProvider())
    monkeypatch.delenv("MAS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    # Очередь выполняется вручную через drain(): тесты детерминированы.
    application = create_app(tmp_path, start_workers=False)
    application.state.pool = FakePool()
    return application


@pytest.fixture()
def client(app, tmp_path):
    with TestClient(app) as test_client:
        test_client.token = (tmp_path / "api-token").read_text(encoding="utf-8").strip()
        test_client.headers["Authorization"] = f"Bearer {test_client.token}"
        yield test_client


def drain(client) -> None:
    client.app.state.processor.drain()


# --- SEC: доступ ----------------------------------------------------------


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/recordings"),
        ("get", "/recordings/abc"),
        ("get", "/search?q=x"),
        ("get", "/config"),
        ("get", "/models"),
        ("post", "/recordings"),
        ("delete", "/recordings/abc"),
        ("get", "/api/v2/recordings"),
        ("get", "/api/v2/events?stream=false"),
        ("get", "/api/v1/health"),
    ],
)
def test_data_endpoints_require_key(app, method, path):
    with TestClient(app) as anonymous:
        response = getattr(anonymous, method)(path)
    assert response.status_code == 401


def test_health_and_pwa_are_public(app):
    with TestClient(app) as anonymous:
        assert anonymous.get("/health").status_code == 200
        assert "data_dir" not in anonymous.get("/health").json()
        assert anonymous.get("/app/").status_code == 200


def test_foreign_host_is_rejected(client):
    response = client.get("/api/v2/recordings", headers={"Host": "evil.example"})
    assert response.status_code == 421
    assert response.headers["content-type"].startswith("application/problem+json")
    assert client.get("/health", headers={"Host": "127.0.0.1:8765"}).status_code == 200


def test_allowed_hosts_extend_list(tmp_path, monkeypatch):
    monkeypatch.setenv("MAS_ALLOWED_HOSTS", "testserver,mas.example.ts.net")
    with TestClient(create_app(tmp_path, start_workers=False)) as anonymous:
        assert anonymous.get("/health", headers={"Host": "mas.example.ts.net"}).status_code == 200


def test_scoped_key_is_limited(client):
    created = client.post("/api/v2/keys", json={"name": "crm", "scopes": ["recordings:read"]})
    assert created.status_code == 201
    key = created.json()["key"]
    assert key.startswith("mas_")
    headers = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/v2/recordings", headers=headers).status_code == 200
    denied = client.post("/api/v2/webhooks", headers=headers, json={"url": "https://example.com/hook"})
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"
    # Внутренние эндпоинты оболочки — только admin.
    assert client.get("/recordings", headers=headers).status_code == 403
    # Значение ключа не хранится и не возвращается списком.
    listed = client.get("/api/v2/keys").json()["items"]
    assert listed[0]["name"] == "crm" and "key" not in listed[0]
    assert key not in (client.app.state.store.db_path.read_bytes().decode("latin-1"))
    key_id = created.json()["id"]
    assert client.delete(f"/api/v2/keys/{key_id}").status_code == 204
    assert client.get("/api/v2/recordings", headers=headers).status_code == 401


def test_transcribe_scope_opens_v1(client):
    key = client.post("/api/v2/keys", json={"name": "voice", "scopes": ["transcribe"]}).json()["key"]
    response = client.get("/api/v1/health", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200
    assert client.get("/api/v2/recordings", headers={"Authorization": f"Bearer {key}"}).status_code == 403


def test_internal_error_hides_details(client, monkeypatch):
    store = client.app.state.store

    def broken(*_args, **_kwargs):
        raise RuntimeError("секретная подробность")

    monkeypatch.setattr(store, "list_recordings", broken)
    with TestClient(client.app, raise_server_exceptions=False) as raw:
        response = raw.get("/recordings", headers={"Authorization": f"Bearer {client.token}"})
    assert response.status_code == 500
    assert "секретная" not in response.text


def test_upload_size_limit(client, monkeypatch):
    monkeypatch.setenv("MAS_MAX_UPLOAD_MB", "1")
    big = b"\x00" * (1024 * 1024 + 10)
    response = client.post("/api/v2/recordings", files={"file": ("big.raw", big, "application/octet-stream")})
    assert response.status_code == 413
    response = client.post("/v1/audio/transcriptions", files={"file": ("big.raw", big, "application/octet-stream")})
    assert response.status_code == 413


# --- REL: хранилище -------------------------------------------------------


def test_fts_query_escapes_operators(tmp_path):
    store = Store(tmp_path / "s.db", tmp_path / "audio")
    recording = store.create_recording("Поиск", "small")
    store.add_segments(recording.id, [AsrSegment(text="обсудили бюджет проекта", start=0, end=1, channel="mic")])
    assert fts_query('"бюджет') == '"бюджет"*'
    assert len(store.search('"бюджет')) == 1
    assert len(store.search("бюджет (")) == 1
    assert len(store.search("бюджет OR")) == 0  # OR — обычное слово, не оператор
    assert len(store.search("бюдж")) == 1
    assert store.search("***") == []
    store.close()


def test_store_is_thread_safe(tmp_path):
    store = Store(tmp_path / "t.db", tmp_path / "audio")
    errors: list[Exception] = []

    def worker(index: int) -> None:
        try:
            for step in range(40):
                recording = store.create_recording(f"r{index}-{step}", "small")
                store.add_segments(recording.id, [AsrSegment(text=f"слово{index}", start=0, end=1, channel="mic")])
                store.set_status(recording.id, "done")
                store.list_recordings(10)
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(store.list_recordings(500)) == 240
    store.close()


# --- API v2: записи и задания ---------------------------------------------


def test_create_recording_from_file_and_complete(client):
    response = client.post(
        "/api/v2/recordings",
        data={"title": "Звонок", "source": "telephony", "external_id": "pbx-1", "metadata": json.dumps({"from": "+7900"})},
        files={"file": ("call.wav", wav_bytes(1.5), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    recording_id = body["recording"]["id"]
    assert body["recording"]["status"] == "queued"
    assert body["job"]["type"] == "transcribe"
    drain(client)
    detail = client.get(f"/api/v2/recordings/{recording_id}?include=segments").json()
    assert detail["status"] == "done"
    assert detail["source"] == "telephony"
    assert detail["external_id"] == "pbx-1"
    assert detail["metadata"] == {"from": "+7900"}
    assert detail["segments"][0]["text"].startswith("тестовая речь")
    job = client.get(f"/api/v2/jobs/{body['job']['id']}").json()
    assert job["status"] == "done"


def test_two_channel_upload(client):
    response = client.post(
        "/api/v2/recordings",
        files={"mic": ("op.wav", wav_bytes(1.0), "audio/wav"), "system": ("cl.wav", wav_bytes(1.0, freq=330), "audio/wav")},
    )
    assert response.status_code == 202
    drain(client)
    recording_id = response.json()["recording"]["id"]
    transcript = client.get(f"/api/v2/recordings/{recording_id}/transcript").json()
    assert {item["channel"] for item in transcript["segments"]} == {"mic", "system"}


def test_split_stereo(client):
    response = client.post(
        "/api/v2/recordings",
        data={"split_stereo": "true", "speakers": json.dumps({"mic": "Оператор", "system": "Клиент"})},
        files={"file": ("stereo.wav", wav_bytes(1.0, channels=2), "audio/wav")},
    )
    assert response.status_code == 202
    drain(client)
    recording_id = response.json()["recording"]["id"]
    txt = client.get(f"/api/v2/recordings/{recording_id}/transcript?format=txt").text
    assert "Оператор:" in txt and "Клиент:" in txt
    assert client.get(f"/api/v2/recordings/{recording_id}/audio/mic").status_code == 200


def test_transcript_formats(client):
    recording_id = client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["recording"]["id"]
    drain(client)
    assert "-->" in client.get(f"/api/v2/recordings/{recording_id}/transcript?format=srt").text
    assert client.get(f"/api/v2/recordings/{recording_id}/transcript?format=vtt").text.startswith("WEBVTT")
    assert "#" in client.get(f"/api/v2/recordings/{recording_id}/transcript?format=md").text
    assert client.get(f"/api/v2/recordings/{recording_id}/transcript?format=doc").status_code == 422


def test_list_filters_and_cursor(client):
    ids = []
    for index in range(5):
        response = client.post(
            "/api/v2/recordings",
            data={"external_id": f"ext-{index}", "source": "api" if index % 2 else "telephony"},
            files={"file": ("a.wav", wav_bytes(0.5), "audio/wav")},
        )
        ids.append(response.json()["recording"]["id"])
    page = client.get("/api/v2/recordings?limit=2").json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    second = client.get(f"/api/v2/recordings?limit=2&cursor={page['next_cursor']}").json()
    assert {item["id"] for item in page["items"]}.isdisjoint({item["id"] for item in second["items"]})
    assert len(client.get("/api/v2/recordings?source=telephony").json()["items"]) == 3
    assert client.get("/api/v2/recordings?external_id=ext-3").json()["items"][0]["id"] == ids[3]
    bad = client.get("/api/v2/recordings?status=nope")
    assert bad.status_code == 400 and bad.json()["code"] == "bad_request"


def test_patch_and_delete(client):
    recording_id = client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["recording"]["id"]
    drain(client)
    patched = client.patch(f"/api/v2/recordings/{recording_id}", json={"title": " Новое ", "metadata": {"crm": 7}}).json()
    assert patched["title"] == "Новое" and patched["metadata"] == {"crm": 7}
    assert client.delete(f"/api/v2/recordings/{recording_id}").status_code == 204
    missing = client.get(f"/api/v2/recordings/{recording_id}")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"


def test_idempotency_key(client):
    headers = {"Idempotency-Key": "pbx-call-42"}
    first = client.post("/api/v2/recordings", headers=headers, files={"file": ("a.wav", wav_bytes(), "audio/wav")})
    second = client.post("/api/v2/recordings", headers=headers, files={"file": ("a.wav", wav_bytes(), "audio/wav")})
    assert first.json()["recording"]["id"] == second.json()["recording"]["id"]
    assert second.headers.get("Idempotent-Replay") == "true"
    assert len(client.get("/api/v2/recordings").json()["items"]) == 1


def test_retranscribe_and_note_jobs(client, monkeypatch):
    recording_id = client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["recording"]["id"]
    drain(client)
    assert client.post(f"/api/v2/recordings/{recording_id}/note").status_code == 503
    monkeypatch.setenv("MAS_LLM_API_KEY", "key")
    monkeypatch.setattr(processing, "generate_note", lambda *a, **k: "## Итоги\n\nГотово.")
    job = client.post(f"/api/v2/recordings/{recording_id}/note").json()["job"]
    assert job["type"] == "note"
    drain(client)
    assert client.get(f"/api/v2/recordings/{recording_id}/note").json()["note"].startswith("## Итоги")
    retr = client.post(f"/api/v2/recordings/{recording_id}/retranscribe", json={"model": "gigaam-v3-e2e-rnnt"})
    assert retr.status_code == 202
    drain(client)
    assert client.get(f"/api/v2/recordings/{recording_id}").json()["model_id"] == "gigaam-v3-e2e-rnnt"


def test_compressed_without_ffmpeg_is_415(client, monkeypatch):
    monkeypatch.setenv("MAS_FFMPEG", "/nonexistent/ffmpeg")
    response = client.post("/api/v2/recordings", files={"file": ("a.mp3", b"ID3" + b"\x00" * 100, "audio/mpeg")})
    assert response.status_code == 415
    assert response.json()["code"] == "unsupported_media"
    assert client.get("/api/v2/recordings").json()["items"] == []


def test_audio_url_requires_allowlist(client, monkeypatch):
    response = client.post("/api/v2/recordings", json={"audio_url": "https://records.example.com/a.wav"})
    assert response.status_code == 400
    assert "MAS_FETCH_ALLOW" in response.json()["detail"]
    monkeypatch.setenv("MAS_FETCH_ALLOW", "localhost,127.0.0.1")
    response = client.post("/api/v2/recordings", json={"audio_url": "http://127.0.0.1:9/a.wav"})
    assert response.status_code == 400
    assert "внутреннюю сеть" in response.json()["detail"]


def test_audio_url_downloads_in_background(client, monkeypatch):
    payload = wav_bytes(1.0)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("MAS_FETCH_ALLOW", "127.0.0.1")
        monkeypatch.setenv("MAS_FETCH_ALLOW_PRIVATE", "1")
        url = f"http://127.0.0.1:{server.server_address[1]}/call.wav"
        response = client.post("/api/v2/recordings", json={"audio_url": url, "source": "telephony", "external_id": "m-1"})
        assert response.status_code == 202, response.text
        assert response.json()["job"]["type"] == "fetch"
        drain(client)
        detail = client.get(f"/api/v2/recordings/{response.json()['recording']['id']}").json()
        assert detail["status"] == "done", detail
        assert detail["has_audio"] is True
    finally:
        server.shutdown()


def test_v2_validation_is_problem_json(client):
    response = client.post("/api/v2/webhooks", json={"url": "ftp://x", "events": ["nope"]})
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["errors"]


# --- События и SSE --------------------------------------------------------


def test_events_poll_and_types(client):
    recording_id = client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["recording"]["id"]
    drain(client)
    events = client.get("/api/v2/events?stream=false").json()["items"]
    types = [item["type"] for item in events]
    assert "recording.created" in types and "recording.completed" in types
    completed = [item for item in events if item["type"] == "recording.completed"][0]
    assert completed["data"]["recording"]["id"] == recording_id
    assert completed["id"].startswith("evt_")
    after = client.get(f"/api/v2/events?stream=false&after={completed['id']}").json()["items"]
    assert all(item["id"] > completed["id"] for item in after)
    only = client.get("/api/v2/events?stream=false&types=recording.completed").json()["items"]
    assert {item["type"] for item in only} == {"recording.completed"}


def test_sse_stream(client):
    client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")})
    client.app.state.sse_once = True
    with client.stream("GET", f"/api/v2/events?token={client.token}", headers={"Authorization": ""}) as response:
        assert response.status_code == 200
        text = "".join(response.iter_text())
    assert "event: recording.created" in text
    assert "id: evt_" in text


# --- Вебхуки --------------------------------------------------------------


class Receiver:
    def __init__(self, fail_first: int = 0) -> None:
        self.calls: list[tuple[dict, bytes]] = []
        self.fail_first = fail_first
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.calls.append(({k.lower(): v for k, v in self.headers.items()}, body))
                code = 500 if len(receiver.calls) <= receiver.fail_first else 200
                self.send_response(code)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"

    def close(self) -> None:
        self.server.shutdown()


def test_webhook_signed_delivery(client):
    receiver = Receiver()
    try:
        hook = client.post("/api/v2/webhooks", json={"url": receiver.url, "events": ["recording.completed"]}).json()
        assert hook["secret"].startswith("whsec_")
        assert "secret" not in client.get(f"/api/v2/webhooks/{hook['id']}").json()
        client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")})
        drain(client)
        client.app.state.dispatcher.run_once()
        assert len(receiver.calls) == 1
        headers, body = receiver.calls[0]
        assert headers["x-mas-event"] == "recording.completed"
        assert verify(hook["secret"], headers["x-mas-timestamp"], body, headers["x-mas-signature"])
        assert json.loads(body)["data"]["recording"]["status"] == "done"
        deliveries = client.get(f"/api/v2/webhooks/{hook['id']}/deliveries").json()["items"]
        assert deliveries[0]["status"] == "delivered"
    finally:
        receiver.close()


def test_webhook_retries_then_succeeds(client):
    receiver = Receiver(fail_first=1)
    try:
        dispatcher = client.app.state.dispatcher
        dispatcher.backoff = (0.0, 0.0)
        hook = client.post("/api/v2/webhooks", json={"url": receiver.url}).json()
        client.post(f"/api/v2/webhooks/{hook['id']}/test")
        dispatcher.run_once()
        dispatcher.run_once()
        assert len(receiver.calls) == 2
        delivery = client.get(f"/api/v2/webhooks/{hook['id']}/deliveries").json()["items"][0]
        assert delivery["status"] == "delivered" and delivery["attempts"] == 2
    finally:
        receiver.close()


def test_webhook_gives_up(client):
    dispatcher = client.app.state.dispatcher
    dispatcher.backoff = (0.0,)
    hook = client.post("/api/v2/webhooks", json={"url": "http://127.0.0.1:9/never"}).json()
    client.post(f"/api/v2/webhooks/{hook['id']}/test")
    dispatcher.run_once()
    dispatcher.run_once()
    delivery = client.get(f"/api/v2/webhooks/{hook['id']}/deliveries").json()["items"][0]
    assert delivery["status"] == "failed" and delivery["attempts"] == 2
    assert client.patch(f"/api/v2/webhooks/{hook['id']}", json={"active": False}).json()["active"] is False


def test_signature_helpers():
    assert sign("s", "1", b"x").startswith("sha256=")
    assert not verify("s", "1", b"x", sign("s", "1", b"x"))  # метка времени устарела
    now = str(int(time.time()))
    assert verify("s", now, b"x", sign("s", now, b"x"))


# --- Звонки ---------------------------------------------------------------


def test_call_over_websocket_two_legs(client):
    created = client.post("/api/v2/calls", json={"external_id": "ast-1", "direction": "inbound", "from": "+79001112233", "to": "101"})
    assert created.status_code == 201, created.text
    body = created.json()
    call_id = body["call"]["id"]
    assert body["stream"]["operator"].endswith("leg=operator")
    assert body["recording"]["speakers"] == {"mic": "Оператор", "system": "Клиент"}
    assert body["recording"]["title"] == "Звонок +79001112233"
    pcm = (0.3 * np.sin(2 * np.pi * 220 * np.arange(8000) / 8000) * 32767).astype("<i2").tobytes()
    url = f"/api/v2/calls/{call_id}/stream?sample_rate=8000&token={client.token}"
    # Ноги идут одновременно, как в настоящем звонке.
    with client.websocket_connect(url + "&leg=operator") as operator, client.websocket_connect(url + "&leg=client") as other:
        for ws, leg in ((operator, "operator"), (other, "client")):
            ready = ws.receive_json()
            assert ready["type"] == "ready" and ready["leg"] == leg
        duplicate = client.websocket_connect(url + "&leg=operator")
        with duplicate as dup:
            assert dup.receive_json()["code"] == "conflict"
        for ws in (operator, other):
            ws.send_bytes(pcm)
            ws.send_bytes(pcm)
        for ws in (operator, other):
            ws.send_text(json.dumps({"type": "stop"}))
            message = ws.receive_json()
            while message["type"] != "closed":
                message = ws.receive_json()
            assert message["seconds"] == pytest.approx(2.0, abs=0.05)
    # После закрытия обеих ног звонок завершается сам (пауза 0 в тестах).
    state = client.get(f"/api/v2/calls/{call_id}").json()
    assert {item["state"] for item in state["legs"]} == {"closed"}
    drain(client)
    detail = client.get(f"/api/v2/recordings/{call_id}?include=segments").json()
    assert detail["status"] == "done"
    assert {item["channel"] for item in detail["segments"]} == {"mic", "system"}
    types = [item["type"] for item in client.get("/api/v2/events?stream=false").json()["items"]]
    assert types.index("call.started") < types.index("call.ended") < types.index("recording.completed")
    again = client.post(f"/api/v2/calls/{call_id}/end")
    assert again.status_code == 202


def test_call_explicit_end_without_audio_fails(client):
    call_id = client.post("/api/v2/calls", json={}).json()["call"]["id"]
    response = client.post(f"/api/v2/calls/{call_id}/end").json()
    assert response["status"] == "failed"
    assert client.get(f"/api/v2/recordings/{call_id}").json()["status"] == "failed"


def test_call_scope_and_unknown(client):
    key = client.post("/api/v2/keys", json={"name": "pbx", "scopes": ["calls:write"]}).json()["key"]
    headers = {"Authorization": f"Bearer {key}"}
    assert client.post("/api/v2/calls", json={}, headers=headers).status_code == 201
    assert client.post("/api/v2/calls/nope/end", headers=headers).status_code == 404
    with client.websocket_connect(f"/api/v2/calls/nope/stream?leg=operator&token={key}", headers={"Authorization": ""}) as ws:
        assert ws.receive_json()["code"] == "not_found"
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v2/calls/nope/stream?leg=operator&token=bad", headers={"Authorization": ""}) as ws:
            ws.receive_json()


def test_call_idempotency(client):
    headers = {"Idempotency-Key": "ast-77"}
    first = client.post("/api/v2/calls", json={"external_id": "ast-77"}, headers=headers).json()
    second = client.post("/api/v2/calls", json={"external_id": "ast-77"}, headers=headers).json()
    assert first["call"]["id"] == second["call"]["id"]


def test_call_over_audiosocket(app, tmp_path):
    from mas_sidecar.audiosocket import AudioSocketServer

    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + (tmp_path / "api-token").read_text().strip()
        server = AudioSocketServer(app.state.store, app.state.pool, calls=app.state.calls, port=0, idle_timeout=5.0)
        server.start()
        app.state.audiosocket = server
        try:
            body = client.post("/api/v2/calls", json={"external_id": "as-1"}).json()
            assert body["audiosocket"]["port"] == server.port
            sockets = []
            for leg in ("operator", "client"):
                sock = socket.create_connection(("127.0.0.1", server.port))
                sock.sendall(b"\x01\x00\x10" + bytes.fromhex(body["audiosocket"][leg].replace("-", "")))
                sockets.append(sock)
            frame = (np.zeros(320, dtype="<i2") + 1000).tobytes()  # 40 мс при 8 кГц
            for _ in range(25):
                for sock in sockets:
                    sock.sendall(b"\x10" + len(frame).to_bytes(2, "big") + frame)
            for sock in sockets:
                sock.sendall(b"\x00\x00\x00")
                sock.close()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                legs = client.get(f"/api/v2/calls/{body['call']['id']}").json()["legs"]
                if all(item["state"] == "closed" for item in legs) and client.get(f"/api/v2/recordings/{body['call']['id']}").json()["status"] != "recording":
                    break
                time.sleep(0.05)
            app.state.processor.drain()
            detail = client.get(f"/api/v2/recordings/{body['call']['id']}").json()
            assert detail["status"] == "done", detail
            assert set(detail["channels"]) == {"mic", "system"}
            assert detail["channels"]["mic"]["seconds"] == pytest.approx(1.0, abs=0.05)
            # Звонок не создал лишних записей «Звонок <uuid>».
            assert len(client.get("/api/v2/recordings").json()["items"]) == 1
        finally:
            server.close()


# --- Восстановление -------------------------------------------------------


def test_recovery_requeues_and_repairs(tmp_path, monkeypatch):
    monkeypatch.setattr(processing, "create_provider", lambda *a, **k: FakeProvider())
    store = Store(tmp_path / "mas.db", tmp_path / "audio")
    # 1. Запись прервана на середине: WAV без размера в заголовке.
    crashed = store.create_recording("Сбой", DEFAULT_MODEL_ID)
    writer = store.open_audio_writer(crashed.id, "mic", 16000)
    writer.write(np.full(16000, 0.2, dtype=np.float32))
    writer._wav._file.flush()  # имитация: процесс умер, close() не вызван
    # 2. Запись «в обработке», задания нет.
    stuck = store.create_recording("Застряла", DEFAULT_MODEL_ID)
    store.save_audio(stuck.id, "system", np.full(16000, 0.2, dtype=np.float32), 16000)
    store.set_status(stuck.id, "transcribing")
    # 3. Задание осталось running.
    running = store.create_job("note", stuck.id)
    store.claim_next_job()
    store.close()

    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + (tmp_path / "api-token").read_text().strip()
        assert client.app.state.store.get_job(running["id"])["status"] == "queued"
        client.app.state.processor.drain()
        assert client.get(f"/api/v2/recordings/{crashed.id}").json()["status"] == "done"
        assert client.get(f"/api/v2/recordings/{stuck.id}").json()["status"] == "done"
        assert client.get(f"/api/v2/recordings/{crashed.id}").json()["duration"] == pytest.approx(1.0, abs=0.01)


def test_delete_during_processing_leaves_no_orphans(client):
    recording_id = client.post("/api/v2/recordings", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["recording"]["id"]
    client.app.state.store.delete_recording(recording_id)
    drain(client)
    assert client.app.state.store.get_segments(recording_id) == []
    jobs = client.get(f"/api/v2/jobs?recording_id={recording_id}").json()["items"]
    assert jobs[0]["status"] == "failed" and "удалена" in jobs[0]["error"]


def test_internal_stop_uses_queue(client):
    created = client.post("/recordings", json={"title": "Окно", "model_id": DEFAULT_MODEL_ID}).json()
    pcm = (np.full(4800, 3000, dtype="<i2")).tobytes()
    for _ in range(10):
        assert client.post(f"/recordings/{created['id']}/chunk?channel=mic", content=pcm).status_code == 200
    stopped = client.post(f"/recordings/{created['id']}/stop").json()
    assert stopped["status"] == "processing" and stopped["job_id"]
    drain(client)
    detail = client.get(f"/recordings/{created['id']}").json()
    assert detail["status"] == "done" and detail["source"] == "desktop"


def test_stop_without_audio_fails_cleanly(client):
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID}).json()
    stopped = client.post(f"/recordings/{created['id']}/stop").json()
    assert stopped["status"] == "failed"


def test_prune_events_keeps_pending_deliveries(client):
    store = client.app.state.store
    old = store.add_event("ping", {"n": 1})
    kept = store.add_event("ping", {"n": 2})
    hook = store.create_webhook("http://127.0.0.1:9/x", ["ping"])
    store.enqueue_deliveries(kept["seq"], "ping")
    store._conn.execute("UPDATE events SET created_at = 0")
    store._conn.commit()
    processor = client.app.state.processor
    assert processor.maintenance(now=10**10) == 1
    assert processor.maintenance(now=10**10 + 1) == 0  # не чаще раза в сутки
    assert store.get_event(old["seq"]) is None
    assert store.get_event(kept["seq"]) is not None
    assert hook["id"]
