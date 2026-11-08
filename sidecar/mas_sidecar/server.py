"""HTTP-сервер sidecar.

Слушает только 127.0.0.1 на свободном порту. Порт печатает в stdout строкой
PORT=<n>, чтобы оболочка его прочитала.

Эндпоинты:
  GET  /health              версия протокола и статус
  GET  /models              список моделей: локальные и облачные
  POST /recordings          создать запись
  POST /recordings/{id}/chunk   принять PCM-кадр
  POST /recordings/{id}/stop    завершить и расшифровать
  GET  /recordings          список записей
  GET  /recordings/{id}     состояние, сегменты, заметка
  DELETE /recordings/{id}   удалить
  GET  /search?q=           поиск по расшифровкам
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import PROTOCOL_VERSION, __version__
from .models import DEFAULT_MODEL_ID, get_model, list_models
from .providers import AsrError, create_provider
from .store import Store
from .types import merge_channels

SAMPLE_RATE = 48000


class CreateRecording(BaseModel):
    title: str = ""
    model_id: str = DEFAULT_MODEL_ID


class ChunkMeta(BaseModel):
    channel: str = Field(pattern="^(mic|system)$")


def _model_to_dict(spec, available: bool, reason: str | None) -> dict:
    return {
        "id": spec.id,
        "label": spec.label,
        "kind": spec.kind,
        "provider": spec.provider,
        "description": spec.description,
        "size_mb": spec.size_mb,
        "key_env": spec.key_env,
        "russian": spec.russian,
        "needs_gpu": spec.needs_gpu,
        "notes": spec.notes,
        "available": available,
        "unavailable_reason": reason,
    }


def _availability(spec) -> tuple[bool, str | None]:
    """Проверяет, можно ли использовать модель прямо сейчас."""
    if spec.kind == "local":
        return True, None
    if spec.provider == "custom":
        # Свой сервер: ключ не обязателен, адрес задаёт пользователь.
        return True, None
    if spec.key_env and not os.environ.get(spec.key_env):
        return False, f"нет ключа: задайте {spec.key_env}"
    return True, None


def create_app(data_dir: Path | None = None) -> FastAPI:
    base = data_dir or Path(os.environ.get("MAS_DATA_DIR", Path.home() / ".mas"))
    store = Store(base / "mas.db", base / "audio")

    app = FastAPI(title="MAS sidecar", version=__version__)
    app.state.store = store
    # Буферы каналов: recording_id -> channel -> список массивов float32.
    app.state.buffers = {}
    app.state.lock = threading.Lock()

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "protocol": PROTOCOL_VERSION,
            "data_dir": str(base),
        }

    @app.get("/models")
    def models() -> dict:
        items = []
        for spec in list_models():
            available, reason = _availability(spec)
            items.append(_model_to_dict(spec, available, reason))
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
            app.state.buffers[recording.id] = {"mic": [], "system": []}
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
            buffers = app.state.buffers.get(recording_id)
            if buffers is None:
                raise HTTPException(status_code=409, detail="Запись уже завершена")
            buffers[channel].append(samples)
        return {"accepted": int(samples.size)}

    @app.post("/recordings/{recording_id}/stop")
    def stop_recording(recording_id: str) -> dict:
        recording = store.get_recording(recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")

        with app.state.lock:
            buffers = app.state.buffers.pop(recording_id, None)
        if buffers is None:
            raise HTTPException(status_code=409, detail="Запись уже завершена")

        channels = {}
        for name, chunks in buffers.items():
            if not chunks:
                channels[name] = np.zeros(0, dtype=np.float32)
                continue
            channels[name] = np.concatenate(chunks)

        duration = max((len(data) / SAMPLE_RATE for data in channels.values()), default=0.0)
        store.set_duration(recording_id, duration)
        store.set_channels(
            recording_id,
            {name: {"samples": int(len(data)), "seconds": len(data) / SAMPLE_RATE} for name, data in channels.items()},
        )

        spec = get_model(recording.model_id)
        available, reason = _availability(spec)
        if not available:
            store.set_status(recording_id, "pending", reason)
            return {
                "id": recording_id,
                "status": "pending",
                "duration": duration,
                "error": reason,
                "segments": [],
            }

        store.set_status(recording_id, "transcribing")
        try:
            provider = create_provider(
                spec,
                api_key=os.environ.get(spec.key_env) if spec.key_env else None,
                base_url=os.environ.get("MAS_ASR_BASE_URL"),
                api_model=os.environ.get("MAS_ASR_MODEL"),
            )
            results = []
            for name, data in channels.items():
                if data.size == 0:
                    continue
                results.append(provider.transcribe(data, SAMPLE_RATE, name))
            merged = merge_channels(results)
            store.add_segments(recording_id, merged)
            store.set_status(recording_id, "done")
        except AsrError as error:
            # Аудио уже сохранено в буфере записи, поэтому запись не теряется.
            store.set_status(recording_id, "failed", str(error))
            return {
                "id": recording_id,
                "status": "failed",
                "duration": duration,
                "error": str(error),
                "segments": [],
            }

        return {
            "id": recording_id,
            "status": "done",
            "duration": duration,
            "error": None,
            "segments": store.get_segments(recording_id),
        }

    @app.get("/recordings")
    def recordings(limit: int = 100) -> dict:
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
        }

    @app.delete("/recordings/{recording_id}")
    def delete_recording(recording_id: str) -> dict:
        if store.get_recording(recording_id) is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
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

    return app


def pick_port() -> int:
    """Свободный порт на loopback."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> None:
    import uvicorn

    port = int(os.environ.get("MAS_PORT", "0")) or pick_port()
    app = create_app()
    # Порт печатаем до старта, чтобы оболочка успела прочитать строку.
    print(f"PORT={port}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
