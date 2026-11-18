"""Звонки: запись с двумя ногами от АТС (ADR 0018).

Нога ``operator`` пишется в канал ``mic``, нога ``client`` — в ``system``.
Звук ноги приходит по WebSocket ``/api/v2/calls/{id}/stream`` или по
AudioSocket с UUID ноги. Звонок завершается явно (``POST .../end``) или сам,
когда все начатые ноги закрыты и прошла пауза ``MAS_CALL_END_GRACE_S``.
"""

from __future__ import annotations

import os
import threading

import numpy as np

from .store import ChannelWriter, Store
from .streaming import STREAM_RATE

LEGS = {"operator": "mic", "client": "system"}
DEFAULT_SPEAKERS = {"mic": "Оператор", "system": "Клиент"}
# Напоминание о согласии на запись (TEL-10). Текст уходит в событие
# call.started и в ответ POST /api/v2/calls: CRM показывает его оператору.
DEFAULT_CONSENT_NOTICE = "Предупредите клиента, что разговор записывается и расшифровывается."


def consent_notice() -> str:
    return os.environ.get("MAS_CONSENT_NOTICE", DEFAULT_CONSENT_NOTICE).strip()


class CallError(RuntimeError):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def end_grace_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get("MAS_CALL_END_GRACE_S", "5")))
    except ValueError:
        return 5.0


class CallManager:
    def __init__(self, store: Store, bus, processor, app=None) -> None:
        self.store = store
        self.bus = bus
        self.processor = processor
        self.app = app
        self._lock = threading.RLock()
        # recording_id -> channel -> ChannelWriter
        self._writers: dict[str, dict[str, ChannelWriter]] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._ended: dict[str, dict] = {}

    # --- Регистрация ---

    def register(
        self,
        *,
        title: str = "",
        external_id: str | None = None,
        direction: str | None = None,
        from_number: str | None = None,
        to_number: str | None = None,
        metadata: dict | None = None,
        speakers: dict | None = None,
        model_id: str,
    ) -> tuple[object, dict[str, str]]:
        meta = dict(metadata or {})
        for key, value in (("direction", direction), ("from", from_number), ("to", to_number)):
            if value:
                meta[key] = value
        if not title:
            who = from_number if direction != "outbound" else to_number
            title = f"Звонок {who}" if who else "Звонок"
        recording = self.store.create_recording(
            title,
            model_id,
            source="telephony",
            external_id=external_id,
            metadata=meta,
            speakers={**DEFAULT_SPEAKERS, **(speakers or {})},
        )
        legs = {leg: self.store.add_call_leg(recording.id, leg, channel) for leg, channel in LEGS.items()}
        with self._lock:
            self._writers[recording.id] = {}
        self.bus.recording("recording.created", recording)
        self.bus.recording("call.started", recording, legs=list(legs), consent_notice=consent_notice())
        return recording, legs

    def is_call(self, recording_id: str) -> bool:
        return bool(self.store.call_legs(recording_id))

    # --- Ноги ---

    def leg_by_uuid(self, leg_uuid: str) -> dict | None:
        return self.store.find_call_leg(leg_uuid)

    def open_leg(self, recording_id: str, leg: str) -> str:
        """Открывает запись звука ноги. Возвращает канал."""
        if leg not in LEGS:
            raise CallError(400, "bad_request", "leg: operator или client")
        recording = self.store.get_recording(recording_id)
        if recording is None or not self.is_call(recording_id):
            raise CallError(404, "not_found", "Звонок не найден")
        if recording.status != "recording" or recording_id in self._ended:
            raise CallError(409, "conflict", "Звонок уже завершён")
        channel = LEGS[leg]
        with self._lock:
            timer = self._timers.pop(recording_id, None)
            if timer:
                timer.cancel()
            writers = self._writers.setdefault(recording_id, {})
            if channel in writers:
                raise CallError(409, "conflict", f"Нога {leg} уже передаёт звук")
            writers[channel] = self.store.open_audio_writer(recording_id, channel, STREAM_RATE)
        self._set_leg_state(recording_id, leg, "streaming")
        return channel

    def write(self, recording_id: str, channel: str, samples: np.ndarray) -> None:
        """Пишет звук 16 кГц float32."""
        with self._lock:
            writer = self._writers.get(recording_id, {}).get(channel)
            if writer is not None:
                writer.write(samples)

    def leg_seconds(self, recording_id: str, channel: str) -> float:
        with self._lock:
            writer = self._writers.get(recording_id, {}).get(channel)
            return writer.duration if writer is not None else 0.0

    def close_leg(self, recording_id: str, leg: str, *, auto_end: bool = True) -> None:
        channel = LEGS[leg]
        with self._lock:
            writer = self._writers.get(recording_id, {}).pop(channel, None)
        seconds = 0.0
        if writer is not None:
            seconds = writer.duration
            writer.close()
        self._set_leg_state(recording_id, leg, "closed", seconds)
        if auto_end and not self._any_streaming(recording_id):
            self._schedule_end(recording_id)

    def _set_leg_state(self, recording_id: str, leg: str, state: str, seconds: float | None = None) -> None:
        for item in self.store.call_legs(recording_id):
            if item["leg"] == leg:
                self.store.set_call_leg(item["uuid"], state, seconds)

    def _any_streaming(self, recording_id: str) -> bool:
        return any(item["state"] == "streaming" for item in self.store.call_legs(recording_id))

    def _schedule_end(self, recording_id: str) -> None:
        grace = end_grace_seconds()
        if grace <= 0:
            self.end(recording_id)
            return
        with self._lock:
            old = self._timers.pop(recording_id, None)
            if old:
                old.cancel()
            timer = threading.Timer(grace, self._end_if_idle, args=(recording_id,))
            timer.daemon = True
            self._timers[recording_id] = timer
            timer.start()

    def _end_if_idle(self, recording_id: str) -> None:
        with self._lock:
            self._timers.pop(recording_id, None)
        if not self._any_streaming(recording_id):
            try:
                self.end(recording_id)
            except CallError:
                pass

    # --- Завершение ---

    def end(self, recording_id: str) -> dict:
        """Закрывает ноги и ставит расшифровку. Повтор возвращает то же задание."""
        with self._lock:
            if recording_id in self._ended:
                return self._ended[recording_id]
            recording = self.store.get_recording(recording_id)
            if recording is None or not self.is_call(recording_id):
                raise CallError(404, "not_found", "Звонок не найден")
            if recording.status != "recording":
                # Звонок уже завершён раньше, например до перезапуска.
                job = self.store.active_job_for(recording_id)
                return {"job": job, "status": recording.status}
            timer = self._timers.pop(recording_id, None)
            if timer:
                timer.cancel()
            writers = self._writers.pop(recording_id, {})
        for channel, writer in writers.items():
            leg = next(name for name, value in LEGS.items() if value == channel)
            seconds = writer.duration
            writer.close()
            self._set_leg_state(recording_id, leg, "closed", seconds)

        if not self.store.list_audio_channels(recording_id):
            self.processor.set_status(recording_id, "failed", "Звонок завершён без звука")
            result = {"job": None, "status": "failed"}
        else:
            job = self.processor.enqueue("transcribe", recording_id, {"model": recording.model_id})
            result = {"job": job, "status": "queued"}
        with self._lock:
            self._ended[recording_id] = result
        self.bus.recording("call.ended", self.store.get_recording(recording_id))
        return result

    def state(self, recording_id: str) -> list[dict]:
        legs = []
        for item in self.store.call_legs(recording_id):
            seconds = item["seconds"]
            if item["state"] == "streaming":
                seconds = self.leg_seconds(recording_id, item["channel"])
            legs.append({"leg": item["leg"], "channel": item["channel"], "state": item["state"], "seconds": round(seconds, 2)})
        return legs
