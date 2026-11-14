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

Публичный API (нужен Bearer-токен, файл ``api-token`` в каталоге данных):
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

import mimetypes
import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import PROTOCOL_VERSION, __version__
from .api import ProviderPool, build_router, keepalive_seconds, load_or_create_token
from .audiosocket import AudioSocketServer, env_enabled as audiosocket_enabled, env_port as audiosocket_port
from .export import safe_filename, to_markdown, write_export
from .models import (
    DEFAULT_MODEL_ID,
    availability as _availability,
    get_model,
    list_models,
    model_to_dict,
)
from .notes import LLMConfig, NoteError, generate_note
from .providers import AsrError, create_provider
from .store import AudioInfo, ChannelWriter, Recording, Store, iter_audio_blocks
from .types import AsrResult, AsrSegment, merge_channels

SAMPLE_RATE = 48000
# PWA-клиент лежит внутри пакета, поэтому путь работает и в собранной версии.
WEB_DIR = Path(__file__).resolve().parent / "web"
mimetypes.add_type("application/manifest+json", ".webmanifest")
# Один блок расшифровки: 5 минут. В памяти живёт около 58 МБ звука.
BLOCK_SECONDS = 300.0
# Запас вперёд, чтобы модель видела конец фразы на границе блоков.
BLOCK_OVERLAP_SECONDS = 2.0
# Канал тише -55 dBFS и длиннее 5 с не отправляем в модель.
SILENCE_DBFS = -55.0
SILENCE_MIN_SECONDS = 5.0


class CreateRecording(BaseModel):
    title: str = ""
    model_id: str = DEFAULT_MODEL_ID


class RenameRecording(BaseModel):
    title: str = Field(min_length=0, max_length=200)


class RetranscribeRequest(BaseModel):
    model_id: str | None = None


def _segments_as_dicts(segments: list[AsrSegment]) -> list[dict]:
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


def create_app(data_dir: Path | None = None) -> FastAPI:
    base = data_dir or Path(os.environ.get("MAS_DATA_DIR", Path.home() / ".mas"))
    store = Store(base / "mas.db", base / "audio")

    app = FastAPI(title="MAS sidecar", version=__version__)
    app.state.store = store
    # Открытые писатели каналов: recording_id -> channel -> ChannelWriter.
    # Звук сразу идёт на диск, в памяти остаются только счётчики.
    app.state.writers = {}
    app.state.lock = threading.Lock()
    # Модель faster-whisper нельзя безопасно использовать из двух потоков.
    app.state.transcribe_lock = threading.Lock()
    # Публичный API: токен создаётся один раз и лежит в каталоге данных.
    app.state.api_token = load_or_create_token(base)
    app.state.pool = ProviderPool(keepalive_seconds())
    # AudioSocket поднимает main(): в тестах TCP-сервер не нужен.
    app.state.audiosocket = None

    app.include_router(build_router())

    def _is_silent(info: AudioInfo) -> bool:
        """Тихий канал не тратит время модели."""
        return info.duration >= SILENCE_MIN_SECONDS and info.rms_dbfs <= SILENCE_DBFS

    def _transcribe_channel(provider, channel: str, info: AudioInfo) -> AsrResult:
        """Расшифровывает канал блоками, чтобы не держать звук в памяти."""
        started = time.monotonic()
        segments: list[AsrSegment] = []
        language: str | None = None
        for block in iter_audio_blocks(
            info.path,
            block_seconds=BLOCK_SECONDS,
            overlap_seconds=BLOCK_OVERLAP_SECONDS,
        ):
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

    def _transcribe(
        recording: Recording,
        model_id: str,
        audio: dict[str, AudioInfo],
    ) -> list[AsrSegment]:
        """Расшифровывает каналы и сохраняет сегменты. Бросает AsrError."""
        spec = get_model(model_id)
        available, reason = _availability(spec)
        if not available:
            raise AsrError(reason or f"Модель {model_id} недоступна")

        store.set_status(recording.id, "transcribing")
        # Тихий канал не отправляем в модель: это экономит время и память.
        targets = [
            (name, info)
            for name, info in audio.items()
            if info.samples > 0 and not _is_silent(info)
        ]
        if not targets:
            store.replace_segments(recording.id, [])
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
                results.append(_transcribe_channel(provider, name, info))
        finally:
            # Освобождаем модель сразу после задания: память нужна Docker и WSL.
            release = getattr(provider, "release", None)
            if callable(release):
                release()
        merged = merge_channels(results)
        store.replace_segments(recording.id, merged)
        return merged

    def _export(recording: Recording) -> str | None:
        """Пишет Markdown в папку автоэкспорта. Ошибка не ломает запись."""
        export_dir = os.environ.get("MAS_EXPORT_DIR")
        if not export_dir:
            return None
        try:
            path = write_export(
                recording,
                store.get_segments(recording.id),
                store.get_note(recording.id),
                export_dir,
            )
        except OSError as error:
            print(f"MAS export error: {error}", flush=True)
            return None
        return str(path)

    def _auto_note(recording: Recording, segments: list[dict]) -> tuple[str | None, str | None]:
        """Пробует собрать заметки. Ошибка не ломает расшифровку."""
        config = LLMConfig.from_env()
        if not config.configured or not segments:
            return None, None
        try:
            markdown = generate_note(segments, recording.title, config=config)
        except NoteError as error:
            return None, str(error)
        store.save_note(recording.id, markdown)
        return markdown, None

    def _process_recording(recording_id: str, model_id: str, audio: dict[str, AudioInfo]) -> None:
        """Фоновое задание: расшифровка, заметки и автоэкспорт.

        Запись уже сохранена в базе и в WAV. Поэтому сбой задания не теряет
        аудио: статус становится ``failed``, файл остаётся на диске.
        """
        recording = store.get_recording(recording_id)
        if recording is None:
            return
        try:
            with app.state.transcribe_lock:
                merged = _transcribe(recording, model_id, audio)
        except (AsrError, KeyError) as error:
            store.set_status(recording_id, "failed", str(error))
            return
        except Exception as error:  # noqa: BLE001 — поток не должен умирать молча
            store.set_status(recording_id, "failed", f"Внутренняя ошибка: {error}")
            return

        segments = _segments_as_dicts(merged)
        _auto_note(recording, segments)
        _export(recording)
        store.set_status(recording_id, "done")

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "protocol": PROTOCOL_VERSION,
            "data_dir": str(base),
        }

    @app.get("/config")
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
        }

    @app.get("/models")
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

    @app.post("/recordings")
    def create_recording(payload: CreateRecording) -> dict:
        try:
            get_model(payload.model_id)
        except KeyError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

        recording = store.create_recording(payload.title, payload.model_id)
        with app.state.lock:
            app.state.writers[recording.id] = {}
        return {"id": recording.id, "started_at": recording.started_at, "model_id": recording.model_id}

    @app.post("/recordings/{recording_id}/chunk")
    async def add_chunk(recording_id: str, request: Request, channel: str = Query(pattern="^(mic|system)$")) -> dict:
        """Принимает сырой PCM: int16, моно, 48 кГц, little-endian."""
        if store.get_recording(recording_id) is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")

        body = await request.body()
        if not body:
            return {"accepted": 0}

        samples = np.frombuffer(body, dtype=np.int16).astype(np.float32) / 32768.0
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
        return {"accepted": int(samples.size)}

    @app.post("/recordings/{recording_id}/stop")
    def stop_recording(recording_id: str) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")

        with app.state.lock:
            writers = app.state.writers.pop(recording_id, None)
        if writers is None:
            raise HTTPException(status_code=409, detail="Запись уже завершена")

        # Закрываем WAV: заголовок получает точный размер. В памяти остаются
        # только сведения о каналах, а не звук.
        audio: dict[str, AudioInfo] = {}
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
                name: {
                    "samples": info.samples,
                    "seconds": info.duration,
                    "rms_dbfs": round(info.rms_dbfs, 1),
                }
                for name, info in audio.items()
            },
        )

        # Расшифровка и заметки идут в фоне. Остановка возвращает управление
        # сразу, чтобы можно было начать следующую запись.
        store.set_status(recording_id, "processing")
        worker = threading.Thread(
            target=_process_recording,
            args=(recording_id, recording.model_id, audio),
            name=f"mas-process-{recording_id}",
            daemon=True,
        )
        worker.start()
        return {
            "id": recording_id,
            "status": "processing",
            "duration": duration,
            "error": None,
            "segments": [],
            "note": None,
            "note_error": None,
        }

    @app.get("/recordings")
    def recordings(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        items = store.list_recordings(limit)
        return {
            "recordings": [
                {
                    "id": item.id,
                    "title": item.title,
                    "started_at": item.started_at,
                    "duration": item.duration,
                    "status": item.status,
                    "model_id": item.model_id,
                    "error": item.error,
                    "has_note": store.get_note(item.id) is not None,
                    "has_audio": bool(store.list_audio_channels(item.id)),
                }
                for item in items
            ]
        }

    @app.get("/recordings/{recording_id}")
    def recording_detail(recording_id: str) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        return {
            "id": recording.id,
            "title": recording.title,
            "started_at": recording.started_at,
            "duration": recording.duration,
            "status": recording.status,
            "model_id": recording.model_id,
            "error": recording.error,
            "channels": recording.channels,
            "segments": store.get_segments(recording_id),
            "note": store.get_note(recording_id),
            "has_audio": bool(store.list_audio_channels(recording_id)),
        }

    @app.patch("/recordings/{recording_id}")
    def rename_recording(recording_id: str, payload: RenameRecording) -> dict:
        if not store.update_title(recording_id, payload.title.strip()):
            raise HTTPException(status_code=404, detail="Запись не найдена")
        return {"id": recording_id, "title": payload.title.strip()}

    @app.post("/recordings/{recording_id}/note")
    def create_note(recording_id: str) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        segments = store.get_segments(recording_id)
        if not segments:
            raise HTTPException(status_code=409, detail="Нет расшифровки: сначала расшифруйте запись")

        config = LLMConfig.from_env()
        if not config.configured:
            raise HTTPException(
                status_code=503,
                detail="Нет ключа LLM. Задайте MAS_LLM_API_KEY или OPENAI_API_KEY.",
            )
        try:
            markdown = generate_note(segments, recording.title, config=config)
        except NoteError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        store.save_note(recording_id, markdown)
        _export(recording)
        return {"id": recording_id, "note": markdown, "model": config.model}

    @app.post("/recordings/{recording_id}/retranscribe")
    def retranscribe(recording_id: str, payload: RetranscribeRequest | None = None) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")

        model_id = (payload.model_id if payload and payload.model_id else recording.model_id) or DEFAULT_MODEL_ID
        try:
            get_model(model_id)
        except KeyError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

        # Читаем только сведения о файлах. Звук загружается блоками в
        # background-задании, поэтому часовая запись не занимает память.
        audio: dict[str, AudioInfo] = {}
        for name in ("mic", "system"):
            info = store.audio_info(recording_id, name)
            if info is not None:
                audio[name] = info
        if not audio:
            raise HTTPException(
                status_code=409,
                detail="Аудио не найдено. Повторная расшифровка невозможна.",
            )

        try:
            with app.state.transcribe_lock:
                merged = _transcribe(recording, model_id, audio)
        except (AsrError, KeyError) as error:
            store.set_status(recording_id, "failed", str(error))
            raise HTTPException(status_code=502, detail=str(error)) from error

        store.set_status(recording_id, "done")
        _export(recording)
        return {
            "id": recording_id,
            "status": "done",
            "model_id": model_id,
            "segments": _segments_as_dicts(merged),
        }

    @app.get("/recordings/{recording_id}/export.md")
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

    @app.delete("/recordings/{recording_id}")
    def delete_recording(recording_id: str) -> dict:
        if store.get_recording(recording_id) is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        with app.state.lock:
            writers = app.state.writers.pop(recording_id, None)
        for writer in (writers or {}).values():
            writer.discard()
        store.delete_recording(recording_id)
        return {"deleted": recording_id}

    @app.get("/search")
    def search(q: str = Query(min_length=1), limit: int = 50) -> dict:
        try:
            results = store.search(q, limit)
        except Exception as error:  # noqa: BLE001 — FTS5 ругается на синтаксис запроса
            raise HTTPException(status_code=400, detail=f"Некорректный запрос: {error}") from error
        return {"query": q, "results": results}

    @app.exception_handler(Exception)
    async def unhandled(_request: Request, error: Exception) -> JSONResponse:
        # Приложение не должно падать из-за одного запроса.
        return JSONResponse(
            status_code=500,
            content={"detail": f"Внутренняя ошибка: {error}"},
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

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
