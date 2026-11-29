"""Тесты sidecar: реестр моделей, слияние каналов, хранилище, HTTP."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mas_sidecar.models import DEFAULT_MODEL_ID, get_model, list_models
from mas_sidecar.server import create_app
from mas_sidecar.store import Store
from mas_sidecar.types import AsrResult, AsrSegment, merge_channels

# --- Реестр моделей ---

def test_models_include_local_and_api():
    """В списке есть и локальные, и облачные модели."""
    models = list_models()
    kinds = {spec.kind for spec in models}
    assert kinds == {"local", "api"}


def test_default_model_is_local():
    """Модель по умолчанию локальная: приватность важнее качества."""
    assert get_model(DEFAULT_MODEL_ID).kind == "local"


def test_unknown_model_raises():
    with pytest.raises(KeyError):
        get_model("нет-такой-модели")


def test_api_models_have_key_env():
    """У каждой облачной модели указана переменная с ключом."""
    for spec in list_models():
        if spec.kind == "api":
            assert spec.key_env, f"{spec.id}: нет key_env"


def test_local_models_have_size():
    """У каждой локальной модели указан размер: пользователь должен знать цену."""
    for spec in list_models():
        if spec.kind == "local":
            assert spec.size_mb, f"{spec.id}: нет size_mb"


def test_default_model_is_gigaam():
    """По умолчанию GigaAM-v4: меньше памяти, чем у Whisper."""
    spec = get_model(DEFAULT_MODEL_ID)
    assert spec.provider == "gigaam-v4-onnx"
    assert spec.extra["variant"] == "ctc"
    assert spec.russian


def test_local_model_unavailable_without_package(monkeypatch):
    """Без пакета локальная модель помечена недоступной.

    Контейнер собирается без onnx-asr и faster-whisper. Раньше список
    отвечал available=true, и пользователь получал отказ при расшифровке.
    """
    from mas_sidecar import models

    monkeypatch.setattr(models.importlib.util, "find_spec", lambda name: None)
    ok, reason = models.availability(get_model("gigaam-v4-e2e-ctc"))
    assert ok is False
    assert "нет пакета" in reason


def test_local_model_available_with_packages(monkeypatch):
    """С установленными пакетами локальная модель доступна."""
    from mas_sidecar import models

    monkeypatch.setattr(models.importlib.util, "find_spec", lambda name: object())
    ok, reason = models.availability(get_model("gigaam-v4-e2e-ctc"))
    assert ok is True
    assert reason is None


def test_create_provider_routes_by_provider():
    """GigaAM-v4, GigaAM-v3 и Whisper идут каждый в свой провайдер."""
    from mas_sidecar import providers

    v4 = providers.create_provider(get_model("gigaam-v4-e2e-rnnt"))
    v3 = providers.create_provider(get_model("gigaam-v3-e2e-rnnt"))
    whisper = providers.create_provider(get_model("small"))
    assert isinstance(v4, providers.GigaAMV4Provider)
    assert isinstance(v3, providers.GigaAMOnnxProvider)
    assert isinstance(whisper, providers.FasterWhisperProvider)


def test_cpu_threads_is_capped(monkeypatch):
    """Число потоков ограничено, чтобы не вытеснять Docker и WSL."""
    from mas_sidecar import providers

    monkeypatch.setenv("MAS_ASR_THREADS", "2")
    assert providers.cpu_threads() == 2
    monkeypatch.setenv("MAS_ASR_THREADS", "999")
    assert providers.cpu_threads() == 32
    monkeypatch.setenv("MAS_ASR_THREADS", "не число")
    assert 1 <= providers.cpu_threads() <= 4


def test_cpu_threads_follow_memory(monkeypatch):
    """На 8 ГБ и меньше локальные модели получают два потока."""
    from mas_sidecar import providers

    monkeypatch.delenv("MAS_ASR_THREADS", raising=False)
    large = max(1, min(4, providers.os.cpu_count() or 1))

    monkeypatch.setattr(providers, "total_ram_gb", lambda: 8.0)
    assert providers.cpu_threads() == 2

    monkeypatch.setattr(providers, "total_ram_gb", lambda: 16.0)
    assert providers.cpu_threads() == large

    monkeypatch.setattr(providers, "total_ram_gb", lambda: None)
    assert providers.cpu_threads() == large


def test_whisper_defaults_are_cpu_int8(monkeypatch):
    """Whisper по умолчанию работает на CPU в int8."""
    from mas_sidecar import providers

    monkeypatch.delenv("MAS_ASR_DEVICE", raising=False)
    monkeypatch.delenv("MAS_ASR_COMPUTE_TYPE", raising=False)
    provider = providers.FasterWhisperProvider(get_model("small"))
    assert provider.device == "cpu"
    assert provider.compute_type == "int8"


def test_gigaam_maps_segments(monkeypatch):
    """Провайдер GigaAM приводит сегменты ONNX к AsrSegment."""
    from mas_sidecar import providers

    provider = providers.GigaAMOnnxProvider(get_model("gigaam-v3-e2e-rnnt"), threads=1)
    monkeypatch.setattr(provider, "_load", lambda: None)
    monkeypatch.setattr(
        provider,
        "_recognize",
        lambda samples, sample_rate: [
            (0.0, 1.5, " Привет, встреча. ", 0.9),
            (1.5, 2.0, "   ", None),
        ],
    )

    result = provider.transcribe(np.zeros(1600, dtype=np.float32), 16000, "mic")

    assert result.language == "ru"
    assert result.model_id == "gigaam-v3-e2e-rnnt"
    assert len(result.segments) == 1
    segment = result.segments[0]
    assert segment.text == "Привет, встреча."
    assert (segment.start, segment.end) == (0.0, 1.5)
    assert segment.channel == "mic"


def test_gigaam_release_drops_cached_model():
    """release убирает модель из кэша, чтобы освободить память."""
    from mas_sidecar import providers

    provider = providers.GigaAMOnnxProvider(get_model("gigaam-v3-e2e-rnnt"), threads=1)
    key = (provider._onnx_name, provider.threads)
    provider._cache[key] = (object(), None)

    provider.release()

    assert key not in provider._cache


def test_gigaam_v4_maps_segments(monkeypatch):
    """Провайдер GigaAM-v4 приводит куски модели к AsrSegment."""
    from mas_sidecar import providers

    class FakeModel:
        def segments(self, samples, sample_rate):
            return [(0.0, 1.5, " Привет, встреча. "), (1.5, 2.0, "   ")]

    provider = providers.GigaAMV4Provider(get_model("gigaam-v4-e2e-ctc"), threads=1)
    monkeypatch.setattr(provider, "_load", lambda: None)
    provider._model = FakeModel()

    result = provider.transcribe(np.zeros(1600, dtype=np.float32), 16000, "mic")

    assert result.language == "ru"
    assert result.model_id == "gigaam-v4-e2e-ctc"
    assert len(result.segments) == 1
    segment = result.segments[0]
    assert segment.text == "Привет, встреча."
    assert (segment.start, segment.end) == (0.0, 1.5)
    assert segment.channel == "mic"


def test_gigaam_v4_release_drops_cached_model():
    """release убирает модель v4 из общего кэша."""
    from mas_sidecar import gigaam_v4, providers

    provider = providers.GigaAMV4Provider(get_model("gigaam-v4-e2e-ctc"), threads=1)
    key = (provider._variant, provider.threads)
    gigaam_v4._CACHE[key] = object()

    provider.release()

    assert key not in gigaam_v4._CACHE


# --- Слияние каналов ---

def test_merge_sorts_by_time():
    mic = AsrResult(
        channel="mic",
        segments=[AsrSegment(text="второй", start=2.0, end=3.0, channel="mic")],
    )
    system = AsrResult(
        channel="system",
        segments=[AsrSegment(text="первый", start=0.0, end=1.0, channel="system")],
    )
    merged = merge_channels([mic, system])
    assert [s.text for s in merged] == ["первый", "второй"]


def test_merge_resolves_overlap_by_duration():
    """При пересечении побеждает более длинный сегмент."""
    mic = AsrResult(
        channel="mic",
        segments=[AsrSegment(text="короткий", start=0.0, end=1.0, channel="mic")],
    )
    system = AsrResult(
        channel="system",
        segments=[AsrSegment(text="длинный", start=0.5, end=3.0, channel="system")],
    )
    merged = merge_channels([mic, system])
    assert len(merged) == 1
    assert merged[0].text == "длинный"


def test_merge_keeps_non_overlapping():
    mic = AsrResult(
        channel="mic",
        segments=[AsrSegment(text="а", start=0.0, end=1.0, channel="mic")],
    )
    system = AsrResult(
        channel="system",
        segments=[AsrSegment(text="б", start=1.5, end=2.5, channel="system")],
    )
    merged = merge_channels([mic, system])
    assert len(merged) == 2


def test_merge_empty():
    assert merge_channels([]) == []


# --- Хранилище ---

@pytest.fixture()
def store(tmp_path):
    instance = Store(tmp_path / "test.db", tmp_path / "audio")
    yield instance
    instance.close()


def test_store_create_and_get(store):
    recording = store.create_recording("Встреча", "small")
    loaded = store.get_recording(recording.id)
    assert loaded is not None
    assert loaded.title == "Встреча"
    assert loaded.status == "recording"


def test_store_segments_and_search(store):
    recording = store.create_recording("Планёрка", "small")
    segments = [
        AsrSegment(text="обсудили бюджет проекта", start=0.0, end=2.0, channel="mic"),
        AsrSegment(text="сроки сдвигаются", start=2.0, end=4.0, channel="system"),
    ]
    store.add_segments(recording.id, segments)

    found = store.search("бюджет")
    assert len(found) == 1
    assert "бюджет" in found[0]["text"]


def test_store_delete_removes_segments(store):
    recording = store.create_recording("Удалить", "small")
    store.add_segments(
        recording.id,
        [AsrSegment(text="текст", start=0.0, end=1.0, channel="mic")],
    )
    store.delete_recording(recording.id)
    assert store.get_recording(recording.id) is None
    assert store.get_segments(recording.id) == []


def test_store_note(store):
    recording = store.create_recording("Заметки", "small")
    store.save_note(recording.id, "# Итоги\n\nВсё хорошо.")
    assert store.get_note(recording.id).startswith("# Итоги")


# --- HTTP ---

@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as test_client:
        # Внутренние эндпоинты требуют главный токен (ADR 0016).
        token = (tmp_path / "api-token").read_text(encoding="utf-8").strip()
        test_client.headers["Authorization"] = f"Bearer {token}"
        yield test_client


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["protocol"] == 3


def test_models_endpoint_lists_both_kinds(client):
    response = client.get("/models")
    assert response.status_code == 200
    body = response.json()
    assert body["local_count"] > 0
    assert body["api_count"] > 0
    kinds = {item["kind"] for item in body["models"]}
    assert kinds == {"local", "api"}


def test_models_marks_missing_key(client, monkeypatch):
    """Без ключа облачная модель остаётся в списке, но помечена недоступной."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    body = client.get("/models").json()
    openai = [m for m in body["models"] if m["provider"] == "openai"]
    assert openai
    assert all(not m["available"] for m in openai)
    assert all("OPENAI_API_KEY" in (m["unavailable_reason"] or "") for m in openai)


def test_models_marks_available_with_key(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    body = client.get("/models").json()
    openai = [m for m in body["models"] if m["provider"] == "openai"]
    assert all(m["available"] for m in openai)


def test_create_recording_rejects_unknown_model(client):
    response = client.post("/recordings", json={"title": "x", "model_id": "нет"})
    assert response.status_code == 400


def test_chunk_and_stop_without_signal(client, monkeypatch):
    """Запись без звука завершается, но не падает.

    Провайдер подменён: тест не должен скачивать модель на 484 МБ.
    """
    from mas_sidecar import processing as server_module
    from mas_sidecar.types import AsrResult

    class FakeProvider:
        def transcribe(self, samples, sample_rate, channel):
            return AsrResult(channel=channel, segments=[], model_id="fake")

    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: FakeProvider())

    created = client.post("/recordings", json={"title": "тишина", "model_id": "small"}).json()
    recording_id = created["id"]

    silence = np.zeros(4800, dtype=np.int16).tobytes()
    response = client.post(f"/recordings/{recording_id}/chunk?channel=mic", content=silence)
    assert response.status_code == 200
    assert response.json()["accepted"] == 4800

    stopped = client.post(f"/recordings/{recording_id}/stop")
    assert stopped.status_code == 200
    body = stopped.json()
    assert body["id"] == recording_id
    assert body["duration"] == pytest.approx(0.1, abs=0.01)
    assert body["status"] in {"processing", "transcribing", "done"}

    import time

    deadline = time.monotonic() + 5.0
    while body["status"] not in {"done", "failed"} and time.monotonic() < deadline:
        time.sleep(0.05)
        body = client.get(f"/recordings/{recording_id}").json()
    assert body["status"] == "done"


def test_transcription_releases_provider(client, monkeypatch):
    """После расшифровки сервер освобождает модель, чтобы не занимать память."""
    from mas_sidecar import processing as server_module
    from mas_sidecar.types import AsrResult

    calls: list[str] = []

    class FakeProvider:
        def transcribe(self, samples, sample_rate, channel):
            return AsrResult(channel=channel, segments=[], model_id="fake")

        def release(self):
            calls.append("release")

    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: FakeProvider())

    created = client.post("/recordings", json={"title": "память", "model_id": "small"}).json()
    recording_id = created["id"]
    client.post(f"/recordings/{recording_id}/chunk?channel=mic", content=np.zeros(1600, dtype=np.int16).tobytes())
    body = client.post(f"/recordings/{recording_id}/stop").json()

    import time

    deadline = time.monotonic() + 5.0
    while body["status"] not in {"done", "failed"} and time.monotonic() < deadline:
        time.sleep(0.05)
        body = client.get(f"/recordings/{recording_id}").json()

    assert body["status"] == "done"
    assert calls == ["release"]


def test_stop_twice_conflicts(client, monkeypatch):
    from mas_sidecar import processing as server_module
    from mas_sidecar.types import AsrResult

    class FakeProvider:
        def transcribe(self, samples, sample_rate, channel):
            return AsrResult(channel=channel, segments=[], model_id="fake")

    monkeypatch.setattr(server_module, "create_provider", lambda *a, **k: FakeProvider())

    created = client.post("/recordings", json={"title": "x", "model_id": "small"}).json()
    recording_id = created["id"]
    assert client.post(f"/recordings/{recording_id}/stop").status_code == 200
    assert client.post(f"/recordings/{recording_id}/stop").status_code == 409


def test_chunk_unknown_recording(client):
    response = client.post("/recordings/нет/chunk?channel=mic", content=b"\x00\x00")
    assert response.status_code == 404


def test_search_endpoint(client):
    created = client.post("/recordings", json={"title": "поиск", "model_id": "small"}).json()
    recording_id = created["id"]
    client.app.state.store.add_segments(
        recording_id,
        [AsrSegment(text="квартальный отчёт готов", start=0.0, end=1.0, channel="mic")],
    )
    body = client.get("/search", params={"q": "отчёт"}).json()
    assert len(body["results"]) == 1
