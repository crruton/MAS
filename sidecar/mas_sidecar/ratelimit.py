"""Ограничение частоты запросов по ключу сервиса (API-14).

Корзина токенов: ``MAS_RATE_LIMIT`` запросов в минуту на ключ, по умолчанию
600. ``0`` выключает предел. Главный токен не ограничивается: оболочка шлёт
по 20 кадров звука в секунду.
"""

from __future__ import annotations

import math
import os
import threading
import time


def limit_per_minute() -> int:
    raw = os.environ.get("MAS_RATE_LIMIT", "600")
    try:
        return max(0, int(raw))
    except ValueError:
        return 600


class RateLimiter:
    def __init__(self, per_minute: int | None = None) -> None:
        self.per_minute = limit_per_minute() if per_minute is None else per_minute
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, now: float | None = None) -> float:
        """Возвращает 0, если запрос разрешён, иначе секунды до следующей попытки."""
        if self.per_minute <= 0:
            return 0.0
        now = time.monotonic() if now is None else now
        rate = self.per_minute / 60.0
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.per_minute), now))
            tokens = min(float(self.per_minute), tokens + (now - last) * rate)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                return 0.0
            self._buckets[key] = (tokens, now)
            return (1.0 - tokens) / rate


def retry_after(seconds: float) -> str:
    return str(max(1, math.ceil(seconds)))
