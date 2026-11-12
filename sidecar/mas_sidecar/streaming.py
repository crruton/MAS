"""Потоковая расшифровка: окна PCM превращаются в частичные гипотезы.

Один объект ``StreamSession`` обслуживает один канал. Он держит модель
загруженной между окнами и не выгружает её сам: освобождением занимается
пул провайдеров после простоя.

Правило точности: окно отвечает только за свой отрезок времени. Гипотезы,
которые начинаются позже границы окна, отбрасываются. Поэтому следующий
вызов не повторяет уже принятый текст.

Правило ресурсов: тишина не идёт в модель. Окно тише ``SILENCE_DBFS``
пропускается без расшифровки.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .providers import AsrProvider
from .types import AsrSegment, Channel

# Частота, с которой работают локальные модели.
STREAM_RATE = 16000
# Окно расшифровки и шаг. Равны, чтобы шаг не отставал от скорости модели.
WINDOW_SECONDS = 4.0
HOP_SECONDS = 4.0
# Звук вперёд, чтобы модель видела конец фразы на границе окна.
CONTEXT_SECONDS = 1.5
# Минимальный остаток, который ещё стоит распознавать при завершении.
MIN_FLUSH_SECONDS = 0.4
# Тише этого уровня окно не отправляем в модель.
SILENCE_DBFS = -55.0


def rms_dbfs(samples: np.ndarray) -> float:
    """Средний уровень сигнала в dBFS. -120 значит цифровую тишину."""
    if samples.size == 0:
        return -120.0
    value = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    if value <= 0:
        return -120.0
    return max(-120.0, 20.0 * math.log10(value))


def resample(samples: np.ndarray, source_rate: int, target_rate: int = STREAM_RATE) -> np.ndarray:
    """Приводит моно-сигнал к нужной частоте линейной интерполяцией.

    Линейной интерполяции достаточно для речи: она не даёт слышимых
    артефактов на 8 и 48 кГц, а модель всё равно пересчитывает признаки.
    """
    if samples.size == 0:
        return samples.astype(np.float32, copy=False)
    if source_rate == target_rate:
        return samples.astype(np.float32, copy=False)
    target = max(1, int(round(samples.size * target_rate / source_rate)))
    source_positions = np.arange(samples.size, dtype=np.float64)
    target_positions = np.linspace(0.0, samples.size - 1, target, dtype=np.float64)
    return np.interp(target_positions, source_positions, samples).astype(np.float32)


def pcm16_to_float(payload: bytes) -> np.ndarray:
    """Превращает little-endian int16 PCM в float32 в диапазоне [-1, 1]."""
    if not payload:
        return np.zeros(0, dtype=np.float32)
    if len(payload) % 2:
        payload = payload[:-1]
    return np.frombuffer(payload, dtype="<i2").astype(np.float32) / 32768.0


@dataclass(frozen=True)
class StreamSegment:
    """Гипотеза с абсолютным временем от начала потока."""

    start: float
    end: float
    text: str
    channel: Channel
    language: str | None = None
    probability: float | None = None

    def to_asr(self) -> AsrSegment:
        return AsrSegment(
            text=self.text,
            start=self.start,
            end=self.end,
            channel=self.channel,
            language=self.language,
            probability=self.probability,
        )


def _normalized(text: str) -> str:
    """Текст без регистра и знаков: нужен для сравнения дублей."""
    return "".join(char.lower() for char in text if char.isalnum())


class StreamSession:
    """Режет поток на окна и расшифровывает их по мере поступления.

    Сессия не потокобезопасна: вызывающий код держит её в одном потоке.
    В ``feed`` уже есть блокирующий вызов модели, поэтому в асинхронном коде
    его надо запускать через ``asyncio.to_thread``.
    """

    def __init__(
        self,
        provider: AsrProvider,
        channel: Channel = "system",
        sample_rate: int = STREAM_RATE,
        window_seconds: float = WINDOW_SECONDS,
        hop_seconds: float = HOP_SECONDS,
        context_seconds: float = CONTEXT_SECONDS,
    ) -> None:
        self.provider = provider
        self.channel = channel
        self.sample_rate = sample_rate
        self.window_seconds = max(0.5, window_seconds)
        self.hop_seconds = max(0.25, min(hop_seconds, self.window_seconds))
        self.context_seconds = max(0.0, context_seconds)
        self._hop_samples = int(self.hop_seconds * sample_rate)
        # Модель получает окно плюс запас вперёд, чтобы не резать фразу.
        self._need_samples = int((self.window_seconds + self.context_seconds) * sample_rate)
        self._pending = np.zeros(0, dtype=np.float32)
        # Начало текущего окна в секундах от старта потока.
        self._window_start = 0.0
        self._finished = False
        self.segments: list[StreamSegment] = []
        self.skipped_windows = 0

    @property
    def text(self) -> str:
        """Склеенный текст всех принятых гипотез."""
        return " ".join(segment.text for segment in self.segments if segment.text).strip()

    def _decode(self, chunk: np.ndarray, base: float, authoritative_end: float) -> list[StreamSegment]:
        """Расшифровывает окно и оставляет только его собственные сегменты."""
        if rms_dbfs(chunk) <= SILENCE_DBFS:
            self.skipped_windows += 1
            return []

        result = self.provider.transcribe(chunk, self.sample_rate, self.channel)
        produced: list[StreamSegment] = []
        for segment in result.segments:
            text = (segment.text or "").strip()
            if not text:
                continue
            start = base + segment.start
            end = base + segment.end
            # Сегмент принадлежит следующему окну: оно его и примет.
            if start >= authoritative_end:
                continue
            produced.append(
                StreamSegment(
                    start=start,
                    end=end,
                    text=text,
                    channel=self.channel,
                    language=segment.language or result.language,
                    probability=segment.probability,
                )
            )
        return produced

    def _verdict(self, segment: StreamSegment) -> str:
        """Решает судьбу сегмента на границе окон: accept, skip или replace.

        Запас вперёд даёт модели целую фразу, но она же попадает в начало
        следующего окна. Правила покрывают наблюдаемые случаи: сегмент
        целиком в прошлом, точный повтор и обрезанный вариант, который
        следующее окно распознало полностью.
        """
        if not self.segments:
            return "accept"
        last = self.segments[-1]
        if segment.end <= last.end - 0.05:
            return "skip"
        current = _normalized(segment.text)
        previous = _normalized(last.text)
        if not current:
            return "skip"
        if current == previous:
            return "skip"
        if segment.start < last.end + 0.6:
            # Новый сегмент — хвост уже принятой фразы.
            if previous.startswith(current) or previous.endswith(current):
                return "skip"
            # Новый сегмент полнее: он содержит прошлый текст.
            if current.startswith(previous) or current.endswith(previous):
                return "replace"
        return "accept"

    def feed(self, samples: np.ndarray) -> list[StreamSegment]:
        """Добавляет звук и возвращает новые готовые сегменты."""
        if self._finished:
            raise RuntimeError("Сессия уже завершена")
        if samples.size:
            self._pending = np.concatenate((self._pending, samples.astype(np.float32, copy=False)))

        produced: list[StreamSegment] = []
        while self._pending.size >= self._need_samples:
            chunk = self._pending[: self._need_samples]
            base = self._window_start
            authoritative_end = base + self.hop_seconds
            for segment in self._decode(chunk, base, authoritative_end):
                verdict = self._verdict(segment)
                if verdict == "skip":
                    continue
                if verdict == "replace":
                    self.segments[-1] = segment
                    continue
                produced.append(segment)
                self.segments.append(segment)
            self._pending = self._pending[self._hop_samples :]
            self._window_start += self.hop_seconds

        return produced

    def flush(self) -> list[StreamSegment]:
        """Распознаёт остаток и закрывает сессию."""
        if self._finished:
            return []
        self._finished = True
        minimum = int(MIN_FLUSH_SECONDS * self.sample_rate)
        if self._pending.size < minimum:
            self._pending = np.zeros(0, dtype=np.float32)
            return []
        chunk = self._pending
        self._pending = np.zeros(0, dtype=np.float32)
        produced: list[StreamSegment] = []
        for segment in self._decode(chunk, self._window_start, float("inf")):
            verdict = self._verdict(segment)
            if verdict == "skip":
                continue
            if verdict == "replace":
                self.segments[-1] = segment
                continue
            produced.append(segment)
            self.segments.append(segment)
        return produced
