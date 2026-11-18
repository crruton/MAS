"""Интеграционный API v2: записи, задания, поиск, события, вебхуки, ключи, звонки.

Справочник — docs/API-V2.md. Решения — ADR 0016, 0017, 0018.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .api import _stream_dict, read_limited, to_srt, to_vtt
from .auth import Principal, SCOPES, require, require_any, websocket_principal
from .events import EVENT_TYPES, envelope, parse_event_id
from .export import to_markdown
from .calls import consent_notice
from .media import MediaError, check_url, ffmpeg_path
from .models import DEFAULT_MODEL_ID, availability, get_model, list_models, model_to_dict
from .notes import TEMPLATES, LLMConfig, list_templates
from .streaming import STREAM_RATE, StreamSession, pcm16_to_float, resample
from .types import AsrSegment

V2 = "/api/v2"
MAX_METADATA_BYTES = 16 * 1024
SOURCES = ("desktop", "mobile", "api", "telephony")
STATUSES = ("recording", "queued", "processing", "transcribing", "done", "failed")

TITLES = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    413: "Payload Too Large",
    415: "Unsupported Media Type",
    421: "Misdirected Request",
    422: "Unprocessable Content",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
}
CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    413: "too_large",
    415: "unsupported_media",
    421: "misdirected",
    422: "validation_error",
    429: "rate_limited",
    500: "internal",
    502: "upstream_error",
    503: "unavailable",
}


# --- Ошибки ---------------------------------------------------------------


class Problem(StarletteHTTPException):
    def __init__(self, status: int, detail: str, code: str | None = None, headers: dict | None = None) -> None:
        super().__init__(status_code=status, detail=detail, headers=headers)
        self.code = code or CODES.get(status, "error")


def problem_response(status: int, code: str | None, detail, headers: dict | None = None, extra: dict | None = None) -> JSONResponse:
    body = {
        "type": f"https://mas.local/errors/{(code or CODES.get(status, 'error')).replace('_', '-')}",
        "title": TITLES.get(status, "Error"),
        "status": status,
        "code": code or CODES.get(status, "error"),
        "detail": detail,
    }
    if extra:
        body.update(extra)
    return JSONResponse(body, status_code=status, media_type="application/problem+json", headers=headers)


def install_problem_handlers(app) -> None:
    """Ошибки под /api/v2 приходят в application/problem+json (RFC 9457)."""
    from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler

    async def on_http(request: Request, error: StarletteHTTPException):
        if request.url.path.startswith(V2):
            return problem_response(error.status_code, getattr(error, "code", None), error.detail, getattr(error, "headers", None))
        return await http_exception_handler(request, error)

    async def on_validation(request: Request, error: RequestValidationError):
        if request.url.path.startswith(V2):
            errors = [
                {"field": ".".join(str(part) for part in item.get("loc", ())[1:]), "message": item.get("msg")}
                for item in error.errors()
            ]
            return problem_response(422, "validation_error", "Поля запроса не прошли проверку", extra={"errors": errors})
        return await request_validation_exception_handler(request, error)

    app.add_exception_handler(StarletteHTTPException, on_http)
    app.add_exception_handler(RequestValidationError, on_validation)


# --- Помощники ------------------------------------------------------------


def _store(request: Request):
    return request.app.state.store


def _processor(request: Request):
    return request.app.state.processor


def _encode_cursor(started_at: float, recording_id: str) -> str:
    return base64.urlsafe_b64encode(f"{started_at!r}|{recording_id}".encode()).decode().rstrip("=")


def _decode_cursor(value: str | None) -> tuple[float, str] | None:
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        started, recording_id = base64.urlsafe_b64decode(padded).decode().split("|", 1)
        return float(started), recording_id
    except (ValueError, UnicodeDecodeError) as error:
        raise Problem(400, "Неверный cursor") from error


def _json_field(value: str | None, name: str) -> dict:
    if value is None or value == "":
        return {}
    if len(value.encode("utf-8")) > MAX_METADATA_BYTES:
        raise Problem(400, f"{name} больше 16 КБ")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise Problem(400, f"{name}: неверный JSON") from error
    if not isinstance(parsed, dict):
        raise Problem(400, f"{name} должен быть JSON-объектом")
    return parsed


def _with_template(metadata: dict, template) -> dict:
    if not template:
        return metadata
    if template not in TEMPLATES:
        raise Problem(400, f"note_template: одно из {', '.join(TEMPLATES)}")
    return {**metadata, "note_template": str(template)}


def _check_dict(value: dict | None, name: str) -> dict:
    value = value or {}
    if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > MAX_METADATA_BYTES:
        raise Problem(400, f"{name} больше 16 КБ")
    return value


def _model(model: str | None) -> str:
    model_id = (model or DEFAULT_MODEL_ID).strip()
    try:
        get_model(model_id)
    except KeyError as error:
        raise Problem(400, f"Неизвестная модель {model_id}. Список — GET /api/v2/models") from error
    return model_id


def recording_view(store, recording, include: set[str] | None = None) -> dict:
    include = include or set()
    item = {
        "id": recording.id,
        "title": recording.title,
        "status": recording.status,
        "source": recording.source,
        "external_id": recording.external_id,
        "metadata": recording.metadata or {},
        "speakers": recording.speakers or {},
        "model_id": recording.model_id,
        "started_at": recording.started_at,
        "updated_at": recording.updated_at,
        "duration": recording.duration,
        "error": recording.error,
        "has_note": store.get_note(recording.id) is not None,
        "has_audio": bool(store.list_audio_channels(recording.id)),
        "channels": recording.channels,
    }
    if "segments" in include:
        item["segments"] = store.get_segments(recording.id)
    if "note" in include:
        item["note"] = store.get_note(recording.id)
    return item


def job_view(job: dict | None) -> dict | None:
    if job is None:
        return None
    from .events import iso

    return {
        "id": job["id"],
        "type": job["type"],
        "status": job["status"],
        "recording_id": job["recording_id"],
        "attempts": job["attempts"],
        "error": job["error"],
        "created_at": iso(job["created_at"]),
        "started_at": iso(job["started_at"]) if job["started_at"] else None,
        "finished_at": iso(job["finished_at"]) if job["finished_at"] else None,
    }


def _principal(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)


def _get_recording(request: Request, recording_id: str, *, allow_deleted: bool = False):
    """Запись, которую видит ключ. Чужой источник и корзина — 404 (API-16)."""
    recording = _store(request).get_recording(recording_id)
    principal = _principal(request)
    if (
        recording is None
        or (recording.deleted_at is not None and not allow_deleted)
        or (principal is not None and not principal.can_see(recording.source))
    ):
        raise Problem(404, "Запись не найдена")
    return recording


def _check_source(request: Request, source: str) -> None:
    principal = _principal(request)
    if principal is not None and not principal.can_see(source):
        raise Problem(403, f"Ключу не разрешён источник {source}")


def _audit(request: Request, action: str, target: str | None = None, detail: dict | None = None) -> None:
    principal = _principal(request)
    _store(request).audit(principal.id if principal else "unknown", action, target, detail)


def _idempotent_replay(request: Request, principal: Principal) -> JSONResponse | None:
    key = request.headers.get("idempotency-key")
    if not key:
        return None
    if len(key) > 200:
        raise Problem(400, "Idempotency-Key длиннее 200 символов")
    saved = _store(request).get_idempotent(key, principal.id)
    if saved is None:
        return None
    status, body = saved
    return JSONResponse(body, status_code=status, headers={"Idempotent-Replay": "true"})


def _idempotent_save(request: Request, principal: Principal, status: int, body: dict) -> None:
    key = request.headers.get("idempotency-key")
    if key:
        _store(request).save_idempotent(key, principal.id, status, body)


# --- Схемы запросов -------------------------------------------------------


class RecordingFromUrl(BaseModel):
    audio_url: str = Field(max_length=2000)
    title: str = Field(default="", max_length=200)
    model: str | None = None
    source: str = Field(default="api")
    external_id: str | None = Field(default=None, max_length=200)
    metadata: dict = Field(default_factory=dict)
    speakers: dict = Field(default_factory=dict)
    channel: str = Field(default="system", pattern="^(mic|system)$")
    split_stereo: bool = False
    notes: bool = True
    note_template: str | None = None

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        if value not in SOURCES:
            raise ValueError(f"source: одно из {', '.join(SOURCES)}")
        return value


class RecordingPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    external_id: str | None = Field(default=None, max_length=200)
    metadata: dict | None = None
    speakers: dict | None = None


class NoteBody(BaseModel):
    template: str | None = None

    @field_validator("template")
    @classmethod
    def _template(cls, value: str | None) -> str | None:
        if value is not None and value not in TEMPLATES:
            raise ValueError(f"template: одно из {', '.join(TEMPLATES)}")
        return value


class RetranscribeBody(BaseModel):
    model: str | None = None
    notes: bool = False


class WebhookCreate(BaseModel):
    url: str = Field(max_length=2000)
    events: list[str] = Field(default_factory=lambda: ["*"])
    description: str = Field(default="", max_length=500)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("url должен начинаться с http:// или https://")
        return value

    @field_validator("events")
    @classmethod
    def _events(cls, value: list[str]) -> list[str]:
        unknown = [item for item in value if item != "*" and item not in EVENT_TYPES]
        if unknown:
            raise ValueError(f"неизвестные события: {', '.join(unknown)}")
        return value or ["*"]


class WebhookPatch(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    events: list[str] | None = None
    description: str | None = Field(default=None, max_length=500)
    active: bool | None = None

    _url = field_validator("url")(lambda cls, v: WebhookCreate._url(v) if v is not None else v)
    _events = field_validator("events")(lambda cls, v: WebhookCreate._events(v) if v is not None else v)


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1)
    # Срок действия в днях (SEC-12). Пусто — бессрочный.
    expires_in_days: float | None = Field(default=None, gt=0, le=3650)
    # Источники записей, которые видит ключ (API-16). Пусто — все.
    sources: list[str] | None = None

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        unknown = [item for item in value if item not in SOURCES]
        if unknown:
            raise ValueError(f"неизвестные источники: {', '.join(unknown)}")
        return value

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: list[str]) -> list[str]:
        unknown = [item for item in value if item not in SCOPES]
        if unknown:
            raise ValueError(f"неизвестные права: {', '.join(unknown)}")
        return value


class CallCreate(BaseModel):
    external_id: str | None = Field(default=None, max_length=200)
    direction: str | None = Field(default=None, pattern="^(inbound|outbound|internal)$")
    from_: str | None = Field(default=None, alias="from", max_length=100)
    to: str | None = Field(default=None, max_length=100)
    title: str = Field(default="", max_length=200)
    metadata: dict = Field(default_factory=dict)
    speakers: dict = Field(default_factory=dict)
    model: str | None = None

    model_config = {"populate_by_name": True}


# --- Роутер ---------------------------------------------------------------


def build_v2_router() -> APIRouter:
    router = APIRouter(prefix=V2, tags=["v2"])
    read = Depends(require("recordings:read"))
    write = Depends(require("recordings:write"))

    # --- Состояние и модели ---

    @router.get("/health")
    def health(request: Request, _principal: Principal = Depends(require_any)) -> dict:
        pool = request.app.state.pool
        audiosocket = getattr(request.app.state, "audiosocket", None)
        return {
            "status": "ok",
            "version": __version__,
            "api": 2,
            "model_loaded": getattr(pool, "loaded_model", None),
            "queue": _store(request).queue_counts(),
            "capabilities": {
                "webhooks": True,
                "events": True,
                "calls": True,
                "audiosocket": audiosocket is not None,
                "ffmpeg": ffmpeg_path() is not None,
                "fetch": bool(__import__("os").environ.get("MAS_FETCH_ALLOW")),
                "notes": LLMConfig.from_env().configured,
            },
        }

    @router.get("/models")
    def models(_principal: Principal = Depends(require_any)) -> dict:
        items = []
        for spec in list_models():
            available, reason = availability(spec)
            items.append(model_to_dict(spec, available, reason))
        return {"default": DEFAULT_MODEL_ID, "items": items}

    @router.get("/me")
    def me(principal: Principal = Depends(require_any)) -> dict:
        return {"id": principal.id, "name": principal.name, "scopes": sorted(principal.scopes)}

    # --- Записи ---

    @router.get("/recordings")
    def list_recordings(
        request: Request,
        status: str | None = Query(default=None),
        source: str | None = Query(default=None),
        external_id: str | None = Query(default=None, max_length=200),
        since: float | None = None,
        until: float | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = None,
        deleted: bool = False,
        principal: Principal = read,
    ) -> dict:
        if status and status not in STATUSES:
            raise Problem(400, f"status: одно из {', '.join(STATUSES)}")
        if source and source not in SOURCES:
            raise Problem(400, f"source: одно из {', '.join(SOURCES)}")
        store = _store(request)
        items = store.query_recordings(
            status=status, source=source, external_id=external_id, since=since, until=until,
            before=_decode_cursor(cursor), limit=limit + 1,
            sources=tuple(sorted(principal.sources)) if principal.sources is not None else None,
            deleted=deleted,
        )
        more = len(items) > limit
        items = items[:limit]
        next_cursor = _encode_cursor(items[-1].started_at, items[-1].id) if more and items else None
        return {"items": [recording_view(store, item) for item in items], "next_cursor": next_cursor}

    @router.post("/recordings/{recording_id}/restore")
    def restore_recording(request: Request, recording_id: str, _p: Principal = write) -> dict:
        recording = _get_recording(request, recording_id, allow_deleted=True)
        if recording.deleted_at is None:
            raise Problem(409, "Запись не в корзине")
        _store(request).restore_recording(recording_id)
        _audit(request, "recording.restore", recording_id)
        restored = _store(request).get_recording(recording_id)
        request.app.state.bus.recording("recording.restored", restored)
        return recording_view(_store(request), restored)

    @router.post("/recordings", status_code=202)
    async def create_recording(request: Request, principal: Principal = write):
        replay = _idempotent_replay(request, principal)
        if replay is not None:
            return replay
        content_type = request.headers.get("content-type", "")
        processor = _processor(request)
        store = _store(request)
        if content_type.startswith("application/json"):
            try:
                body = RecordingFromUrl.model_validate(await request.json())
            except ValueError as error:
                raise Problem(422, str(error)) from error
            _check_source(request, body.source)
            try:
                check_url(body.audio_url)
            except MediaError as error:
                raise Problem(400, str(error)) from error
            model_id = _model(body.model)
            metadata = _check_dict(body.metadata, "metadata")
            if body.note_template:
                if body.note_template not in TEMPLATES:
                    raise Problem(400, f"note_template: одно из {', '.join(TEMPLATES)}")
                metadata = {**metadata, "note_template": body.note_template}
            recording = store.create_recording(
                body.title, model_id, source=body.source, external_id=body.external_id,
                metadata=metadata, speakers=_check_dict(body.speakers, "speakers"),
                status="queued",
            )
            request.app.state.bus.recording("recording.created", recording)
            job = processor.enqueue("fetch", recording.id, {
                "audio_url": body.audio_url, "model": model_id, "channel": body.channel,
                "split_stereo": body.split_stereo, "notes": body.notes,
            })
        elif content_type.startswith("multipart/form-data"):
            form = await request.form()
            files = {name: form.get(name) for name in ("file", "mic", "system")}
            files = {name: value for name, value in files.items() if hasattr(value, "read")}
            if not files:
                raise Problem(400, "Нужен файл: поле file или поля mic и system")
            model_id = _model(form.get("model"))
            source = form.get("source") or "api"
            if source not in SOURCES:
                raise Problem(400, f"source: одно из {', '.join(SOURCES)}")
            _check_source(request, source)
            channel = form.get("channel") or "system"
            if channel not in ("mic", "system"):
                raise Problem(400, "channel: mic или system")
            external_id = form.get("external_id") or None
            if external_id and len(external_id) > 200:
                raise Problem(400, "external_id длиннее 200 символов")
            split = str(form.get("split_stereo") or "").lower() in ("1", "true", "yes")
            notes = str(form.get("notes") or "true").lower() not in ("0", "false", "no")
            payloads: dict[str, bytes] = {}
            for name, upload in files.items():
                payloads[name] = await read_limited(upload)
            recording = store.create_recording(
                str(form.get("title") or "")[:200], model_id, source=source, external_id=external_id,
                metadata=_with_template(_json_field(form.get("metadata"), "metadata"), form.get("note_template")),
                speakers=_json_field(form.get("speakers"), "speakers"),
                status="queued",
            )
            try:
                for name, data in payloads.items():
                    target = channel if name == "file" else name
                    await asyncio.to_thread(processor.ingest_bytes, recording.id, data, channel=target, split_stereo=split and name == "file")
            except MediaError as error:
                store.delete_recording(recording.id)
                status = 413 if error.__class__.__name__ == "TooLarge" else 415
                raise Problem(status, str(error)) from error
            request.app.state.bus.recording("recording.created", store.get_recording(recording.id))
            job = processor.enqueue("transcribe", recording.id, {"model": model_id, "notes": notes})
        else:
            raise Problem(415, "Тело — multipart/form-data с файлом или application/json с audio_url")
        body = {"recording": recording_view(store, store.get_recording(recording.id)), "job": job_view(job)}
        _idempotent_save(request, principal, 202, body)
        return JSONResponse(body, status_code=202)

    @router.get("/recordings/{recording_id}")
    def get_recording(request: Request, recording_id: str, include: str = "", _p: Principal = read) -> dict:
        recording = _get_recording(request, recording_id)
        parts = {part.strip() for part in include.split(",") if part.strip()}
        view = recording_view(_store(request), recording, parts)
        view["job"] = job_view(_store(request).active_job_for(recording_id))
        return view

    @router.patch("/recordings/{recording_id}")
    def patch_recording(request: Request, recording_id: str, body: RecordingPatch, _p: Principal = write) -> dict:
        _get_recording(request, recording_id)
        fields = body.model_dump(exclude_unset=True)
        if "metadata" in fields:
            _check_dict(fields["metadata"], "metadata")
        if "speakers" in fields:
            _check_dict(fields["speakers"], "speakers")
        if "title" in fields and fields["title"] is not None:
            fields["title"] = fields["title"].strip()
        _store(request).update_fields(recording_id, **fields)
        return recording_view(_store(request), _store(request).get_recording(recording_id))

    @router.delete("/recordings/{recording_id}", status_code=204)
    def delete_recording(request: Request, recording_id: str, permanent: bool = False, _p: Principal = write) -> Response:
        """В корзину на MAS_TRASH_DAYS дней; ?permanent=true — сразу (UX-17)."""
        recording = _get_recording(request, recording_id, allow_deleted=permanent)
        if recording.status == "recording":
            raise Problem(409, "Запись ещё идёт. Остановите её или завершите звонок.")
        if permanent:
            _store(request).delete_recording(recording_id)
        else:
            _store(request).trash_recording(recording_id)
        _audit(request, "recording.delete", recording_id, {"permanent": permanent})
        request.app.state.bus.emit(
            "recording.deleted",
            {"recording": {"id": recording_id, "external_id": recording.external_id}, "permanent": permanent},
            recording_id,
        )
        return Response(status_code=204)

    @router.get("/recordings/{recording_id}/transcript")
    def transcript(request: Request, recording_id: str, format: str = Query(default="json", pattern="^(json|txt|srt|vtt|md)$"), _p: Principal = read):
        recording = _get_recording(request, recording_id)
        store = _store(request)
        segments = store.get_segments(recording_id)
        speakers = {"mic": "Вы", "system": "Собеседник", **(recording.speakers or {})}
        if format == "json":
            return {
                "recording_id": recording_id,
                "status": recording.status,
                "speakers": speakers,
                "text": " ".join(item["text"] for item in segments).strip(),
                "segments": segments,
            }
        if format == "txt":
            lines = [f"[{_clock(item['start'])}] {speakers.get(item['channel'], item['channel'])}: {item['text']}" for item in segments]
            return PlainTextResponse("\n".join(lines) + ("\n" if lines else ""))
        if format == "md":
            return PlainTextResponse(to_markdown(recording, segments, store.get_note(recording_id)), media_type="text/markdown; charset=utf-8")
        asr = [AsrSegment(text=item["text"], start=item["start"], end=item["end"], channel=item["channel"]) for item in segments]
        if format == "srt":
            return PlainTextResponse(to_srt(asr), media_type="application/x-subrip; charset=utf-8")
        return PlainTextResponse(to_vtt(asr), media_type="text/vtt; charset=utf-8")

    @router.get("/recordings/{recording_id}/note")
    def get_note(request: Request, recording_id: str, _p: Principal = read) -> dict:
        _get_recording(request, recording_id)
        info = _store(request).get_note_info(recording_id)
        if info is None:
            raise Problem(404, "Заметок нет")
        return info

    @router.get("/note-templates")
    def note_templates(_principal: Principal = Depends(require_any)) -> dict:
        return {"default": "meeting", "default_telephony": "call", "items": list_templates()}

    @router.post("/recordings/{recording_id}/note", status_code=202)
    def make_note(request: Request, recording_id: str, body: NoteBody | None = None, _p: Principal = write) -> dict:
        _get_recording(request, recording_id)
        if not _store(request).get_segments(recording_id):
            raise Problem(409, "Нет расшифровки: сначала дождитесь статуса done")
        if not LLMConfig.from_env().configured:
            raise Problem(503, "LLM не настроена: задайте адрес и ключ в настройках MAS")
        job = _processor(request).enqueue("note", recording_id, {"template": body.template if body else None})
        return {"job": job_view(job)}

    @router.post("/recordings/{recording_id}/retranscribe", status_code=202)
    def retranscribe(request: Request, recording_id: str, body: RetranscribeBody | None = None, _p: Principal = write) -> dict:
        recording = _get_recording(request, recording_id)
        if recording.status == "recording":
            raise Problem(409, "Запись ещё идёт")
        if not _store(request).list_audio_channels(recording_id):
            raise Problem(409, "Аудио не найдено. Повторная расшифровка невозможна.")
        model_id = _model(body.model if body else None) if body and body.model else recording.model_id
        job = _processor(request).enqueue("retranscribe", recording_id, {"model": model_id, "notes": bool(body and body.notes)})
        return {"job": job_view(job)}

    @router.get("/recordings/{recording_id}/audio/{channel}")
    def audio(request: Request, recording_id: str, channel: str, _p: Principal = read):
        from fastapi.responses import FileResponse

        _get_recording(request, recording_id)
        if channel not in ("mic", "system"):
            raise Problem(400, "channel: mic или system")
        path = _store(request).audio_path(recording_id, channel)
        if not path.exists():
            raise Problem(404, "Канал не записан")
        return FileResponse(path, media_type="audio/wav", filename=f"{recording_id}-{channel}.wav")

    # --- Задания ---

    @router.get("/jobs")
    def list_jobs(request: Request, status: str | None = Query(default=None, pattern="^(queued|running|done|failed)$"),
                  recording_id: str | None = None, limit: int = Query(default=50, ge=1, le=200), _p: Principal = read) -> dict:
        return {"items": [job_view(job) for job in _store(request).list_jobs(status, recording_id, limit)]}

    @router.get("/jobs/{job_id}")
    def get_job(request: Request, job_id: str, _p: Principal = read) -> dict:
        job = _store(request).get_job(job_id)
        if job is None:
            raise Problem(404, "Задание не найдено")
        return job_view(job)

    # --- Поиск ---

    @router.get("/search")
    def search(request: Request, q: str = Query(min_length=1, max_length=500), limit: int = Query(default=50, ge=1, le=200), _p: Principal = read) -> dict:
        principal = _principal(request)
        items = [item for item in _store(request).search(q, limit) if principal is None or principal.can_see(item.get("source"))]
        return {"query": q, "items": items}

    # --- События ---

    @router.get("/events")
    async def events(
        request: Request,
        after: str | None = None,
        types: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        stream: bool = True,
        _p: Principal = read,
    ):
        store = _store(request)
        bus = request.app.state.bus
        wanted = tuple(item.strip() for item in (types or "").split(",") if item.strip()) or None
        start = parse_event_id(after or request.headers.get("last-event-id"))
        principal = _principal(request)

        def visible(row: dict) -> bool:
            # Ключ с ограничением источников видит только события своих записей.
            if principal is None or principal.sources is None:
                return True
            recording = (row.get("data") or {}).get("recording") or {}
            return "source" in recording and principal.can_see(recording.get("source"))
        if not stream:
            rows = store.events_after(start, limit, wanted)
            last = rows[-1]["seq"] if rows else start
            rows = [row for row in rows if visible(row)]
            from .events import event_id

            return {"items": [envelope(row) for row in rows], "last_id": event_id(last) if last else None}

        async def generator():
            cursor = start
            yield "retry: 3000\n\n"
            idle = 0.0
            while True:
                if await request.is_disconnected():
                    break
                rows = store.events_after(cursor, 100, wanted)
                if rows:
                    idle = 0.0
                    for row in rows:
                        cursor = row["seq"]
                        if not visible(row):
                            continue
                        payload = envelope(row)
                        yield f"id: {payload['id']}\nevent: {payload['type']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    continue
                # Ожидание в потоке: шина будит подписчиков при новом событии.
                woke = await asyncio.to_thread(bus.wait, cursor, 1.0)
                if not woke:
                    idle += 1.0
                    if idle >= 15.0:
                        idle = 0.0
                        yield ": ping\n\n"
                if getattr(request.app.state, "sse_once", False):
                    break

        return StreamingResponse(generator(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # --- Вебхуки ---

    hooks = Depends(require("webhooks:manage"))

    @router.get("/webhooks")
    def list_webhooks(request: Request, _p: Principal = hooks) -> dict:
        return {"items": _store(request).list_webhooks()}

    @router.post("/webhooks", status_code=201)
    def create_webhook(request: Request, body: WebhookCreate, _p: Principal = hooks) -> dict:
        hook = _store(request).create_webhook(body.url, body.events, body.description)
        _audit(request, "webhook.create", hook["id"], {"url": body.url, "events": body.events})
        return hook

    def _hook(request: Request, webhook_id: str) -> dict:
        hook = _store(request).get_webhook(webhook_id)
        if hook is None:
            raise Problem(404, "Вебхук не найден")
        return hook

    @router.get("/webhooks/{webhook_id}")
    def get_webhook(request: Request, webhook_id: str, _p: Principal = hooks) -> dict:
        return _hook(request, webhook_id)

    @router.patch("/webhooks/{webhook_id}")
    def patch_webhook(request: Request, webhook_id: str, body: WebhookPatch, _p: Principal = hooks) -> dict:
        _hook(request, webhook_id)
        fields = body.model_dump(exclude_unset=True)
        _audit(request, "webhook.update", webhook_id, fields)
        return _store(request).update_webhook(webhook_id, **fields)

    @router.delete("/webhooks/{webhook_id}", status_code=204)
    def delete_webhook(request: Request, webhook_id: str, _p: Principal = hooks) -> Response:
        _hook(request, webhook_id)
        _store(request).delete_webhook(webhook_id)
        _audit(request, "webhook.delete", webhook_id)
        return Response(status_code=204)

    @router.post("/webhooks/{webhook_id}/rotate-secret")
    def rotate(request: Request, webhook_id: str, _p: Principal = hooks) -> dict:
        _hook(request, webhook_id)
        _audit(request, "webhook.rotate_secret", webhook_id)
        return _store(request).rotate_webhook_secret(webhook_id)

    @router.post("/webhooks/{webhook_id}/test", status_code=202)
    def test_webhook(request: Request, webhook_id: str, _p: Principal = hooks) -> dict:
        hook = _hook(request, webhook_id)
        store = _store(request)
        row = store.add_event("ping", {"webhook_id": hook["id"], "message": "Проверка вебхука MAS"})
        # Ping уходит только этому вебхуку, а не всем подписчикам.
        store._conn.execute(  # noqa: SLF001 — точечная доставка проверки
            "INSERT INTO webhook_deliveries (id, webhook_id, event_seq, next_attempt_at, created_at) VALUES (?, ?, ?, ?, ?)",
            (f"dl-{row['seq']:08d}-{hook['id'][-6:]}", hook["id"], row["seq"], time.time(), time.time()),
        )
        store._conn.commit()  # noqa: SLF001
        request.app.state.dispatcher.wake()
        return {"event": envelope(row)}

    @router.get("/webhooks/{webhook_id}/deliveries")
    def deliveries(request: Request, webhook_id: str, limit: int = Query(default=50, ge=1, le=200), _p: Principal = hooks) -> dict:
        _hook(request, webhook_id)
        return {"items": _store(request).list_deliveries(webhook_id, limit)}

    # --- Ключи ---

    admin = Depends(require("admin"))

    @router.get("/keys")
    def list_keys(request: Request, _p: Principal = admin) -> dict:
        return {"items": _store(request).list_api_keys()}

    @router.post("/keys", status_code=201)
    def create_key(request: Request, body: KeyCreate, _p: Principal = admin) -> dict:
        expires_at = time.time() + body.expires_in_days * 86400 if body.expires_in_days else None
        created = _store(request).create_api_key(body.name, body.scopes, expires_at=expires_at, sources=body.sources)
        _audit(request, "key.create", created["id"], {"name": body.name, "scopes": body.scopes, "sources": body.sources, "expires_at": expires_at})
        return created

    @router.delete("/keys/{key_id}", status_code=204)
    def revoke_key(request: Request, key_id: str, _p: Principal = admin) -> Response:
        if not _store(request).revoke_api_key(key_id):
            raise Problem(404, "Ключ не найден")
        _audit(request, "key.revoke", key_id)
        return Response(status_code=204)

    # --- Аудит и резервная копия (SEC-12, OPS-5) ---

    @router.get("/audit")
    def audit(request: Request, limit: int = Query(default=100, ge=1, le=500), before: int | None = None, _p: Principal = admin) -> dict:
        return {"items": _store(request).list_audit(limit, before)}

    @router.post("/admin/backup", status_code=201)
    def backup(request: Request, _p: Principal = admin) -> dict:
        import os
        from datetime import datetime

        store = _store(request)
        folder = store.db_path.parent / "backups"
        target = folder / f"mas-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
        size = store.backup(target)
        try:
            keep = max(1, int(os.environ.get("MAS_BACKUP_KEEP", "7")))
        except ValueError:
            keep = 7
        # Старые копии удаляются: на диске остаются последние MAS_BACKUP_KEEP.
        copies = sorted(folder.glob("mas-*.db"))
        for old in copies[:-keep]:
            old.unlink(missing_ok=True)
        _audit(request, "backup.create", target.name, {"size": size})
        return {"path": str(target), "size": size, "kept": min(len(copies), keep)}

    # --- Звонки ---

    calls_scope = Depends(require("calls:write"))

    def _calls(request_or_ws):
        return request_or_ws.app.state.calls

    def _public_base(request: Request) -> str:
        import os

        configured = os.environ.get("MAS_PUBLIC_URL", "").rstrip("/")
        if configured:
            return configured
        return f"{request.url.scheme}://{request.headers.get('host', '127.0.0.1')}"

    @router.post("/calls", status_code=201)
    def create_call(request: Request, body: CallCreate, principal: Principal = calls_scope):
        replay = _idempotent_replay(request, principal)
        if replay is not None:
            return replay
        _check_source(request, "telephony")
        model_id = _model(body.model)
        recording, legs = _calls(request).register(
            title=body.title, external_id=body.external_id, direction=body.direction,
            from_number=body.from_, to_number=body.to, metadata=_check_dict(body.metadata, "metadata"),
            speakers=_check_dict(body.speakers, "speakers"), model_id=model_id,
        )
        base = _public_base(request)
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        result = {
            "call": {"id": recording.id, "status": recording.status, "external_id": recording.external_id},
            "recording": recording_view(_store(request), recording),
            "stream": {leg: f"{ws_base}{V2}/calls/{recording.id}/stream?leg={leg}" for leg in legs},
            "consent_notice": consent_notice(),
        }
        audiosocket = getattr(request.app.state, "audiosocket", None)
        if audiosocket is not None and audiosocket.port:
            result["audiosocket"] = {"host": audiosocket.host, "port": audiosocket.port, **legs}
        _idempotent_save(request, principal, 201, result)
        return JSONResponse(result, status_code=201)

    @router.get("/calls/{call_id}")
    def get_call(request: Request, call_id: str, _p: Principal = read) -> dict:
        recording = _get_recording(request, call_id)
        if not _calls(request).is_call(call_id):
            raise Problem(404, "Звонок не найден")
        return {"call": recording_view(_store(request), recording), "legs": _calls(request).state(call_id)}

    @router.post("/calls/{call_id}/end", status_code=202)
    def end_call(request: Request, call_id: str, _p: Principal = calls_scope) -> dict:
        from .calls import CallError

        try:
            result = _calls(request).end(call_id)
        except CallError as error:
            raise Problem(error.status, error.detail, error.code) from error
        return {"status": result["status"], "job": job_view(result["job"])}

    @router.websocket("/calls/{call_id}/stream")
    async def call_stream(websocket: WebSocket, call_id: str, leg: str = "operator", sample_rate: int = 8000, live: bool = True) -> None:
        from .calls import CallError

        principal = websocket_principal(websocket)
        if principal is None or not principal.allows("calls:write"):
            await websocket.close(code=4401)
            return
        if not 8000 <= sample_rate <= 48000:
            await websocket.close(code=4400)
            return
        manager = _calls(websocket)
        try:
            channel = manager.open_leg(call_id, leg)
        except CallError as error:
            await websocket.accept()
            await websocket.send_json({"type": "error", "code": error.code, "error": error.detail})
            await websocket.close(code=4404 if error.status == 404 else 4409)
            return
        await websocket.accept()

        pool = websocket.app.state.pool
        session = None
        if live:
            recording = _store_ws(websocket).get_recording(call_id)
            try:
                provider, _spec = pool.acquire(recording.model_id or DEFAULT_MODEL_ID)
                pool.lease()
                session = StreamSession(pool.locked(provider), channel=channel, sample_rate=STREAM_RATE)
            except Exception:  # noqa: BLE001 — живой текст необязателен, звук пишется всё равно
                session = None
        await websocket.send_json({"type": "ready", "call_id": call_id, "leg": leg, "channel": channel, "sample_rate": sample_rate, "live": session is not None})
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    samples = resample(pcm16_to_float(message["bytes"]), sample_rate, STREAM_RATE)
                    manager.write(call_id, channel, samples)
                    if session is not None:
                        produced = await asyncio.to_thread(session.feed, samples)
                        pool.touch()
                        if produced:
                            await websocket.send_json({"type": "partial", "leg": leg, "text": " ".join(item.text for item in produced).strip(), "segments": [_stream_dict(item) for item in produced]})
                elif message.get("text"):
                    try:
                        command = json.loads(message["text"])
                    except json.JSONDecodeError:
                        continue
                    if command.get("type") == "stop":
                        break
        finally:
            if session is not None:
                try:
                    await asyncio.to_thread(session.flush)
                except Exception:  # noqa: BLE001
                    pass
                pool.unlease()
            seconds = manager.leg_seconds(call_id, channel)
            manager.close_leg(call_id, leg)
            try:
                await websocket.send_json({"type": "closed", "leg": leg, "seconds": round(seconds, 2)})
                await websocket.close()
            except Exception:  # noqa: BLE001 — клиент мог уже уйти
                pass

    def _store_ws(websocket: WebSocket):
        return websocket.app.state.store

    return router


def _clock(seconds: float) -> str:
    total = int(max(0.0, seconds))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"
