"""Тесты потоковой расшифровки: окна, границы, тишина.

Тесты не загружают настоящую модель: подменяют провайдера заглушкой.
Это проверяет логику окон, а не качество GigaAM.
"""

from __future__ import annotations

import numpy as np

from mas_sidecar.streaming import (
    STREAM_RATE,
    StreamSession,
    pcm16_to_float,
    resample,
    rms_dbfs,
)
from mas_sidecar.types import AsrResult, AsrSegment


class FakeProvider:
    """Отдаёт по одному сегменту на окно, чтобы проверить границы."""

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel):  # noqa: ANN001
        self.calls += 1
        duration = len(samples) / sample_rate
        # Сегмент целиком в окне: текст зависит от номера вызова.
        return AsrResult(
            channel=channel,
            segments=[
                AsrSegment(
                    text=f"окно {self.calls}",
                    start=0.0,
                    end=duration,
                    channel=channel,
                    language="ru",
                )
            ],
            language="ru",
        )

    def release(self) -> None:
        pass


def tone(seconds: float, rate: int = STREAM_RATE, amplitude: float = 0.2) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_resample_changes_length_and_keeps_signal() -> None:
    source = tone(1.0, rate=8000)
    converted = resample(source, 8000, 16000)
    assert converted.size == 16000
    assert abs(float(np.max(np.abs(converted))) - 0.2) < 0.02


def test_pcm16_matches_float_range() -> None:
    raw = np.array([0, 16384, -16384, 32767], dtype="<i2").tobytes()
    values = pcm16_to_float(raw)
    assert values.shape == (4,)
    assert abs(values[1] - 0.5) < 0.001
    assert values[2] < 0


def test_rms_of_silence_is_floor() -> None:
    assert rms_dbfs(np.zeros(1600, dtype=np.float32)) == -120.0


def test_session_emits_one_segment_per_window() -> None:
    provider = FakeProvider()
    session = StreamSession(
        provider,
        channel="mic",
        window_seconds=2.0,
        hop_seconds=2.0,
        context_seconds=0.0,
    )
    first = session.feed(tone(2.0))
    second = session.feed(tone(2.0))

    assert len(first) == 1
    assert len(second) == 1
    assert first[0].text == "окно 1"
    assert second[0].text == "окно 2"
    # Время второго окна продолжает первое, а не начинается с нуля.
    assert second[0].start == 2.0
    assert session.text == "окно 1 окно 2"


def test_context_delays_first_partial_but_keeps_tail() -> None:
    """Запас вперёд: модель видит конец фразы и не режет её на границе."""
    provider = FakeProvider()
    session = StreamSession(provider, window_seconds=2.0, hop_seconds=2.0, context_seconds=1.0)

    # Двух секунд мало: нужно окно плюс запас.
    assert session.feed(tone(2.0)) == []
    produced = session.feed(tone(1.0))
    assert len(produced) == 1
    # Сегмент относится к первому окну, хотя звука было три секунды.
    assert produced[0].start == 0.0
    assert produced[0].end == 3.0


def test_session_skips_silence_without_model_call() -> None:
    provider = FakeProvider()
    session = StreamSession(provider, window_seconds=2.0, hop_seconds=2.0, context_seconds=0.0)
    produced = session.feed(np.zeros(2 * STREAM_RATE, dtype=np.float32))
    assert produced == []
    assert provider.calls == 0
    assert session.skipped_windows == 1


def test_flush_returns_tail_and_closes() -> None:
    provider = FakeProvider()
    session = StreamSession(provider, window_seconds=2.0, hop_seconds=2.0)
    session.feed(tone(1.0))
    tail = session.flush()
    assert len(tail) == 1
    assert session.flush() == []


def test_duplicate_tail_from_next_window_is_dropped() -> None:
    """Хвост фразы, повторённый следующим окном, не попадает в текст."""
    from mas_sidecar.streaming import StreamSegment

    session = StreamSession(FakeProvider(), window_seconds=2.0, hop_seconds=2.0)
    session.segments.append(
        StreamSegment(start=0.0, end=3.9, text="Начинаем планёрку по проекту", channel="system")
    )

    duplicate = StreamSegment(start=3.6, end=4.4, text="По проекту", channel="system")
    fresh = StreamSegment(start=4.2, end=5.0, text="Бюджет согласован", channel="system")
    assert session._verdict(duplicate) == "skip"
    assert session._verdict(fresh) == "accept"


def test_truncated_boundary_segment_is_replaced_by_full_one() -> None:
    """Обрезанную на границе фразу заменяет полная версия из следующего окна."""
    from mas_sidecar.streaming import StreamSegment

    session = StreamSession(FakeProvider(), window_seconds=2.0, hop_seconds=2.0)
    session.segments.append(
        StreamSegment(start=1.0, end=4.0, text="Но сроки сдвигаю", channel="system")
    )
    full = StreamSegment(start=1.2, end=5.0, text="Но сроки сдвигаются на две недели", channel="system")
    assert session._verdict(full) == "replace"


def test_feed_after_flush_raises() -> None:
    session = StreamSession(FakeProvider(), window_seconds=1.0, hop_seconds=1.0)
    session.flush()
    try:
        session.feed(tone(0.5))
    except RuntimeError:
        return
    raise AssertionError("после flush сессия должна отклонять звук")
