"""Тесты публичного API: токен, WAV, OpenAI-совместимость, WebSocket.

Модель подменяется заглушкой: тесты проверяют контракт, а не качество
распознавания.
"""

from __future__ import annotations

import io
import threading
import time
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mas_sidecar.api import ProviderPool, keepalive_seconds
from mas_sidecar.models import DEFAULT_MODEL_ID, get_model
from mas_sidecar.providers import AsrError
from mas_sidecar.server import create_app
from mas_sidecar.streaming import STREAM_RATE
from mas_sidecar.types import AsrResult, AsrSegment


class FakeProvider:
    def __init__(self, text: str = "проверка связи") -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel):  # noqa: ANN001
        self.calls += 1
        duration = max(0.1, len(samples) / sample_rate)
        return AsrResult(
            channel=channel,
            segments=[
                AsrSegment(text=self.text, start=0.0, end=duration, channel=channel, language="ru")
            ],
            language="ru",
            model_id=DEFAULT_MODEL_ID,
        )

    def release(self) -> None:
        pass


class FakePool:
    def __init__(self, provider: FakeProvider) -> None:
        self.provider = provider

    def acquire(self, model_id: str):
        return self.provider, get_model(model_id)

    def locked(self, provider):
        return provider

    def transcribe(self, provider, samples, sample_rate, channel):
        return provider.transcribe(samples, sample_rate, channel)

    def lease(self) -> None:
        pass

    def unlease(self) -> None:
        pass

    def touch(self) -> None:
        pass


def wav_bytes(seconds: float = 1.0, rate: int = STREAM_RATE) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    samples = (0.25 * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return buffer.getvalue()


def custom_wav(frames: bytes, rate: int, channels: int, bits: int, tag: int) -> bytes:
    """Собирает WAV вручную: wave не умеет float и 24 бита."""
    block = channels * bits // 8
    fmt = (
        tag.to_bytes(2, "little")
        + channels.to_bytes(2, "little")
        + rate.to_bytes(4, "little")
        + (rate * block).to_bytes(4, "little")
        + block.to_bytes(2, "little")
        + bits.to_bytes(2, "little")
    )
    body = b"fmt " + len(fmt).to_bytes(4, "little") + fmt
    body += b"data" + len(frames).to_bytes(4, "little") + frames
    return b"RIFF" + (len(body) + 4).to_bytes(4, "little") + b"WAVE" + body


def test_float32_wav_is_read_as_float() -> None:
    from mas_sidecar.api import decode_audio

    values = np.array([0.0, 0.5, -0.5, 1.0], dtype="<f4")
    samples, rate = decode_audio(custom_wav(values.tobytes(), 16000, 1, 32, 3))
    assert rate == 16000
    assert np.allclose(samples, values)


def test_stereo_wav_is_mixed_to_mono() -> None:
    from mas_sidecar.api import decode_audio

    # Левый канал 0.5, правый -0.5: среднее равно нулю.
    values = np.array([16384, -16384] * 800, dtype="<i2")
    samples, rate = decode_audio(custom_wav(values.tobytes(), 16000, 2, 16, 1))
    assert rate == 16000
    assert samples.size == 800
    assert abs(float(samples[0])) < 0.001


def test_24bit_wav_is_scaled() -> None:
    from mas_sidecar.api import decode_audio

    # 0x400000 — половина шкалы 24 бит, минус — отрицательная половина.
    frames = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0xC0])
    samples, rate = decode_audio(custom_wav(frames, 16000, 1, 24, 1))
    assert rate == 16000
    assert np.allclose(samples, [0.5, -0.5])


@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path)
    provider = FakeProvider()
    app.state.pool = FakePool(provider)
    app.state.provider_for_tests = provider
    with TestClient(app) as test_client:
        test_client.token = (tmp_path / "api-token").read_text(encoding="utf-8").strip()
        yield test_client


def auth(client) -> dict:
    return {"Authorization": f"Bearer {client.token}"}


def test_requires_token(client) -> None:
    assert client.get("/v1/models").status_code == 401
    response = client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401
    assert "токен" in response.json()["detail"].lower()


def test_health_reports_capabilities(client) -> None:
    response = client.get("/api/v1/health", headers=auth(client))
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "mas"
    assert body["capabilities"]["websocket_stream"] is True


def test_openai_models_have_openai_shape(client) -> None:
    body = client.get("/v1/models", headers=auth(client)).json()
    assert body["object"] == "list"
    assert any(item["id"] == DEFAULT_MODEL_ID for item in body["data"])


def test_openai_transcription_returns_text(client) -> None:
    response = client.post(
        "/v1/audio/transcriptions",
        headers=auth(client),
        files={"file": ("note.wav", wav_bytes(), "audio/wav")},
        data={"model": DEFAULT_MODEL_ID, "response_format": "json"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["text"] == "проверка связи"
    assert client.app.state.provider_for_tests.calls == 1


def test_verbose_json_has_segments(client) -> None:
    response = client.post(
        "/api/v1/transcribe",
        headers=auth(client),
        files={"file": ("note.wav", wav_bytes(), "audio/wav")},
        data={"response_format": "verbose_json"},
    )
    body = response.json()
    assert body["task"] == "transcribe"
    assert body["segments"][0]["text"] == "проверка связи"


def test_text_format_is_plain(client) -> None:
    response = client.post(
        "/v1/audio/transcriptions",
        headers=auth(client),
        files={"file": ("note.wav", wav_bytes(), "audio/wav")},
        data={"response_format": "text"},
    )
    assert response.status_code == 200
    assert response.text == "проверка связи"


def test_raw_pcm_accepted(client) -> None:
    pcm = (np.zeros(STREAM_RATE, dtype="<i2")).tobytes()
    response = client.post(
        "/v1/audio/transcriptions",
        headers=auth(client),
        files={"file": ("note.pcm", pcm, "application/octet-stream")},
    )
    assert response.status_code == 200, response.text


def test_compressed_audio_rejected_with_hint(client) -> None:
    response = client.post(
        "/v1/audio/transcriptions",
        headers=auth(client),
        files={"file": ("note.webm", b"\x1aE\xdf\xa3" + b"\x00" * 64, "audio/webm")},
    )
    assert response.status_code == 415
    assert "WAV" in response.json()["detail"]


def test_websocket_streams_partials_and_final(client) -> None:
    chunk = (np.zeros(STREAM_RATE * 3, dtype="<i2")).tobytes()
    with client.websocket_connect(f"/ws/transcribe?token={client.token}") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        ws.send_bytes(chunk)
        ws.send_text('{"type":"stop"}')
        messages = []
        while True:
            message = ws.receive_json()
            messages.append(message)
            if message["type"] in {"final", "error"}:
                break
    assert messages[-1]["type"] == "final"


def test_websocket_rejects_bad_token(client) -> None:
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/transcribe?token=nope") as ws:
            ws.receive_json()


class OverlapProvider:
    """Считает одновременные входы: замок пула должен дать ровно один."""

    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self._guard = threading.Lock()

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel):  # noqa: ANN001
        with self._guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.05)
        with self._guard:
            self.active -= 1
        return AsrResult(channel=channel, segments=[], language="ru")

    def release(self) -> None:
        pass


def test_pool_serializes_transcribe_calls() -> None:
    """Модель не должна расшифровывать два запроса одновременно."""
    pool = ProviderPool(keepalive_seconds=1.0)
    provider = OverlapProvider()
    threads = [
        threading.Thread(
            target=pool.transcribe,
            args=(provider, np.zeros(1600, dtype=np.float32), STREAM_RATE, "system"),
        )
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert provider.max_active == 1


def test_pool_refuses_model_switch_during_stream() -> None:
    """Пока поток держит модель, другой модели в памяти не место."""
    pool = ProviderPool(keepalive_seconds=1.0)
    pool._provider = OverlapProvider()
    pool._model_id = DEFAULT_MODEL_ID
    pool.lease()
    with pytest.raises(AsrError):
        pool.acquire("gigaam-v3-e2e-rnnt")
    pool.unlease()
    # После аренды модель снова можно менять.
    assert pool._leases == 0


def test_idle_release_waits_for_stream() -> None:
    pool = ProviderPool(keepalive_seconds=1.0)
    provider = OverlapProvider()
    pool._provider = provider
    pool._model_id = DEFAULT_MODEL_ID
    pool._last_used = 0.0
    pool.lease()
    assert pool.release_idle(now=time.monotonic() + 3600) is False
    pool.unlease()
    pool._last_used = 0.0
    assert pool.release_idle(now=time.monotonic() + 3600) is True


def test_keepalive_never_keeps_model() -> None:
    """Режим «never» не выгружает модель даже через сутки простоя."""
    pool = ProviderPool(keepalive_seconds=None)
    provider = OverlapProvider()
    pool._provider = provider
    pool._model_id = DEFAULT_MODEL_ID
    pool._last_used = 0.0
    assert pool.release_idle(now=time.monotonic() + 86400) is False
    assert pool.loaded_model == DEFAULT_MODEL_ID
    assert pool._provider is provider


def test_keepalive_env_parses_never_and_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAS_ASR_KEEPALIVE_S", "never")
    assert keepalive_seconds() is None
    monkeypatch.setenv("MAS_ASR_KEEPALIVE_S", "0")
    assert keepalive_seconds() == 0.0
    monkeypatch.setenv("MAS_ASR_KEEPALIVE_S", "45")
    assert keepalive_seconds() == 45.0


def test_preload_builds_model_once() -> None:
    """Повторная прогрузка берёт готовую модель, а не собирает новую."""
    pool = ProviderPool(keepalive_seconds=None)
    builds: list[str] = []

    def build(spec):  # noqa: ANN001
        builds.append(spec.id)
        return OverlapProvider()

    pool._build = build
    assert pool.preload(DEFAULT_MODEL_ID) == DEFAULT_MODEL_ID
    assert pool.preload(DEFAULT_MODEL_ID) == DEFAULT_MODEL_ID
    assert builds == [DEFAULT_MODEL_ID]


def test_preload_and_first_request_build_one_model() -> None:
    """Прогрузка и первый запрос не собирают две копии одной модели."""
    pool = ProviderPool(keepalive_seconds=None)
    builds: list[str] = []
    gate = threading.Barrier(2)

    def build(spec):  # noqa: ANN001
        builds.append(spec.id)
        time.sleep(0.2)
        return OverlapProvider()

    pool._build = build

    def warmup() -> None:
        gate.wait()
        pool.preload(DEFAULT_MODEL_ID)

    threads = [threading.Thread(target=warmup) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert builds == [DEFAULT_MODEL_ID]
    assert pool.loaded_model == DEFAULT_MODEL_ID


def test_build_loads_model_weights(monkeypatch: pytest.MonkeyPatch) -> None:
    """Создание провайдера не читает веса: это делает прогрев."""
    warmups: list[str] = []

    class WarmProvider(OverlapProvider):
        def warmup(self) -> None:
            warmups.append(DEFAULT_MODEL_ID)

    monkeypatch.setattr("mas_sidecar.api.create_provider", lambda *args, **kwargs: WarmProvider())
    pool = ProviderPool(keepalive_seconds=None)
    provider = pool._build(get_model(DEFAULT_MODEL_ID))
    assert isinstance(provider, WarmProvider)
    assert warmups == [DEFAULT_MODEL_ID]
