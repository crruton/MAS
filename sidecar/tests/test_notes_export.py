"""Тесты заметок, экспорта, миграций и новых эндпоинтов."""

from __future__ import annotations

import math
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mas_sidecar.export import safe_filename, stamp, to_markdown
from mas_sidecar.models import DEFAULT_MODEL_ID
from mas_sidecar.notes import (
    LLMConfig,
    NoteError,
    format_transcript,
    generate_note,
    tls_verify,
)
from mas_sidecar.server import create_app
from mas_sidecar.store import Store
from mas_sidecar.types import AsrResult, AsrSegment


# --- Заметки ---

def test_format_transcript_uses_speakers_and_timecodes():
    segments = [
        {"channel": "mic", "start": 0.0, "text": "привет"},
        {"channel": "system", "start": 65.0, "text": "здравствуйте"},
    ]
    text = format_transcript(segments)
    assert "[00:00] Вы: привет" in text
    assert "[01:05] Собеседник: здравствуйте" in text


def test_generate_note_requires_key(monkeypatch):
    monkeypatch.delenv("MAS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(NoteError, match="Нет ключа"):
        generate_note([{"channel": "mic", "start": 0, "text": "текст"}], "встреча")


def test_generate_note_requires_text():
    config = LLMConfig(base_url="http://x", model="m", api_key="k")
    with pytest.raises(NoteError, match="нет текста"):
        generate_note([], "встреча", config=config)


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def test_generate_note_success():
    config = LLMConfig(base_url="http://llm/v1", model="test-model", api_key="secret")
    fake = _FakeClient(
        _FakeResponse(200, {"choices": [{"message": {"content": "## Кратко\n\nВсё хорошо."}}]})
    )
    result = generate_note(
        [{"channel": "mic", "start": 0, "text": "обсудили план"}],
        "Планёрка",
        config=config,
        client=fake,
    )
    assert result.startswith("## Кратко")
    url, kwargs = fake.calls[0]
    assert url == "http://llm/v1/chat/completions"
    assert kwargs["json"]["model"] == "test-model"
    assert kwargs["headers"]["Authorization"] == "Bearer secret"
    assert "Планёрка" in kwargs["json"]["messages"][1]["content"]
    assert "verify" in kwargs


def test_tls_verify_uses_custom_ca_bundle(monkeypatch, tmp_path):
    bundle = tmp_path / "ca.pem"
    monkeypatch.setenv("MAS_LLM_CA_BUNDLE", str(bundle))
    assert tls_verify() == str(bundle)


def test_tls_verify_allows_explicit_insecure(monkeypatch):
    monkeypatch.delenv("MAS_LLM_CA_BUNDLE", raising=False)
    monkeypatch.setenv("MAS_LLM_INSECURE", "1")
    assert tls_verify() is False


def test_tls_verify_defaults_to_verification(monkeypatch):
    monkeypatch.delenv("MAS_LLM_CA_BUNDLE", raising=False)
    monkeypatch.delenv("MAS_LLM_INSECURE", raising=False)
    assert tls_verify() is not False


def test_generate_note_explains_certificate_error(monkeypatch):
    import httpx

    config = LLMConfig(base_url="http://llm/v1", model="m", api_key="k")

    class FailingClient:
        def post(self, url, **kwargs):
            raise httpx.ConnectError("CERTIFICATE_VERIFY_FAILED: unable to get local issuer")

    with pytest.raises(NoteError, match="MAS_LLM_CA_BUNDLE"):
        generate_note(
            [{"channel": "mic", "start": 0, "text": "x"}],
            "t",
            config=config,
            client=FailingClient(),
        )


def test_generate_note_maps_auth_error():
    config = LLMConfig(base_url="http://llm/v1", model="m", api_key="bad")
    fake = _FakeClient(_FakeResponse(401, text="unauthorized"))
    with pytest.raises(NoteError, match="отклонён"):
        generate_note([{"channel": "mic", "start": 0, "text": "x"}], "t", config=config, client=fake)


# --- Экспорт ---

def test_stamp_formats_minutes_and_seconds():
    assert stamp(0) == "00:00"
    assert stamp(65.9) == "01:05"
    assert stamp(-3) == "00:00"


def test_safe_filename_removes_invalid_characters():
    assert safe_filename('План: "Q4" / 2026', "abc12345") == "План-Q4-2026.md"
    assert safe_filename("", "abc12345") == "встреча-abc12345.md"


def test_to_markdown_contains_note_and_transcript():
    from mas_sidecar.store import Recording

    recording = Recording("abc", "Встреча", 1700000000.0, 65.0, "done", "small", None, {})
    segments = [{"channel": "mic", "start": 0.0, "text": "привет"}]
    text = to_markdown(recording, segments, "## Кратко\n\nКоротко.")
    assert text.startswith("# Встреча")
    assert "## Заметки" in text
    assert "**00:00 · Вы:** привет" in text


# --- Миграции и аудио ---

def test_store_migrations_and_reopen(tmp_path):
    path = tmp_path / "mas.db"
    store = Store(path, tmp_path / "audio")
    assert store.schema_version == 4
    recording = store.create_recording("Миграции", "small")
    store.save_note(recording.id, "заметка")
    store.close()

    reopened = Store(path, tmp_path / "audio")
    assert reopened.schema_version == 4
    assert reopened.get_recording(recording.id) is not None
    assert reopened.get_note(recording.id) == "заметка"
    reopened.close()


def test_store_saves_and_loads_audio(tmp_path):
    store = Store(tmp_path / "mas.db", tmp_path / "audio")
    recording = store.create_recording("Аудио", "small")
    samples = np.zeros(48000, dtype=np.float32)
    store.save_audio(recording.id, "mic", samples, 48000)

    loaded = store.load_audio(recording.id, "mic")
    assert loaded is not None
    data, rate = loaded
    assert rate == 48000
    assert data.size == 48000
    assert store.list_audio_channels(recording.id) == ["mic"]

    store.delete_recording(recording.id)
    assert store.list_audio_channels(recording.id) == []
    store.close()


def test_channel_writer_streams_to_disk(tmp_path):
    """Писатель канала не держит звук в памяти и считает уровень сигнала."""
    from mas_sidecar.store import ChannelWriter, scan_audio

    path = tmp_path / "channel.wav"
    writer = ChannelWriter(path, 10)
    writer.write(np.full(10, 0.5, dtype=np.float32))
    assert writer.samples == 10
    assert writer.duration == pytest.approx(1.0)
    assert writer.rms_dbfs == pytest.approx(20 * math.log10(0.5), abs=0.2)

    writer.write(np.zeros(10, dtype=np.float32))
    writer.close()

    info = scan_audio(path)
    assert info.samples == 20
    assert info.sample_rate == 10
    assert info.duration == pytest.approx(2.0)
    assert info.rms_dbfs == pytest.approx(20 * math.log10(0.5 / math.sqrt(2)), abs=0.2)


def test_iter_audio_blocks_reads_with_overlap(tmp_path):
    """Блоки читаются по одному и не повторяют уже принятый отрезок."""
    from mas_sidecar.store import iter_audio_blocks

    store = Store(tmp_path / "mas.db", tmp_path / "audio")
    recording = store.create_recording("Блоки", "small")
    store.save_audio(recording.id, "mic", np.zeros(100, dtype=np.float32), 10)
    path = store.audio_path(recording.id, "mic")

    blocks = list(iter_audio_blocks(path, block_seconds=5, overlap_seconds=2))

    assert [block.samples.size for block in blocks] == [70, 50]
    assert [(block.keep_from, block.keep_to) for block in blocks] == [(0.0, 5.0), (5.0, 10.0)]
    store.close()


def test_chunks_are_written_before_stop(client, monkeypatch):
    """Кадры попадают в WAV сразу, а не копятся в памяти."""
    from mas_sidecar import processing as server_module

    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: _fake_provider())

    created = client.post("/recordings", json={"model_id": "small", "title": "Поток"}).json()
    recording_id = created["id"]
    client.post(
        f"/recordings/{recording_id}/chunk?channel=mic",
        content=np.zeros(4800, dtype=np.int16).tobytes(),
    )

    store = client.app.state.store
    assert store.audio_path(recording_id, "mic").exists()
    assert client.app.state.writers[recording_id]["mic"].samples == 4800

    client.post(f"/recordings/{recording_id}/stop")
    assert recording_id not in client.app.state.writers
    assert _wait_done(client, recording_id)["status"] == "done"


def test_silent_channel_is_not_sent_to_model(client, monkeypatch):
    """Тихий канал не тратит время модели, но его WAV остаётся."""
    from mas_sidecar import processing as server_module

    calls: list[str] = []

    class FakeProvider:
        def transcribe(self, samples, sample_rate, channel):
            calls.append(channel)
            segment = AsrSegment(text="речь", start=0.0, end=1.0, channel=channel)
            return AsrResult(channel=channel, segments=[segment], model_id="fake")

        def release(self):
            pass

    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: FakeProvider())

    created = client.post("/recordings", json={"model_id": "small", "title": "Тишина"}).json()
    recording_id = created["id"]
    total = 48000 * 6
    speech = (np.sin(np.arange(total) / 48000 * 2 * np.pi * 220) * 8000).astype(np.int16)
    client.post(
        f"/recordings/{recording_id}/chunk?channel=system",
        content=np.zeros(total, dtype=np.int16).tobytes(),
    )
    client.post(f"/recordings/{recording_id}/chunk?channel=mic", content=speech.tobytes())

    client.post(f"/recordings/{recording_id}/stop")
    body = _wait_done(client, recording_id)

    assert body["status"] == "done"
    assert calls == ["mic"]
    assert body["has_audio"] is True


def test_silent_meeting_does_not_load_provider(client, monkeypatch):
    """Если оба канала тихие, модель не загружается."""
    from mas_sidecar import processing as server_module

    def unexpected(*args, **kwargs):
        raise AssertionError("провайдер не нужен для тихой встречи")

    monkeypatch.setattr(server_module, "create_provider", unexpected)

    created = client.post("/recordings", json={"model_id": "small", "title": "Тишина"}).json()
    recording_id = created["id"]
    silence = np.zeros(48000 * 6, dtype=np.int16).tobytes()
    client.post(f"/recordings/{recording_id}/chunk?channel=mic", content=silence)
    client.post(f"/recordings/{recording_id}/chunk?channel=system", content=silence)

    client.post(f"/recordings/{recording_id}/stop")
    body = _wait_done(client, recording_id)

    assert body["status"] == "done"
    assert body["segments"] == []


def test_transcription_splits_audio_into_blocks(client, monkeypatch):
    """Длинный канал идёт блоками, тайминги сдвигаются на начало блока."""
    from mas_sidecar import processing as server_module

    monkeypatch.setattr(server_module, "BLOCK_SECONDS", 0.4)
    monkeypatch.setattr(server_module, "BLOCK_OVERLAP_SECONDS", 0.1)

    class FakeProvider:
        def transcribe(self, samples, sample_rate, channel):
            segment = AsrSegment(text="блок", start=0.0, end=0.2, channel=channel)
            return AsrResult(channel=channel, segments=[segment], model_id="fake")

        def release(self):
            pass

    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: FakeProvider())

    created = client.post("/recordings", json={"model_id": "small", "title": "Блоки"}).json()
    recording_id = created["id"]
    total = 48000
    speech = (np.sin(np.arange(total) / 48000 * 2 * np.pi * 220) * 8000).astype(np.int16)
    client.post(f"/recordings/{recording_id}/chunk?channel=mic", content=speech.tobytes())

    client.post(f"/recordings/{recording_id}/stop")
    body = _wait_done(client, recording_id)

    assert body["status"] == "done"
    assert [round(item["start"], 2) for item in body["segments"]] == [0.0, 0.4, 0.8]


def test_store_replace_segments_updates_search(tmp_path):
    store = Store(tmp_path / "mas.db", tmp_path / "audio")
    recording = store.create_recording("Повтор", "small")
    store.add_segments(recording.id, [AsrSegment(text="старый текст", start=0, end=1, channel="mic")])
    store.replace_segments(recording.id, [AsrSegment(text="новый текст", start=0, end=1, channel="mic")])
    assert store.search("старый") == []
    assert len(store.search("новый")) == 1
    store.close()


# --- HTTP: новые эндпоинты ---

@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as test_client:
        # Внутренние эндпоинты требуют главный токен (ADR 0016).
        token = (tmp_path / "api-token").read_text(encoding="utf-8").strip()
        test_client.headers["Authorization"] = f"Bearer {token}"
        yield test_client


def _fake_provider(segments_by_channel=None):
    class FakeProvider:
        def transcribe(self, samples, sample_rate, channel):
            segments = (segments_by_channel or {}).get(channel)
            if segments is None:
                segments = [AsrSegment(text="тестовая речь", start=0.0, end=1.0, channel=channel)]
            return AsrResult(channel=channel, segments=list(segments), model_id="fake")

    return FakeProvider()


def test_config_reports_protocol_and_no_secrets(client, monkeypatch):
    monkeypatch.setenv("MAS_LLM_API_KEY", "super-secret")
    body = client.get("/config").json()
    assert body["protocol"] == 3
    assert body["llm"]["configured"] is True
    assert body["llm"]["key_source"] == "MAS_LLM_API_KEY"
    assert "super-secret" not in str(body)


def test_rename_recording(client):
    created = client.post("/recordings", json={"title": "старое", "model_id": DEFAULT_MODEL_ID}).json()
    response = client.patch(f"/recordings/{created['id']}", json={"title": "новое"})
    assert response.status_code == 200
    assert client.get(f"/recordings/{created['id']}").json()["title"] == "новое"


def test_note_endpoint_requires_key(client, monkeypatch):
    monkeypatch.delenv("MAS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID}).json()
    client.app.state.store.add_segments(
        created["id"], [AsrSegment(text="текст", start=0, end=1, channel="mic")]
    )
    response = client.post(f"/recordings/{created['id']}/note")
    assert response.status_code == 503


def test_note_endpoint_saves_markdown(client, monkeypatch):
    from mas_sidecar import processing as server_module

    monkeypatch.setenv("MAS_LLM_API_KEY", "key")
    monkeypatch.setattr(server_module, "generate_note", lambda *a, **k: "## Итоги\n\nГотово.")
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID}).json()
    client.app.state.store.add_segments(
        created["id"], [AsrSegment(text="текст", start=0, end=1, channel="mic")]
    )
    response = client.post(f"/recordings/{created['id']}/note")
    assert response.status_code == 200
    assert response.json()["note"].startswith("## Итоги")
    assert client.get(f"/recordings/{created['id']}").json()["note"].startswith("## Итоги")


def _wait_done(client, recording_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/recordings/{recording_id}").json()
        if body.get("status") in {"done", "failed"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"Запись {recording_id} не завершилась за {timeout} с")


def test_stop_saves_audio_and_auto_note(client, monkeypatch):
    from mas_sidecar import processing as server_module

    monkeypatch.setenv("MAS_LLM_API_KEY", "key")
    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: _fake_provider())
    monkeypatch.setattr(server_module, "generate_note", lambda *a, **k: "## Кратко\n\nИтог.")

    created = client.post("/recordings", json={"model_id": "small", "title": "Авто"}).json()
    silence = np.zeros(4800, dtype=np.int16).tobytes()
    client.post(f"/recordings/{created['id']}/chunk?channel=mic", content=silence)
    response = client.post(f"/recordings/{created['id']}/stop")
    assert response.status_code == 200
    assert response.json()["status"] in {"processing", "transcribing", "done"}

    body = _wait_done(client, created["id"])
    assert body["status"] == "done"
    assert body["note"].startswith("## Кратко")
    assert body["has_audio"] is True


def test_stop_does_not_wait_for_transcription(client, monkeypatch):
    from mas_sidecar import processing as server_module

    class SlowProvider:
        def transcribe(self, samples, sample_rate, channel):
            time.sleep(1.0)
            return _fake_provider().transcribe(samples, sample_rate, channel)

    monkeypatch.setenv("MAS_LLM_API_KEY", "key")
    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: SlowProvider())
    monkeypatch.setattr(server_module, "generate_note", lambda *a, **k: "## Итог")

    created = client.post("/recordings", json={"model_id": "small", "title": "Фон"}).json()
    client.post(f"/recordings/{created['id']}/chunk?channel=mic", content=b"\x00\x00" * 100)
    started = time.monotonic()
    response = client.post(f"/recordings/{created['id']}/stop")
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 0.9
    assert response.json()["status"] in {"processing", "transcribing"}
    assert _wait_done(client, created["id"])["status"] == "done"


def test_background_export_writes_daily_markdown(client, monkeypatch, tmp_path):
    from mas_sidecar import processing as server_module

    export_dir = tmp_path / "desktop" / "MAS"
    monkeypatch.setenv("MAS_EXPORT_DIR", str(export_dir))
    monkeypatch.setenv("MAS_LLM_API_KEY", "key")
    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: _fake_provider())
    monkeypatch.setattr(server_module, "generate_note", lambda *a, **k: "## Итоги\n\nГотово.")

    created = client.post("/recordings", json={"model_id": "small", "title": "Экспорт дня"}).json()
    client.post(f"/recordings/{created['id']}/chunk?channel=mic", content=b"\x00\x00" * 100)
    client.post(f"/recordings/{created['id']}/stop")
    assert _wait_done(client, created["id"])["status"] == "done"

    files = list(export_dir.rglob("*.md"))
    assert len(files) == 1
    assert len(files[0].parent.name) == 10
    text = files[0].read_text(encoding="utf-8")
    assert "## Итоги" in text
    assert "тестовая речь" in text


def test_retranscribe_uses_saved_audio(client, monkeypatch):
    from mas_sidecar import processing as server_module

    created = client.post("/recordings", json={"model_id": "small", "title": "Повтор"}).json()
    store = client.app.state.store
    store.save_audio(created["id"], "mic", np.zeros(48000, dtype=np.float32), 48000)
    store.add_segments(created["id"], [AsrSegment(text="старое", start=0, end=1, channel="mic")])

    new_segments = {"mic": [AsrSegment(text="новое", start=0.0, end=1.0, channel="mic")]}
    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: _fake_provider(new_segments))

    # Повторная расшифровка — задание (REL-5): ответ сразу, текст после очереди.
    response = client.post(f"/recordings/{created['id']}/retranscribe", json={"model_id": "small"})
    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    body = _wait_done(client, created["id"])
    assert body["segments"][0]["text"] == "новое"
    assert store.search("старое") == []


def test_retranscribe_without_audio_conflicts(client):
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID}).json()
    response = client.post(f"/recordings/{created['id']}/retranscribe", json={})
    assert response.status_code == 409


def test_export_markdown(client):
    created = client.post("/recordings", json={"model_id": DEFAULT_MODEL_ID, "title": "Экспорт"}).json()
    client.app.state.store.add_segments(
        created["id"], [AsrSegment(text="текст встречи", start=0, end=1, channel="mic")]
    )
    client.app.state.store.save_note(created["id"], "## Итоги")
    response = client.get(f"/recordings/{created['id']}/export.md")
    assert response.status_code == 200
    assert "text/markdown" in response.headers["content-type"]
    assert "attachment" in response.headers["content-disposition"]
    assert "# Экспорт" in response.text
    assert "## Итоги" in response.text
    assert "текст встречи" in response.text
