"""Живой текст во время записи в окне (UX-19, ADR 0022).

Включается флагом ``live`` при создании записи. Кадры каналов уходят в
очередь, отдельный поток расшифровывает их окнами по 4 с через общий пул
моделей. Итоговый текст встречи всё равно даёт расшифровка всей записи после
остановки: живой текст — только подсказка во время разговора.

Правило: живой текст не тормозит запись. Если очередь отстала больше чем на
``MAX_BACKLOG_SECONDS``, кадры пропускаются, а флаг ``lagging`` сообщает об
этом окну.
"""

from __future__ import annotations

import queue
import threading
import time

import numpy as np

from .streaming import STREAM_RATE, StreamSession, resample

MAX_BACKLOG_SECONDS = 20.0
KEEP_SEGMENTS = 60


class LiveTranscriber:
    def __init__(self, pool, model_id: str, sample_rate: int) -> None:
        self.pool = pool
        self.model_id = model_id
        self.sample_rate = sample_rate
        self.sessions: dict[str, StreamSession] = {}
        self.segments: list[dict] = []
        self.lagging = False
        self.error: str | None = None
        self.started = time.monotonic()
        self._queue: queue.Queue = queue.Queue()
        self._backlog = 0.0
        self._lock = threading.Lock()
        self._provider = None
        self._thread = threading.Thread(target=self._run, name="mas-live", daemon=True)
        self._thread.start()

    # --- Приём кадров ---

    def feed(self, channel: str, samples: np.ndarray) -> None:
        seconds = samples.size / self.sample_rate
        with self._lock:
            if self._backlog > MAX_BACKLOG_SECONDS:
                self.lagging = True
                return
            self._backlog += seconds
        self._queue.put((channel, samples))

    def close(self, timeout: float = 5.0) -> None:
        self._queue.put(None)
        self._thread.join(timeout)

    # --- Поток расшифровки ---

    def _session(self, channel: str) -> StreamSession | None:
        if channel in self.sessions:
            return self.sessions[channel]
        if self._provider is None:
            try:
                self._provider, _spec = self.pool.acquire(self.model_id)
                self.pool.lease()
            except Exception as error:  # noqa: BLE001 — без модели запись идёт дальше
                self.error = f"Живой текст недоступен: {error}"
                return None
        session = StreamSession(self.pool.locked(self._provider), channel=channel, sample_rate=STREAM_RATE)
        self.sessions[channel] = session
        return session

    def _store(self, produced) -> None:
        if not produced:
            return
        with self._lock:
            for item in produced:
                if not item.text.strip():
                    continue
                self.segments.append(
                    {"channel": item.channel, "start": round(item.start, 2), "end": round(item.end, 2), "text": item.text}
                )
            self.segments.sort(key=lambda item: item["start"])
            del self.segments[:-KEEP_SEGMENTS]

    def _run(self) -> None:
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                channel, samples = item
                with self._lock:
                    self._backlog = max(0.0, self._backlog - samples.size / self.sample_rate)
                if self.error:
                    continue
                session = self._session(channel)
                if session is None:
                    continue
                try:
                    produced = session.feed(resample(samples, self.sample_rate, STREAM_RATE))
                    self.pool.touch()
                except Exception as error:  # noqa: BLE001
                    self.error = f"Живой текст остановлен: {error}"
                    continue
                self._store(produced)
            for session in self.sessions.values():
                try:
                    self._store(session.flush())
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if self._provider is not None:
                self.pool.unlease()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "active": self._thread.is_alive(),
                "lagging": self.lagging,
                "error": self.error,
                "segments": list(self.segments),
            }
