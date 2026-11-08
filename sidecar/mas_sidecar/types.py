"""Типы данных расшифровки.

Интерфейсы повторяют подход sirin: слово, сегмент, результат. Это позволяет
менять провайдера расшифровки, не меняя остальной код.

Все времена — в секундах от начала записи, тип float.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Channel = Literal["mic", "system"]


@dataclass
class Word:
    """Одно слово с таймингом."""

    text: str
    start: float
    end: float
    # Уверенность модели от 0 до 1. None, если провайдер не отдаёт.
    probability: float | None = None


@dataclass
class AsrSegment:
    """Непрерывный кусок речи одного канала."""

    text: str
    start: float
    end: float
    channel: Channel
    words: list[Word] = field(default_factory=list)
    # Язык, который определила модель.
    language: str | None = None
    # Средняя уверенность по сегменту.
    probability: float | None = None

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class AsrResult:
    """Результат расшифровки одного канала."""

    channel: Channel
    segments: list[AsrSegment] = field(default_factory=list)
    language: str | None = None
    # Какая модель использовалась.
    model_id: str = ""
    # Сколько секунд заняла расшифровка.
    elapsed: float = 0.0

    @property
    def text(self) -> str:
        return " ".join(segment.text.strip() for segment in self.segments if segment.text.strip())


def merge_channels(results: list[AsrResult]) -> list[AsrSegment]:
    """Сливает сегменты каналов в один поток, отсортированный по времени.

    Правило разрешения пересечений: при пересечении по времени побеждает
    сегмент с большей длительностью. Это соответствует ADR 0003: канал даёт
    метку говорящего, а не модель диаризации.
    """
    segments: list[AsrSegment] = []
    for result in results:
        segments.extend(result.segments)

    segments.sort(key=lambda s: (s.start, -s.duration))

    merged: list[AsrSegment] = []
    for segment in segments:
        if not merged:
            merged.append(segment)
            continue
        last = merged[-1]
        # Пересечение есть, если новый сегмент начинается раньше конца прошлого.
        if segment.start < last.end:
            if segment.duration > last.duration:
                merged[-1] = segment
            continue
        merged.append(segment)

    return merged
