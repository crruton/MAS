"""События MAS: таблица ``events``, поток SSE и очередь вебхуков.

Правило: событие сначала пишется в базу, затем будит подписчиков SSE и
создаёт доставки вебхуков. Поэтому после перезапуска ни одно событие не
теряется: SSE продолжает с ``Last-Event-ID``, доставки лежат в базе.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

EVENT_TYPES = (
    "recording.created",
    "recording.status_changed",
    "recording.completed",
    "recording.failed",
    "recording.deleted",
    "recording.restored",
    "note.ready",
    "note.failed",
    "call.started",
    "call.ended",
    "ping",
)


def event_id(seq: int) -> str:
    return f"evt_{seq:012d}"


def parse_event_id(value: str | None) -> int:
    if not value:
        return 0
    text = value.strip()
    if text.startswith("evt_"):
        text = text[4:]
    try:
        return max(0, int(text))
    except ValueError:
        return 0


def iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def envelope(row: dict) -> dict:
    """Конверт события для SSE, опроса и вебхука."""
    return {
        "id": event_id(row["seq"]),
        "type": row["type"],
        "created_at": iso(row["created_at"]),
        "data": row["data"],
    }


class EventBus:
    """Публикует события и будит ждущих подписчиков."""

    def __init__(self, store) -> None:
        self.store = store
        self._condition = threading.Condition()
        self._dispatcher = None

    def attach_dispatcher(self, dispatcher) -> None:
        self._dispatcher = dispatcher

    def emit(self, event_type: str, data: dict, recording_id: str | None = None) -> dict:
        row = self.store.add_event(event_type, data, recording_id)
        self.store.enqueue_deliveries(row["seq"], event_type)
        with self._condition:
            self._condition.notify_all()
        if self._dispatcher is not None:
            self._dispatcher.wake()
        return row

    def wait(self, after_seq: int, timeout: float) -> bool:
        """Ждёт событие с номером больше ``after_seq``. True — есть новое."""
        if self.store.last_event_seq() > after_seq:
            return True
        with self._condition:
            self._condition.wait(timeout)
        return self.store.last_event_seq() > after_seq

    # --- Удобные обёртки для записей ---

    def recording(self, event_type: str, recording, **extra) -> dict:
        summary = recording_summary(recording)
        data = {"recording": summary, **extra}
        return self.emit(event_type, data, summary["id"])


def recording_summary(recording) -> dict:
    """Краткий вид записи для события: без сегментов и заметки."""
    return {
        "id": recording.id,
        "title": recording.title,
        "status": recording.status,
        "source": getattr(recording, "source", "desktop"),
        "external_id": getattr(recording, "external_id", None),
        "metadata": getattr(recording, "metadata", None) or {},
        "duration": recording.duration,
        "model_id": recording.model_id,
        "error": recording.error,
    }
