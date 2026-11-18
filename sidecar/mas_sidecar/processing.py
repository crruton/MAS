"""Обработка записей: очередь заданий, расшифровка, заметки, экспорт, события.

Правила (ADR 0017):
- долгие операции идут через таблицу ``jobs``; задания выполняются по одному;
- задание переживает перезапуск: ``running`` при старте возвращается в очередь;
- запись не теряет аудио: при ошибке статус ``failed``, WAV остаётся;
- каждое изменение статуса публикует событие.
"""

from __future__ import annotations

import os
import threading
import time
import traceback

import numpy as np

from .events import EventBus
from .export import write_export
from .media import MediaError, decode_channels, download, to_mono
from .models import DEFAULT_MODEL_ID, availability, get_model
from .notes import DEFAULT_TEMPLATE, TEMPLATES, LLMConfig, NoteError, generate_note
from .providers import AsrError, create_provider
from .store import ACTIVE_STATUSES, AudioInfo, Store, iter_audio_blocks, repair_wav
from .types import AsrResult, AsrSegment, merge_channels

# Один блок расшифровки: 5 минут. В памяти живёт около 58 МБ звука.
BLOCK_SECONDS = 300.0
# Запас вперёд, чтобы модель видела конец фразы на границе блоков.
BLOCK_OVERLAP_SECONDS = 2.0
# Канал тише -55 dBFS и длиннее 5 с не отправляем в модель.
SILENCE_DBFS = -55.0
SILENCE_MIN_SECONDS = 5.0

JOB_TYPES = ("transcribe", "retranscribe", "note", "fetch")


class JobError(RuntimeError):
    """Ошибка задания с понятным текстом."""


def segments_as_dicts(segments) -> list[dict]:
    return [
        {
            "channel": segment.channel,
            "start": segment.start,
            "end": segment.end,
            "text": segment.text,
            "language": segment.language,
            "probability": segment.probability,
        }
        for segment in segments
    ]


class Processor:
    """Очередь заданий и обработка записей в одном фоновом потоке."""

    def __init__(self, store: Store, bus: EventBus, transcribe_lock: threading.Lock | None = None) -> None:
        self.store = store
        self.bus = bus
        self.transcribe_lock = transcribe_lock or threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.current_job: str | None = None
        self._last_prune = 0.0
        try:
            self.trash_days = max(1, int(os.environ.get("MAS_TRASH_DAYS", "30")))
        except ValueError:
            self.trash_days = 30

    # --- Поток ---

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="mas-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def maintenance(self, now: float | None = None) -> int:
        """Раз в сутки удаляет события старше 30 дней (API-15)."""
        now = now if now is not None else time.time()
        if now - self._last_prune < 86400:
            return 0
        self._last_prune = now
        removed = self.store.prune_events()
        # Корзина: записи старше MAS_TRASH_DAYS удаляются вместе с аудио.
        for recording_id in self.store.expired_trash(self.trash_days * 86400):
            self.store.delete_recording(recording_id)
            self.store.audit("system", "recording.purge", recording_id)
            self.bus.emit("recording.deleted", {"recording": {"id": recording_id}, "permanent": True}, recording_id)
        return removed

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.maintenance()
            except Exception:  # noqa: BLE001 — обслуживание не роняет очередь
                traceback.print_exc()
            worked = False
            try:
                worked = self.run_once()
            except Exception:  # noqa: BLE001 — поток очереди не должен умирать
                traceback.print_exc()
            if not worked:
                self._wake.wait(timeout=2.0)
                self._wake.clear()

    # --- Очередь ---

    def enqueue(self, job_type: str, recording_id: str | None, payload: dict | None = None) -> dict:
        """Ставит задание. Повтор того же типа для записи возвращает активное."""
        if job_type not in JOB_TYPES:
            raise ValueError(job_type)
        if recording_id:
            existing = self.store.active_job_for(recording_id, (job_type,))
            if existing:
                return existing
        job = self.store.create_job(job_type, recording_id, payload)
        if recording_id and job_type in ("transcribe", "retranscribe", "fetch"):
            self.set_status(recording_id, "queued")
        self.wake()
        return job

    def run_once(self) -> bool:
        job = self.store.claim_next_job()
        if job is None:
            return False
        self.current_job = job["id"]
        try:
            handler = getattr(self, f"_job_{job['type']}")
            handler(job)
            self.store.finish_job(job["id"], "done")
        except JobError as error:
            self.store.finish_job(job["id"], "failed", str(error))
        except Exception as error:  # noqa: BLE001 — сбой задания не роняет очередь
            traceback.print_exc()
            self.store.finish_job(job["id"], "failed", f"Внутренняя ошибка: {error}")
            if job.get("recording_id") and self.store.get_recording(job["recording_id"]):
                self.set_status(job["recording_id"], "failed", f"Внутренняя ошибка: {error}")
        finally:
            self.current_job = None
        return True

    def drain(self, timeout: float = 30.0) -> None:
        """Выполняет очередь в текущем потоке. Нужно тестам."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.run_once():
            pass

    # --- Восстановление ---

    def recover(self, open_recordings: set[str] | None = None) -> dict:
        """Возвращает в работу то, что прервал сбой процесса.

        - задания ``running`` → ``queued``;
        - запись в статусе обработки без задания → новое задание;
        - запись ``recording``, которую никто не пишет: заголовки WAV
          чинятся, запись уходит в очередь; без звука — ``failed``.
        """
        open_recordings = open_recordings or set()
        requeued = self.store.requeue_running_jobs()
        restarted = 0
        repaired = 0
        for recording in self.store.recordings_in_status(ACTIVE_STATUSES):
            if not self.store.active_job_for(recording.id, ("transcribe", "retranscribe", "fetch")):
                self.store.create_job("transcribe", recording.id, {"model": recording.model_id, "recovered": True})
                restarted += 1
        for recording in self.store.recordings_in_status(("recording",)):
            if recording.id in open_recordings:
                continue
            audio = {}
            for channel in ("mic", "system"):
                path = self.store.audio_path(recording.id, channel)
                if path.exists():
                    info = repair_wav(path)
                    if info is not None and info.samples > 0:
                        audio[channel] = info
            if audio:
                self._save_channels(recording.id, audio)
                self.store.create_job("transcribe", recording.id, {"model": recording.model_id, "recovered": True})
                self.store.set_status(recording.id, "queued")
                repaired += 1
            else:
                self.store.set_status(recording.id, "failed", "Запись прервана: звук не сохранился")
        if requeued or restarted or repaired:
            self.wake()
        return {"requeued": requeued, "restarted": restarted, "repaired": repaired}

    # --- Статусы и события ---

    def set_status(self, recording_id: str, status: str, error: str | None = None) -> None:
        before = self.store.get_recording(recording_id)
        if before is None:
            return
        self.store.set_status(recording_id, status, error)
        if before.status == status and before.error == error:
            return
        recording = self.store.get_recording(recording_id)
        self.bus.recording("recording.status_changed", recording, previous=before.status)
        if status == "done":
            self.bus.recording("recording.completed", recording, has_note=self.store.get_note(recording_id) is not None)
        elif status == "failed":
            self.bus.recording("recording.failed", recording)

    def _save_channels(self, recording_id: str, audio: dict[str, AudioInfo]) -> float:
        duration = max((info.duration for info in audio.values()), default=0.0)
        self.store.set_duration(recording_id, duration)
        self.store.set_channels(
            recording_id,
            {
                name: {"samples": info.samples, "seconds": info.duration, "rms_dbfs": round(info.rms_dbfs, 1)}
                for name, info in audio.items()
            },
        )
        return duration

    # --- Расшифровка ---

    @staticmethod
    def _is_silent(info: AudioInfo) -> bool:
        return info.duration >= SILENCE_MIN_SECONDS and info.rms_dbfs <= SILENCE_DBFS

    def _transcribe_channel(self, provider, channel: str, info: AudioInfo) -> AsrResult:
        """Расшифровывает канал блоками, чтобы не держать звук в памяти."""
        started = time.monotonic()
        segments: list[AsrSegment] = []
        language: str | None = None
        for block in iter_audio_blocks(info.path, block_seconds=BLOCK_SECONDS, overlap_seconds=BLOCK_OVERLAP_SECONDS):
            result = provider.transcribe(block.samples, info.sample_rate, channel)
            if language is None and result.language:
                language = result.language
            for segment in result.segments:
                start = block.offset + segment.start
                # Блок отвечает только за свой отрезок. Запас вперёд
                # принимает следующий блок, поэтому повторов нет.
                if start < block.keep_from or start >= block.keep_to:
                    continue
                segment.start = start
                segment.end = min(block.offset + segment.end, info.duration)
                segments.append(segment)
        return AsrResult(
            channel=channel,
            segments=segments,
            language=language,
            model_id=getattr(provider, "model_id", ""),
            elapsed=time.monotonic() - started,
        )

    def transcribe_recording(self, recording_id: str, model_id: str) -> list[AsrSegment]:
        """Расшифровывает сохранённые каналы и пишет сегменты. Бросает AsrError."""
        spec = get_model(model_id)
        available, reason = availability(spec)
        if not available:
            raise AsrError(reason or f"Модель {model_id} недоступна")

        audio: dict[str, AudioInfo] = {}
        for name in ("mic", "system"):
            info = self.store.audio_info(recording_id, name)
            if info is not None:
                audio[name] = info
        if not audio:
            raise JobError("Аудио не найдено. Расшифровка невозможна.")
        self._save_channels(recording_id, audio)

        self.set_status(recording_id, "transcribing")
        # Тихий канал не отправляем в модель: это экономит время и память.
        targets = [(name, info) for name, info in audio.items() if info.samples > 0 and not self._is_silent(info)]
        if not targets:
            self.store.replace_segments(recording_id, [])
            return []

        # Провайдер создаём только когда есть что расшифровывать.
        provider = create_provider(
            spec,
            api_key=os.environ.get(spec.key_env) if spec.key_env else None,
            base_url=os.environ.get("MAS_ASR_BASE_URL"),
            api_model=os.environ.get("MAS_ASR_MODEL"),
        )
        results = []
        try:
            for name, info in targets:
                results.append(self._transcribe_channel(provider, name, info))
        finally:
            # Освобождаем модель сразу после задания: память нужна Docker и WSL.
            release = getattr(provider, "release", None)
            if callable(release):
                release()
        merged = merge_channels(results)
        if self.store.get_recording(recording_id) is None:
            # Запись удалили, пока шла расшифровка: сирот не оставляем.
            return merged
        self.store.replace_segments(recording_id, merged)
        return merged

    def export(self, recording_id: str) -> str | None:
        """Пишет Markdown в папку автоэкспорта. Ошибка не ломает запись."""
        export_dir = os.environ.get("MAS_EXPORT_DIR")
        recording = self.store.get_recording(recording_id)
        if not export_dir or recording is None:
            return None
        try:
            path = write_export(recording, self.store.get_segments(recording_id), self.store.get_note(recording_id), export_dir)
        except OSError as error:
            print(f"MAS export error: {error}", flush=True)
            return None
        return str(path)

    def note_template(self, recording, template: str | None = None) -> str:
        """Шаблон заметок: явный, из metadata.note_template, по источнику."""
        for candidate in (template, (recording.metadata or {}).get("note_template")):
            if candidate in TEMPLATES:
                return candidate
        return "call" if recording.source == "telephony" else DEFAULT_TEMPLATE

    def make_note(self, recording_id: str, *, raise_errors: bool = False, template: str | None = None) -> tuple[str | None, str | None]:
        """Собирает заметки. Ошибка LLM не ломает расшифровку."""
        recording = self.store.get_recording(recording_id)
        segments = self.store.get_segments(recording_id)
        config = LLMConfig.from_env()
        if recording is None or not segments:
            if raise_errors:
                raise JobError("Нет расшифровки: сначала расшифруйте запись")
            return None, None
        if not config.configured:
            if raise_errors:
                raise JobError("Нет ключа LLM. Задайте адрес и ключ в настройках.")
            return None, None
        try:
            markdown = generate_note(
                segments,
                recording.title,
                config=config,
                template=self.note_template(recording, template),
                speakers=recording.speakers or None,
            )
        except NoteError as error:
            self.bus.recording("note.failed", recording, error=str(error))
            if raise_errors:
                raise JobError(str(error)) from error
            return None, str(error)
        self.store.save_note(recording_id, markdown)
        self.bus.recording(
            "note.ready", self.store.get_recording(recording_id), model=config.model,
            template=self.note_template(recording, template),
        )
        return markdown, None

    # --- Обработчики заданий ---

    def _recording_or_skip(self, job: dict):
        recording = self.store.get_recording(job["recording_id"]) if job.get("recording_id") else None
        if recording is None:
            raise JobError("Запись удалена")
        return recording

    def _job_transcribe(self, job: dict) -> None:
        recording = self._recording_or_skip(job)
        model_id = job["payload"].get("model") or recording.model_id or DEFAULT_MODEL_ID
        self.set_status(recording.id, "processing")
        try:
            with self.transcribe_lock:
                self.transcribe_recording(recording.id, model_id)
        except ImportError as error:
            message = f"Модель {model_id} не установлена: нет пакета {getattr(error, 'name', '') or error}. Выберите другую модель."
            self.set_status(recording.id, "failed", message)
            raise JobError(message) from error
        except (AsrError, KeyError, JobError) as error:
            message = str(error) if not isinstance(error, KeyError) else f"Неизвестная модель {model_id}"
            self.set_status(recording.id, "failed", message)
            raise JobError(message) from error
        if self.store.get_recording(recording.id) is None:
            raise JobError("Запись удалена во время расшифровки")
        if job["payload"].get("notes", True):
            self.make_note(recording.id)
        self.export(recording.id)
        self.set_status(recording.id, "done")

    def _job_retranscribe(self, job: dict) -> None:
        recording = self._recording_or_skip(job)
        model_id = job["payload"].get("model") or recording.model_id or DEFAULT_MODEL_ID
        if model_id != recording.model_id:
            self.store.update_fields(recording.id, model_id=model_id)
        self._job_transcribe({**job, "payload": {**job["payload"], "model": model_id, "notes": job["payload"].get("notes", False)}})

    def _job_note(self, job: dict) -> None:
        recording = self._recording_or_skip(job)
        self.make_note(recording.id, raise_errors=True, template=job["payload"].get("template"))
        self.export(recording.id)

    def _job_fetch(self, job: dict) -> None:
        recording = self._recording_or_skip(job)
        payload = job["payload"]
        self.set_status(recording.id, "processing")
        try:
            data = download(payload["audio_url"])
            self.ingest_bytes(recording.id, data, channel=payload.get("channel", "system"), split_stereo=payload.get("split_stereo", False))
        except MediaError as error:
            self.set_status(recording.id, "failed", f"Файл не получен: {error}")
            raise JobError(str(error)) from error
        self._job_transcribe({**job, "type": "transcribe"})

    # --- Приём файлов ---

    def ingest_bytes(self, recording_id: str, data: bytes, *, channel: str = "system", split_stereo: bool = False) -> dict[str, AudioInfo]:
        """Сохраняет файл в WAV-каналы записи. Бросает MediaError."""
        channels, rate = decode_channels(data)
        saved: dict[str, AudioInfo] = {}
        if split_stereo and channels.shape[1] >= 2:
            parts = {"mic": channels[:, 0], "system": channels[:, 1]}
        else:
            parts = {channel if channel in ("mic", "system") else "system": to_mono(channels)}
        for name, samples in parts.items():
            if samples.size == 0:
                continue
            self.store.save_audio(recording_id, name, np.ascontiguousarray(samples, dtype=np.float32), rate)
            info = self.store.audio_info(recording_id, name)
            if info is not None:
                saved[name] = info
        if not saved:
            raise MediaError("В файле нет звука")
        self._save_channels(recording_id, saved)
        return saved
