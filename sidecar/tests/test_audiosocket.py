"""Тесты AudioSocket: разбор фреймов, запись канала, расшифровка.

Asterisk не нужен: тест играет его роль и шлёт те же фреймы.
"""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest

from mas_sidecar.audiosocket import FRAME_RATES, AudioSocketServer
from mas_sidecar.models import DEFAULT_MODEL_ID, get_model
from mas_sidecar.store import Store
from mas_sidecar.streaming import STREAM_RATE
from mas_sidecar.types import AsrResult, AsrSegment


class FakeProvider:
    def __init__(self, text: str = "звонок принят") -> None:
        self.text = text

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel):  # noqa: ANN001
        duration = max(0.1, len(samples) / sample_rate)
        return AsrResult(
            channel=channel,
            segments=[AsrSegment(text=self.text, start=0.0, end=duration, channel=channel)],
            language="ru",
        )

    def release(self) -> None:
        pass


class FakePool:
    def acquire(self, model_id: str):
        return FakeProvider(), get_model(model_id)

    def locked(self, provider):
        return provider

    def lease(self) -> None:
        pass

    def unlease(self) -> None:
        pass

    def touch(self) -> None:
        pass


def frame(kind: int, payload: bytes = b"") -> bytes:
    return bytes([kind]) + len(payload).to_bytes(2, "big") + payload


def tone_pcm(seconds: float, rate: int = 16000, amplitude: float = 0.25) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    samples = (amplitude * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    return samples.tobytes()


def test_frame_rates_include_16k_and_legacy_8k() -> None:
    assert FRAME_RATES[0x02] == 8000
    assert FRAME_RATES[0x12] == 16000


@pytest.fixture()
def server(tmp_path):
    store = Store(tmp_path / "mas.db", tmp_path / "audio")
    instance = AudioSocketServer(
        store,
        FakePool(),
        model_id=DEFAULT_MODEL_ID,
        channel="system",
        port=0,
        window_seconds=1.0,
        idle_timeout=10.0,
    )
    instance.start()
    yield instance
    instance.close()
    store.close()


def wait_status(store: Store, recording_id: str, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    status = "recording"
    while time.monotonic() < deadline:
        recording = store.get_recording(recording_id)
        status = recording.status if recording else "missing"
        if status in {"done", "failed"}:
            return status
        time.sleep(0.1)
    return status


def wait_recordings(store: Store, timeout: float = 10.0) -> list:
    """Ждёт, пока сервер обработает первое соединение и создаст запись."""
    deadline = time.monotonic() + timeout
    recordings: list = []
    while time.monotonic() < deadline:
        recordings = store.list_recordings()
        if recordings:
            return recordings
        time.sleep(0.1)
    return recordings


def test_audiosocket_stream_creates_recording(server) -> None:
    async def play() -> None:
        reader, writer = await asyncio.open_connection(server.host, server.port)
        writer.write(frame(0x01, bytes.fromhex("aa" * 16)))
        for _ in range(20):  # 20 кадров по 100 мс = 2 с
            writer.write(frame(0x12, tone_pcm(0.1)))
            await writer.drain()
        writer.write(frame(0x00))
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        assert reader is not None

    asyncio.run(play())

    recordings = wait_recordings(server.store)
    assert len(recordings) == 1
    recording = recordings[0]
    assert recording.title.startswith("Звонок")
    assert wait_status(server.store, recording.id) == "done"

    segments = server.store.get_segments(recording.id)
    assert segments, "ожидалась хотя бы одна гипотеза"
    assert segments[0]["text"] == "звонок принят"

    info = server.store.audio_info(recording.id, "system")
    assert info is not None
    assert info.sample_rate == STREAM_RATE
    assert info.duration == pytest.approx(2.0, abs=0.2)


def test_audiosocket_ignores_unknown_frame_and_dtmf(server) -> None:
    async def play() -> None:
        _reader, writer = await asyncio.open_connection(server.host, server.port)
        writer.write(frame(0x01, bytes.fromhex("bb" * 16)))
        writer.write(frame(0x03, b"5"))  # DTMF
        writer.write(frame(0x7F, b"??"))  # неизвестный тип
        for _ in range(12):
            writer.write(frame(0x02, tone_pcm(0.1, rate=8000)))  # legacy 8 кГц
        writer.write(frame(0x00))
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    asyncio.run(play())

    recordings = wait_recordings(server.store)
    assert len(recordings) == 1
    assert wait_status(server.store, recordings[0].id) == "done"
    info = server.store.audio_info(recordings[0].id, "system")
    assert info is not None
    # 1.2 с при 8 кГц после приведения к 16 кГц дают те же 1.2 с.
    assert info.duration == pytest.approx(1.2, abs=0.2)
