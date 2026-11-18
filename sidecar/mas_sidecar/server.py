"""HTTP-сервер sidecar.

Слушает только 127.0.0.1 на свободном порту. Порт печатает в stdout строкой
PORT=<n>, чтобы оболочка его прочитала.

Эндпоинты:
  GET  /health                       версия протокола и статус
  GET  /config                       настройки LLM и ASR без секретов
  GET  /models                       список моделей: локальные и облачные
  POST /recordings                   создать запись
  POST /recordings/{id}/chunk        принять PCM-кадр
  POST /recordings/{id}/stop         завершить, расшифровать, собрать заметки
  GET  /recordings                   список записей
  GET  /recordings/{id}              состояние, сегменты, заметка
  PATCH /recordings/{id}             переименовать
  POST /recordings/{id}/note         собрать заметки через LLM
  POST /recordings/{id}/retranscribe повторить расшифровку по сохранённому WAV
  GET  /recordings/{id}/export.md    экспорт в Markdown
  DELETE /recordings/{id}            удалить
  GET  /search?q=                    поиск по расшифровкам

Все эндпоинты, кроме /health и статики /app/, требуют ключ (ADR 0016).
Внутренние эндпоинты оболочки требуют право admin: оболочка передаёт главный
токен из файла ``api-token``.

Интеграционный API v2 — /api/v2, см. api_v2.py и docs/API-V2.md.

Публичный API v1 (право transcribe):
  GET  /api/v1/health                состояние и возможности
  GET  /api/v1/models                каталог моделей
  GET  /v1/models                    каталог в формате OpenAI
  POST /api/v1/transcribe            файл → текст, нативный формат
  POST /v1/audio/transcriptions      файл → текст, формат OpenAI
  WS   /ws/transcribe?token=         поток PCM16 16 кГц → частичные гипотезы

AudioSocket (TCP, отдельный порт):
  приём PCM от АТС на Asterisk; канал = один сокет, см. audiosocket.py
"""

from __future__ import annotations

import logging
import mimetypes
import os
import socket
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import PROTOCOL_VERSION, __version__
from .api import ProviderPool, build_router, keepalive_seconds, load_or_create_token
from .api_v2 import build_v2_router, install_problem_handlers, problem_response
from .audiosocket import AudioSocketServer, env_enabled as audiosocket_enabled, env_port as audiosocket_port
from .auth import _extract, allowed_hosts, host_allowed, is_public, require, resolve
from .ratelimit import RateLimiter, retry_after
from .calls import CallManager
from .events import EventBus
from .export import safe_filename, to_markdown
from .models import (
    DEFAULT_MODEL_ID,
    availability as _availability,
    get_model,
    list_models,
    model_to_dict,
)
from .notes import LLMConfig
from .live import LiveTranscriber
from .processing import Processor, segments_as_dicts
from .store import Store
from .webhooks import WebhookDispatcher

logger = logging.getLogger("mas")

SAMPLE_RATE = 48000
# PWA-клиент лежит внутри пакета, поэтому путь работает и в собранной версии.
WEB_DIR = Path(__file__).resolve().parent / "web"
mimetypes.add_type("application/manifest+json", ".webmanifest")


class CreateRecording(BaseModel):
    title: str = Field(default="", max_length=200)
    model_id: str = DEFAULT_MODEL_ID
    source: str = Field(default="desktop", pattern="^(desktop|mobile|api|telephony)$")
    # Живой текст во время записи (UX-19). По умолчанию выключен.
    live: bool = False


class RenameRecording(BaseModel):
    title: str = Field(min_length=0, max_length=200)


class RetranscribeRequest(BaseModel):
    model_id: str | None = None


def create_app(data_dir: Path | None = None, *, start_workers: bool = True) -> FastAPI:
    base = data_dir or Path(os.environ.get("MAS_DATA_DIR", Path.home() / ".mas"))
    store = Store(base / "mas.db", base / "audio")
    bus = EventBus(store)
    dispatcher = WebhookDispatcher(store)
    bus.attach_dispatcher(dispatcher)
    # Модель нельзя безопасно использовать из двух потоков.
    transcribe_lock = threading.Lock()
    processor = Processor(store, bus, transcribe_lock)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Восстановление после сбоя: задания и прерванные записи (REL-4).
        summary = processor.recover(open_recordings=set(app.state.writers))
        if any(summary.values()):
            print(f"MAS recovery: {summary}", flush=True)
        if app.state.start_workers:
            processor.start()
            dispatcher.start()
        try:
            yield
        finally:
            processor.stop()
            dispatcher.stop()

    app = FastAPI(title="MAS sidecar", version=__version__, lifespan=lifespan)
    app.state.store = store
    app.state.bus = bus
    app.state.processor = processor
    app.state.dispatcher = dispatcher
    app.state.start_workers = start_workers
    app.state.allowed_hosts = allowed_hosts()
    # Открытые писатели каналов: recording_id -> channel -> ChannelWriter.
    # Звук сразу идёт на диск, в памяти остаются только счётчики.
    app.state.writers = {}
    # Живой текст: recording_id -> LiveTranscriber.
    app.state.live = {}
    app.state.lock = threading.Lock()
    app.state.transcribe_lock = transcribe_lock
    # Главный токен создаётся один раз и лежит в каталоге данных.
    app.state.api_token = load_or_create_token(base)
    app.state.pool = ProviderPool(keepalive_seconds())
    # AudioSocket поднимает main(): в тестах TCP-сервер не нужен.
    app.state.audiosocket = None
    app.state.calls = CallManager(store, bus, processor, app)

    @app.middleware("http")
    async def guard_host(request: Request, call_next):
        # Защита от DNS rebinding (SEC-2): чужой Host не доходит до данных.
        if not host_allowed(request.headers.get("host"), app.state.allowed_hosts):
            return problem_response(421, "misdirected", "Имя сервера не разрешено. Добавьте его в MAS_ALLOWED_HOSTS.")
        return await call_next(request)

    app.state.ratelimiter = RateLimiter()

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):
        # Предел частоты для ключей сервисов (API-14). Главный токен и
        # публичные пути не ограничиваются.
        if not is_public(request.url.path):
            principal = resolve(app, _extract(request.headers, request.query_params))
            if principal is not None and principal.id != "master":
                wait = app.state.ratelimiter.check(principal.id)
                if wait > 0:
                    return problem_response(
                        429, "rate_limited", "Слишком много запросов. Повторите позже.",
                        headers={"Retry-After": retry_after(wait)},
                    )
        return await call_next(request)

    admin = [Depends(require("admin"))]

    app.include_router(build_router())
    app.include_router(build_v2_router())
    install_problem_handlers(app)

    def _recording_payload(item) -> dict:
        return {
            "id": item.id,
            "title": item.title,
            "started_at": item.started_at,
            "duration": item.duration,
            "status": item.status,
            "model_id": item.model_id,
            "error": item.error,
            "source": item.source,
            "external_id": item.external_id,
            "speakers": item.speakers or {},
            "has_note": store.get_note(item.id) is not None,
            "has_audio": bool(store.list_audio_channels(item.id)),
        }

    @app.get("/health")
    def health() -> dict:
        # Без ключа: оболочка и проверка службы узнают, что процесс жив.
        # Путь к данным не отдаём: он виден только с ключом в /config.
        return {"status": "ok", "version": __version__, "protocol": PROTOCOL_VERSION}

    @app.get("/config", dependencies=admin)
    def config() -> dict:
        llm = LLMConfig.from_env()
        return {
            "version": __version__,
            "protocol": PROTOCOL_VERSION,
            "data_dir": str(base),
            "llm": {
                "configured": llm.configured,
                "base_url": llm.base_url,
                "model": llm.model,
                "key_source": llm.key_source,
            },
            "asr": {
                "base_url": os.environ.get("MAS_ASR_BASE_URL"),
                "api_key_present": bool(os.environ.get("MAS_ASR_API_KEY")),
            },
            "queue": store.queue_counts(),
        }

    @app.get("/models", dependencies=admin)
    def models() -> dict:
        items = []
        for spec in list_models():
            available, reason = _availability(spec)
            items.append(model_to_dict(spec, available, reason))
        return {
            "default": DEFAULT_MODEL_ID,
            "models": items,
            "local_count": sum(1 for m in items if m["kind"] == "local"),
            "api_count": sum(1 for m in items if m["kind"] == "api"),
        }

    @app.post("/recordings", dependencies=admin)
    def create_recording(payload: CreateRecording) -> dict:
        try:
            get_model(payload.model_id)
        except KeyError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

        recording = store.create_recording(payload.title, payload.model_id, source=payload.source)
        with app.state.lock:
            app.state.writers[recording.id] = {}
            if payload.live:
                app.state.live[recording.id] = LiveTranscriber(app.state.pool, payload.model_id, SAMPLE_RATE)
        bus.recording("recording.created", recording)
        return {"id": recording.id, "started_at": recording.started_at, "model_id": recording.model_id}

    @app.post("/recordings/{recording_id}/chunk", dependencies=admin)
    async def add_chunk(recording_id: str, request: Request, channel: str = Query(pattern="^(mic|system)$")) -> dict:
        """Принимает сырой PCM: int16, моно, 48 кГц, little-endian."""
        body = await request.body()
        with app.state.lock:
            writers = app.state.writers.get(recording_id)
        if writers is None:
            if store.get_recording(recording_id) is None:
                raise HTTPException(status_code=404, detail="Запись не найдена")
            raise HTTPException(status_code=409, detail="Запись уже завершена")
        if not body:
            return {"accepted": 0}

        samples = np.frombuffer(body[: len(body) - len(body) % 2], dtype=np.int16).astype(np.float32) / 32768.0
        with app.state.lock:
            writers = app.state.writers.get(recording_id)
            if writers is None:
                raise HTTPException(status_code=409, detail="Запись уже завершена")
            writer = writers.get(channel)
            if writer is None:
                # Писатель создаётся на первом кадре: пустые каналы не
                # оставляют пустых WAV-файлов.
                writer = store.open_audio_writer(recording_id, channel, SAMPLE_RATE)
                writers[channel] = writer
            writer.write(samples)
            live = app.state.live.get(recording_id)
        if live is not None:
            live.feed(channel, samples)
        return {"accepted": int(samples.size)}

    @app.get("/recordings/{recording_id}/live", dependencies=admin)
    def live_text(recording_id: str) -> dict:
        live = app.state.live.get(recording_id)
        if live is None:
            return {"active": False, "lagging": False, "error": None, "segments": []}
        return live.snapshot()

    @app.post("/recordings/{recording_id}/stop", dependencies=admin)
    def stop_recording(recording_id: str) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")

        with app.state.lock:
            writers = app.state.writers.pop(recording_id, None)
            live = app.state.live.pop(recording_id, None)
        if live is not None:
            # Модель освобождается в потоке живого текста; ждать его не нужно.
            threading.Thread(target=live.close, name="mas-live-close", daemon=True).start()
        if writers is None:
            raise HTTPException(status_code=409, detail="Запись уже завершена")

        # Закрываем WAV: заголовок получает точный размер.
        audio = {}
        for name in ("mic", "system"):
            writer = writers.get(name)
            if writer is None:
                continue
            info = writer.info()
            writer.close()
            audio[name] = info

        duration = max((info.duration for info in audio.values()), default=0.0)
        store.set_duration(recording_id, duration)
        store.set_channels(
            recording_id,
            {
                name: {"samples": info.samples, "seconds": info.duration, "rms_dbfs": round(info.rms_dbfs, 1)}
                for name, info in audio.items()
            },
        )

        if not audio:
            processor.set_status(recording_id, "failed", "Звук не получен: ни один канал не записан")
            return {"id": recording_id, "status": "failed", "duration": 0.0, "error": "Звук не получен",
                    "segments": [], "note": None, "note_error": None}

        # Расшифровка и заметки идут через очередь (ADR 0017). Остановка
        # возвращает управление сразу.
        job = processor.enqueue("transcribe", recording_id, {"model": recording.model_id})
        processor.set_status(recording_id, "processing")
        return {
            "id": recording_id,
            "status": "processing",
            "job_id": job["id"],
            "duration": duration,
            "error": None,
            "segments": [],
            "note": None,
            "note_error": None,
        }

    @app.get("/recordings", dependencies=admin)
    def recordings(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        return {"recordings": [_recording_payload(item) for item in store.list_recordings(limit)]}

    @app.get("/recordings/{recording_id}", dependencies=admin)
    def recording_detail(recording_id: str) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None or recording.deleted_at is not None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        job = store.active_job_for(recording_id)
        return {
            **_recording_payload(recording),
            "metadata": recording.metadata or {},
            "channels": recording.channels,
            "segments": store.get_segments(recording_id),
            "note": store.get_note(recording_id),
            "job": job,
            "queue": store.queue_counts(),
        }

    @app.patch("/recordings/{recording_id}", dependencies=admin)
    def rename_recording(recording_id: str, payload: RenameRecording) -> dict:
        if not store.update_title(recording_id, payload.title.strip()):
            raise HTTPException(status_code=404, detail="Запись не найдена")
        return {"id": recording_id, "title": payload.title.strip()}

    @app.get("/note-templates", dependencies=admin)
    def note_templates() -> dict:
        from .notes import list_templates

        return {"items": list_templates()}

    @app.post("/recordings/{recording_id}/note", dependencies=admin)
    def create_note(recording_id: str, template: str | None = Query(default=None, pattern="^(meeting|call|interview)$")) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        if not store.get_segments(recording_id):
            raise HTTPException(status_code=409, detail="Нет расшифровки: сначала расшифруйте запись")
        config = LLMConfig.from_env()
        if not config.configured:
            raise HTTPException(
                status_code=503,
                detail="Нет ключа LLM. Задайте адрес и ключ в настройках MAS.",
            )
        markdown, error = processor.make_note(recording_id, template=template)
        if error or markdown is None:
            raise HTTPException(status_code=502, detail=error or "LLM не вернула заметки")
        processor.export(recording_id)
        return {"id": recording_id, "note": markdown, "model": config.model, "template": processor.note_template(recording, template)}

    @app.post("/recordings/{recording_id}/retranscribe", dependencies=admin)
    def retranscribe(recording_id: str, payload: RetranscribeRequest | None = None) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        model_id = (payload.model_id if payload and payload.model_id else recording.model_id) or DEFAULT_MODEL_ID
        try:
            get_model(model_id)
        except KeyError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not store.list_audio_channels(recording_id):
            raise HTTPException(status_code=409, detail="Аудио не найдено. Повторная расшифровка невозможна.")
        # Повторная расшифровка — задание (REL-5): HTTP не ждёт полчаса.
        job = processor.enqueue("retranscribe", recording_id, {"model": model_id})
        return {"id": recording_id, "status": "queued", "model_id": model_id, "job_id": job["id"], "segments": []}

    @app.get("/recordings/{recording_id}/export.md", dependencies=admin)
    def export_markdown(recording_id: str) -> Response:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        markdown = to_markdown(recording, store.get_segments(recording_id), store.get_note(recording_id))
        filename = safe_filename(recording.title, recording.id)
        disposition = f"attachment; filename=\"meeting-{recording.id}.md\"; filename*=UTF-8''{quote(filename)}"
        return Response(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": disposition},
        )

    @app.delete("/recordings/{recording_id}", dependencies=admin)
    def delete_recording(recording_id: str, permanent: bool = False) -> dict:
        """По умолчанию — в корзину на 30 дней (UX-17). permanent=true — сразу."""
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        with app.state.lock:
            writers = app.state.writers.pop(recording_id, None)
        for writer in (writers or {}).values():
            writer.discard()
        if permanent or writers:
            # Незаконченная запись не попадает в корзину: в ней нет звука целиком.
            store.delete_recording(recording_id)
            permanent = True
        else:
            store.trash_recording(recording_id)
        store.audit("master", "recording.delete", recording_id, {"permanent": permanent, "title": recording.title})
        bus.emit(
            "recording.deleted",
            {"recording": {"id": recording_id, "external_id": recording.external_id}, "permanent": permanent},
            recording_id,
        )
        return {"deleted": recording_id, "permanent": permanent, "trash_days": processor.trash_days}

    @app.post("/recordings/{recording_id}/restore", dependencies=admin)
    def restore_recording(recording_id: str) -> dict:
        if not store.restore_recording(recording_id):
            raise HTTPException(status_code=404, detail="Записи нет в корзине")
        recording = store.get_recording(recording_id)
        store.audit("master", "recording.restore", recording_id)
        bus.recording("recording.restored", recording)
        return _recording_payload(recording)

    @app.get("/trash", dependencies=admin)
    def trash(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        items = store.query_recordings(deleted=True, limit=limit)
        return {
            "trash_days": processor.trash_days,
            "recordings": [{**_recording_payload(item), "deleted_at": item.deleted_at} for item in items],
        }

    @app.get("/search", dependencies=admin)
    def search(q: str = Query(min_length=1, max_length=500), limit: int = Query(default=50, ge=1, le=200)) -> dict:
        return {"query": q, "results": store.search(q, limit)}

    @app.exception_handler(Exception)
    async def unhandled(_request: Request, error: Exception) -> JSONResponse:
        # Приложение не должно падать из-за одного запроса. Подробности —
        # только в журнале процесса (SEC-5).
        error_id = uuid.uuid4().hex[:8]
        logger.exception("MAS internal error %s", error_id)
        print(f"MAS internal error {error_id}: {type(error).__name__}: {error}", flush=True)
        return JSONResponse(
            status_code=500,
            content={"detail": f"Внутренняя ошибка {error_id}. Подробности в журнале MAS."},
        )

    # PWA-клиент отдаётся с того же адреса, что и API. Так нет CORS,
    # а телефону нужен один адрес. Папки может не быть в урезанной сборке.
    if WEB_DIR.is_dir():
        app.mount("/app", StaticFiles(directory=str(WEB_DIR), html=True), name="web")

        @app.get("/", include_in_schema=False)
        def web_root() -> RedirectResponse:
            return RedirectResponse(url="/app/")

    return app


PREFERRED_API_PORT = 8765


def pick_port(preferred: int | None = None) -> int:
    """Порт API. По умолчанию 8765: внешнему клиенту нужен предсказуемый адрес.

    Если порт занят, берётся следующий свободный из двадцати. Крайний случай —
    любой свободный порт: приложение важнее фиксированного номера.
    """
    if preferred is None:
        preferred = int(os.environ.get("MAS_PORT", "0") or 0)
    if preferred <= 0:
        preferred = int(os.environ.get("MAS_API_PORT", "0") or 0) or PREFERRED_API_PORT

    for offset in range(0, 20):
        candidate = preferred + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def lower_process_priority() -> bool:
    """Понижает приоритет процесса в Windows.

    Расшифровка не должна вытеснять Docker и WSL. Приоритет ниже обычного
    оставляет им время CPU. В других системах функция ничего не делает.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentProcess()
        # BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        return bool(kernel32.SetPriorityClass(handle, 0x00004000))
    except Exception:  # noqa: BLE001 — приоритет не критичен для работы
        return False


def main() -> None:
    import uvicorn

    lower_process_priority()
    port = pick_port()
    app = create_app()

    pool: ProviderPool = app.state.pool
    pool.start_watchdog()

    if audiosocket_enabled():
        server = AudioSocketServer(
            app.state.store,
            pool,
            calls=app.state.calls,
            model_id=os.environ.get("MAS_AUDIOSOCKET_MODEL", DEFAULT_MODEL_ID),
            channel=os.environ.get("MAS_AUDIOSOCKET_CHANNEL", "system"),
            host=os.environ.get("MAS_AUDIOSOCKET_HOST", "127.0.0.1"),
            port=audiosocket_port(),
        )
        try:
            bound = server.start()
            app.state.audiosocket = server
            print(f"AUDIOSOCKET={server.host}:{bound}", flush=True)
        except OSError as error:
            # Аудиосокет не критичен: HTTP API и запись с микрофона работают.
            print(f"MAS AudioSocket: не запущен: {error}", flush=True)

    # Порт печатаем до старта, чтобы оболочка успела прочитать строку.
    print(f"PORT={port}", flush=True)
    print(f"API=http://127.0.0.1:{port}", flush=True)

    # Прогрев модели идёт после открытия порта: /health отвечает сразу,
    # а первый запрос ждёт не сборку, а только окончание прогрева.
    if os.environ.get("MAS_ASR_PRELOAD", "").strip().lower() in {"1", "true", "yes", "on"}:
        def warmup() -> None:
            try:
                loaded = pool.preload(DEFAULT_MODEL_ID)
                print(f"MODEL={loaded}", flush=True)
            except Exception as error:  # noqa: BLE001 — прогрев не должен ронять сервер
                print(f"MAS preload: модель не загружена: {error}", flush=True)

        threading.Thread(target=warmup, name="mas-model-preload", daemon=True).start()

    host = os.environ.get("MAS_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"MAS: HTTP слушает {host}. Все данные закрыты ключом; Host проверяется.", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
