"""Публичный API MAS: HTTP, OpenAI-совместимый слой и WebSocket.

Правила:
- сервер слушает только loopback;
- каждый запрос к ``/api/v1``, ``/v1`` и ``/ws`` требует Bearer-токен;
- токен лежит в файле ``<data>/api-token`` с правами владельца;
- модель живёт в памяти ограниченное время и выгружается после простоя.

Модель держится загруженной, потому что интерактивный ввод голосом иначе
платит несколько секунд за каждую фразу. Освобождение делает сторож по
таймауту ``MAS_ASR_KEEPALIVE_S`` (по умолчанию 120 с).
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse

from .models import DEFAULT_MODEL_ID, ModelSpec, availability, get_model, list_models, model_to_dict
from .providers import AsrError, AsrProvider, create_provider
from .streaming import STREAM_RATE, StreamSession, pcm16_to_float, resample
from .types import AsrResult, AsrSegment, Channel

TOKEN_FILE_NAME = "api-token"
DEFAULT_KEEPALIVE_SECONDS = 120.0
# Форматы, которые MAS читает без внешних программ.
SUPPORTED_CONTENT = ("audio/wav", "audio/x-wav", "audio/wave", "application/octet-stream")


# --- Токен ------------------------------------------------------------------


def token_path(data_dir: Path) -> Path:
    return Path(data_dir) / TOKEN_FILE_NAME


def load_or_create_token(data_dir: Path) -> str:
    """Читает токен или создаёт новый. Файл доступен только владельцу."""
    path = token_path(data_dir)
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(24)
    path.write_text(value + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        # На Windows chmod ограничен, но файл лежит в профиле пользователя.
        pass
    return value


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key")


def require_token(request: Request) -> None:
    """Зависимость FastAPI для API v1: ключ с правом ``transcribe``.

    Главный токен проходит всегда. Ключ сервиса — если у него есть право
    ``transcribe`` (ADR 0016).
    """
    from .auth import principal_for

    principal = principal_for(request)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail="Нужен токен: Authorization: Bearer <токен из %APPDATA%\\MAS\\data\\api-token>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not principal.allows("transcribe"):
        raise HTTPException(status_code=403, detail="У ключа нет права transcribe")


# --- Пул провайдеров --------------------------------------------------------


class _LockedProvider:
    """Обёртка, которая не даёт двум потокам войти в модель одновременно.

    GigaAM и faster-whisper не потокобезопасны. Потоковые сессии вызывают
    ``transcribe`` из своих задач, поэтому доступ идёт через один замок.
    """

    def __init__(self, provider: AsrProvider, lock: threading.Lock) -> None:
        self._provider = provider
        self._lock = lock

    def transcribe(self, samples, sample_rate: int, channel):
        with self._lock:
            return self._provider.transcribe(samples, sample_rate, channel)

    def release(self) -> None:
        self._provider.release()


class ProviderPool:
    """Держит одну локальную модель загруженной и выгружает её по простою."""

    def __init__(self, keepalive_seconds: float | None = DEFAULT_KEEPALIVE_SECONDS) -> None:
        # None означает «не выгружать»: модель остаётся в памяти до выхода.
        self.keepalive = keepalive_seconds
        self._lock = threading.Lock()
        # Модель не потокобезопасна: расшифровка идёт строго по одному.
        self._transcribe_lock = threading.Lock()
        # Сборка модели идёт долго. Замок не даёт прогрузке и первому
        # запросу собрать две копии одной модели.
        self._build_lock = threading.Lock()
        self._provider: AsrProvider | None = None
        self._model_id: str | None = None
        self._last_used = 0.0
        # Сколько потоковых сессий держат модель. Пока счётчик больше нуля,
        # менять модель и выгружать её по простою нельзя.
        self._leases = 0
        self._stop = threading.Event()
        self._watchdog: threading.Thread | None = None

    def _build(self, spec: ModelSpec) -> AsrProvider:
        provider = create_provider(
            spec,
            api_key=os.environ.get(spec.key_env) if spec.key_env else None,
            base_url=os.environ.get("MAS_ASR_BASE_URL"),
            api_model=os.environ.get("MAS_ASR_MODEL"),
        )
        # Провайдер создаётся лениво: веса читаются только здесь. Прогрев
        # идёт под замком сборки, поэтому модель грузится один раз.
        provider.warmup()
        return provider

    def acquire(self, model_id: str) -> tuple[AsrProvider, ModelSpec]:
        """Возвращает провайдер модели. Старую модель освобождает."""
        spec = get_model(model_id)
        available, reason = availability(spec)
        if not available:
            raise AsrError(reason or f"Модель {model_id} недоступна")

        with self._lock:
            if self._provider is not None and self._model_id == model_id:
                self._last_used = time.monotonic()
                return self._provider, spec
            if self._leases > 0:
                raise AsrError(
                    f"Модель {self._model_id} занята потоком. "
                    f"Дождитесь завершения или завершите поток."
                )

        # Сборка идёт вне основного замка, но строго по одной за раз.
        # После ожидания проверяем снова: нужную модель мог собрать другой
        # поток, например прогрузка при старте.
        with self._build_lock:
            with self._lock:
                if self._provider is not None and self._model_id == model_id:
                    self._last_used = time.monotonic()
                    return self._provider, spec
                if self._leases > 0:
                    raise AsrError(
                        f"Модель {self._model_id} занята потоком. "
                        f"Дождитесь завершения или завершите поток."
                    )
                previous = self._provider
                self._provider = None
                self._model_id = None
                self._last_used = 0.0
            if previous is not None:
                previous.release()

            provider = self._build(spec)
            with self._lock:
                self._provider = provider
                self._model_id = model_id
                self._last_used = time.monotonic()
        return provider, spec

    def preload(self, model_id: str = DEFAULT_MODEL_ID) -> str | None:
        """Загружает модель заранее, чтобы первый запрос не ждал сборку.

        Ошибку не скрывает: вызывающий код решает, писать её в журнал или
        продолжать без прогрева.
        """
        self.acquire(model_id)
        return self.loaded_model

    def locked(self, provider: AsrProvider) -> AsrProvider:
        """Оборачивает провайдер общим замком расшифровки."""
        return _LockedProvider(provider, self._transcribe_lock)

    def transcribe(self, provider: AsrProvider, samples, sample_rate: int, channel):
        """Один вызов модели под общим замком."""
        with self._transcribe_lock:
            return provider.transcribe(samples, sample_rate, channel)

    def lease(self) -> None:
        """Потоковая сессия берёт модель в аренду."""
        with self._lock:
            self._leases += 1
            self._last_used = time.monotonic()

    def unlease(self) -> None:
        with self._lock:
            self._leases = max(0, self._leases - 1)
            self._last_used = time.monotonic()

    def touch(self) -> None:
        """Отмечает использование: сторож не выгрузит модель во время сессии."""
        with self._lock:
            if self._provider is not None:
                self._last_used = time.monotonic()

    @property
    def loaded_model(self) -> str | None:
        """Идентификатор модели в памяти. None, если память свободна."""
        with self._lock:
            return self._model_id

    def release_idle(self, now: float | None = None) -> bool:
        """Выгружает модель, если она не использовалась дольше keepalive."""
        if self.keepalive is None:
            # Режим «держать постоянно»: память освобождает только выход.
            return False
        moment = time.monotonic() if now is None else now
        with self._lock:
            if self._provider is None:
                return False
            if self._leases > 0:
                return False
            if moment - self._last_used <= self.keepalive:
                return False
            provider = self._provider
            self._provider = None
            self._model_id = None
        provider.release()
        return True

    def start_watchdog(self, interval: float = 5.0) -> None:
        if self._watchdog is not None:
            return

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.release_idle()
                except Exception:  # noqa: BLE001 — сторож не должен падать
                    pass

        self._watchdog = threading.Thread(target=loop, name="mas-model-watchdog", daemon=True)
        self._watchdog.start()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            provider = self._provider
            self._provider = None
            self._model_id = None
        if provider is not None:
            provider.release()


def keepalive_seconds() -> float | None:
    """Таймаут простоя модели. None — держать модель до выхода.

    Значение ``never`` (а также ``inf`` и ``none``) отключает выгрузку.
    Число 0 по-прежнему означает «выгрузить сразу после запроса».
    """
    raw = os.environ.get("MAS_ASR_KEEPALIVE_S")
    if raw:
        text = raw.strip().lower()
        if text in {"never", "inf", "none"}:
            return None
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_KEEPALIVE_SECONDS


# --- Разбор аудио -----------------------------------------------------------


def _wav_format(data: bytes) -> tuple[int, int, int, int, bytes]:
    """Разбирает WAV: формат, каналы, частоту, разрядность и звук.

    ``wave`` из стандартной библиотеки не читает WAV с плавающей точкой.
    Поэтому заголовок разбирается вручную. Поддержаны PCM (тег 1) и IEEE
    float (тег 3), в том числе WAVE_FORMAT_EXTENSIBLE.
    """
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("Не WAV: нет заголовка RIFF/WAVE")

    tag = channels = rate = bits = None
    frames: bytes | None = None
    offset = 12
    while offset + 8 <= len(data):
        chunk_id = data[offset : offset + 4]
        size = int.from_bytes(data[offset + 4 : offset + 8], "little")
        body = data[offset + 8 : offset + 8 + size]
        if chunk_id == b"fmt ":
            if len(body) < 16:
                raise ValueError("Повреждён блок fmt в WAV")
            raw_tag = int.from_bytes(body[0:2], "little")
            channels = int.from_bytes(body[2:4], "little")
            rate = int.from_bytes(body[4:8], "little")
            bits = int.from_bytes(body[14:16], "little")
            # Extensible: настоящий формат лежит в первых двух байтах GUID.
            if raw_tag == 0xFFFE and len(body) >= 26:
                raw_tag = int.from_bytes(body[24:26], "little")
            tag = raw_tag
        elif chunk_id == b"data":
            frames = body
            break
        offset += 8 + size + (size & 1)

    if tag is None or frames is None or not channels or not rate:
        raise ValueError("В WAV нет блоков fmt или data")
    if tag not in (1, 3):
        raise ValueError(f"Неподдержанный формат WAV: тег {tag}")
    return tag, channels, rate, bits or 0, frames


def _read_wav(data: bytes) -> tuple[np.ndarray, int]:
    """WAV PCM 8/16/32 бита или float32 → моно float32 и частота."""
    tag, channels, rate, bits, frames = _wav_format(data)

    if bits == 8 and tag == 1:
        samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif bits == 16 and tag == 1:
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif bits == 24 and tag == 1:
        raw = np.frombuffer(frames, dtype=np.uint8)
        raw = raw[: raw.size - raw.size % 3].reshape(-1, 3)
        values = (
            raw[:, 0].astype(np.int32)
            | (raw[:, 1].astype(np.int32) << 8)
            | (raw[:, 2].astype(np.int32) << 16)
        )
        # Знаковое расширение 24 бит до 32.
        values = np.where(values & 0x800000, values - 0x1000000, values)
        samples = values.astype(np.float32) / 8388608.0
    elif bits == 32 and tag == 1:
        samples = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    elif bits == 32 and tag == 3:
        samples = np.frombuffer(frames, dtype="<f4").astype(np.float32)
        np.clip(samples, -1.0, 1.0, out=samples)
    else:
        raise ValueError(f"Неподдержанная разрядность WAV: {bits} бит, формат {tag}")

    if channels > 1:
        # Неполный последний кадр отбрасывается.
        usable = samples.size - samples.size % channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    return samples.astype(np.float32, copy=False), rate


def decode_audio(data: bytes, filename: str | None = None) -> tuple[np.ndarray, int]:
    """Читает WAV или сырой PCM16. Возвращает моно float32 и частоту.

    Другие форматы (WebM, MP3, M4A) сознательно не поддержаны: их разбор
    требует ffmpeg. Вызывающий клиент должен присылать WAV или PCM.
    """
    if not data:
        raise ValueError("Пустое тело запроса")

    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return _read_wav(data)

    from .media import decode_channels, is_compressed, to_mono

    if is_compressed(data):
        # Сжатый файл читает ffmpeg, если он установлен. Иначе MediaError
        # (наследник ValueError) с подсказкой — ответ 415.
        channels, rate = decode_channels(data)
        return to_mono(channels), rate

    # Сырой PCM16 little-endian. Частота по умолчанию 16 кГц.
    if len(data) % 2:
        data = data[:-1]
    return pcm16_to_float(data), STREAM_RATE


async def read_limited(file: UploadFile) -> bytes:
    """Читает загрузку частями и отвечает 413 сверх ``MAS_MAX_UPLOAD_MB``."""
    from .media import max_upload_bytes

    limit = max_upload_bytes()
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail=f"Файл больше {limit // (1024 * 1024)} МБ (MAS_MAX_UPLOAD_MB)")
        chunks.append(chunk)
    return b"".join(chunks)


def _segments(payload: AsrResult) -> list[dict]:
    return [
        {
            "channel": segment.channel,
            "start": round(segment.start, 3),
            "end": round(segment.end, 3),
            "text": segment.text,
            "language": segment.language,
            "probability": segment.probability,
        }
        for segment in payload.segments
    ]


def _stamp(seconds: float, comma: bool = True) -> str:
    milliseconds = int(round(max(0.0, seconds) * 1000))
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    separator = "," if comma else "."
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{millis:03d}"


def to_srt(segments: list[AsrSegment]) -> str:
    lines: list[str] = []
    for index, segment in enumerate(segments, start=1):
        lines.append(str(index))
        lines.append(f"{_stamp(segment.start)} --> {_stamp(segment.end)}")
        lines.append(segment.text.strip())
        lines.append("")
    return "\n".join(lines)


def to_vtt(segments: list[AsrSegment]) -> str:
    lines = ["WEBVTT", ""]
    for segment in segments:
        lines.append(f"{_stamp(segment.start, comma=False)} --> {_stamp(segment.end, comma=False)}")
        lines.append(segment.text.strip())
        lines.append("")
    return "\n".join(lines)


def _format_payload(result: AsrResult, response_format: str) -> object:
    response_format = (response_format or "json").lower()
    if response_format == "text":
        return PlainTextResponse(result.text)
    if response_format == "srt":
        return PlainTextResponse(to_srt(result.segments), media_type="application/x-subrip")
    if response_format == "vtt":
        return PlainTextResponse(to_vtt(result.segments), media_type="text/vtt")
    if response_format == "verbose_json":
        return {
            "task": "transcribe",
            "language": result.language,
            "duration": round(
                max((segment.end for segment in result.segments), default=0.0),
                3,
            ),
            "text": result.text,
            "model": result.model_id,
            "segments": _segments(result),
        }
    return {"text": result.text}


# --- Маршруты ---------------------------------------------------------------


def build_router() -> APIRouter:
    """Создаёт маршруты API. Один экземпляр на приложение."""
    router = APIRouter()

    def pool(request: Request) -> ProviderPool:
        return request.app.state.pool

    @router.get("/api/v1/health", dependencies=[Depends(require_token)])
    def api_health(request: Request) -> dict:
        current: ProviderPool = pool(request)
        return {
            "status": "ok",
            "service": "mas",
            "version": request.app.version,
            "model_loaded": getattr(current, "loaded_model", None),
            "capabilities": {
                "http_transcribe": True,
                "websocket_stream": True,
                "audiosocket": bool(request.app.state.audiosocket),
                "formats": ["wav", "pcm16"],
            },
        }

    @router.get("/v1/models", dependencies=[Depends(require_token)])
    def openai_models() -> dict:
        data = []
        for spec in list_models():
            available, reason = availability(spec)
            entry = {
                "id": spec.id,
                "object": "model",
                "owned_by": "mas",
                "created": 0,
                "kind": spec.kind,
                "available": available,
            }
            if reason:
                entry["unavailable_reason"] = reason
            data.append(entry)
        return {"object": "list", "data": data}

    @router.get("/api/v1/models", dependencies=[Depends(require_token)])
    def native_models() -> dict:
        items = []
        for spec in list_models():
            available, reason = availability(spec)
            items.append(model_to_dict(spec, available, reason))
        return {"default": DEFAULT_MODEL_ID, "models": items}

    async def _transcribe_upload(
        request: Request,
        file: UploadFile,
        model: str | None,
        channel: str,
    ) -> AsrResult:
        data = await read_limited(file)
        try:
            samples, rate = decode_audio(data, file.filename)
        except ValueError as error:
            raise HTTPException(status_code=415, detail=str(error)) from error

        model_id = (model or DEFAULT_MODEL_ID).strip()
        try:
            provider, spec = pool(request).acquire(model_id)
        except KeyError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except AsrError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

        prepared = resample(samples, rate, STREAM_RATE)
        try:
            result = pool(request).transcribe(
                provider, prepared, STREAM_RATE, _channel(channel)
            )
        except AsrError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        pool(request).touch()
        result.model_id = spec.id
        return result

    @router.post("/api/v1/transcribe", dependencies=[Depends(require_token)])
    async def native_transcribe(
        request: Request,
        file: UploadFile = File(...),
        model: str | None = Form(default=None),
        channel: str = Form(default="system"),
        response_format: str = Form(default="verbose_json"),
    ):
        result = await _transcribe_upload(request, file, model, channel)
        payload = _format_payload(result, response_format)
        if hasattr(payload, "body"):
            return payload
        return JSONResponse(payload)

    @router.post("/v1/audio/transcriptions", dependencies=[Depends(require_token)])
    async def openai_transcribe(
        request: Request,
        file: UploadFile = File(...),
        model: str | None = Form(default=None),
        response_format: str = Form(default="json"),
        language: str | None = Form(default=None),  # noqa: ARG001 — совместимость API
        prompt: str | None = Form(default=None),  # noqa: ARG001 — совместимость API
        temperature: float | None = Form(default=None),  # noqa: ARG001
    ):
        result = await _transcribe_upload(request, file, model, "system")
        payload = _format_payload(result, response_format)
        if hasattr(payload, "body"):
            return payload
        return JSONResponse(payload)

    @router.websocket("/ws/transcribe")
    async def stream_transcribe(
        websocket: WebSocket,
        model: str = Query(default=DEFAULT_MODEL_ID),
        channel: str = Query(default="system"),
        sample_rate: int = Query(default=STREAM_RATE, ge=8000, le=48000),
    ) -> None:
        import asyncio

        from .auth import websocket_principal

        principal = websocket_principal(websocket)
        if principal is None or not principal.allows("transcribe"):
            await websocket.close(code=4401)
            return

        await websocket.accept()
        pool_ref: ProviderPool = websocket.app.state.pool
        try:
            provider, spec = pool_ref.acquire(model)
        except (KeyError, AsrError) as error:
            await websocket.send_json({"type": "error", "error": str(error)})
            await websocket.close(code=4400)
            return

        pool_ref.lease()
        session = StreamSession(
            pool_ref.locked(provider), channel=_channel(channel), sample_rate=sample_rate
        )
        await websocket.send_json(
            {"type": "ready", "model": spec.id, "sample_rate": sample_rate, "channel": channel}
        )

        emitted = 0
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    samples = pcm16_to_float(message["bytes"])
                    samples = resample(samples, sample_rate, STREAM_RATE)
                    segments = await asyncio.to_thread(session.feed, samples)
                    pool_ref.touch()
                    if segments:
                        emitted += len(segments)
                        await websocket.send_json(
                            {
                                "type": "partial",
                                "text": " ".join(s.text for s in segments),
                                "full_text": session.text,
                                "segments": [_stream_dict(s) for s in segments],
                            }
                        )
                    continue

                text = message.get("text") or ""
                if text:
                    payload = _json_or_empty(text)
                    if payload.get("type") in {"stop", "flush", "close"}:
                        tail = await asyncio.to_thread(session.flush)
                        pool_ref.touch()
                        await websocket.send_json(
                            {
                                "type": "final",
                                "text": session.text,
                                "segments": [_stream_dict(s) for s in session.segments],
                            }
                        )
                        break
        except WebSocketDisconnect:
            pass
        finally:
            pool_ref.unlease()
            try:
                await websocket.close()
            except RuntimeError:
                pass

    return router


def _channel(value: str | None) -> Channel:
    return "mic" if (value or "").lower() == "mic" else "system"


def _json_or_empty(text: str) -> dict:
    import json

    try:
        payload = json.loads(text)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _stream_dict(segment) -> dict:
    return {
        "start": round(segment.start, 3),
        "end": round(segment.end, 3),
        "text": segment.text,
        "channel": segment.channel,
        "language": segment.language,
        "probability": segment.probability,
    }
