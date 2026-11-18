"""Клиент API v2 MAS на стандартной библиотеке Python 3.10+ (API-13).

Пример:

    from mas_client import MasClient

    mas = MasClient("http://127.0.0.1:8765", key="mas_...")
    created = mas.upload("call.wav", source="telephony", external_id="pbx-42")
    recording = mas.wait(created["recording"]["id"])
    print(mas.transcript(recording["id"], format="txt"))

Справочник API — docs/API-V2.md. Подпись вебхука — ``MasClient.verify_webhook``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

__all__ = ["MasClient", "MasError"]


class MasError(RuntimeError):
    """Ошибка API: код HTTP, код MAS и текст."""

    def __init__(self, status: int, code: str, detail: str, retry_after: float | None = None) -> None:
        super().__init__(f"{status} {code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail
        self.retry_after = retry_after


class MasClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8765", key: str = "", timeout: float = 60.0, retries: int = 3) -> None:
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.timeout = timeout
        self.retries = retries

    # --- Транспорт ---

    def _request(self, method: str, path: str, *, query: dict | None = None, body: bytes | None = None,
                 content_type: str | None = None, headers: dict | None = None, raw: bool = False):
        url = f"{self.base_url}{path}"
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        all_headers = {"Authorization": f"Bearer {self.key}", **(headers or {})}
        if content_type:
            all_headers["Content-Type"] = content_type
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(url, data=body, method=method, headers=all_headers)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = response.read()
                    if raw:
                        return data
                    return json.loads(data) if data else None
            except urllib.error.HTTPError as error:
                payload = error.read()
                try:
                    problem = json.loads(payload)
                except ValueError:
                    problem = {"code": "error", "detail": payload.decode("utf-8", "replace")}
                retry_after = float(error.headers.get("Retry-After") or 0) or None
                # 429 и 5xx повторяются; остальное — сразу ошибка.
                if attempt < self.retries and (error.code == 429 or error.code >= 500):
                    time.sleep(retry_after or min(2 ** attempt, 10))
                    continue
                raise MasError(error.code, problem.get("code", "error"), str(problem.get("detail")), retry_after) from None
            except urllib.error.URLError as error:
                if attempt < self.retries:
                    time.sleep(min(2 ** attempt, 10))
                    continue
                raise MasError(0, "network", str(error.reason)) from None
        raise MasError(0, "network", "нет ответа")

    def _json(self, method: str, path: str, data: dict | None = None, *, headers: dict | None = None, query: dict | None = None):
        body = json.dumps(data or {}, ensure_ascii=False).encode() if data is not None else None
        return self._request(method, path, body=body, content_type="application/json" if body else None, headers=headers, query=query)

    # --- Состояние ---

    def health(self) -> dict:
        return self._request("GET", "/api/v2/health")

    def me(self) -> dict:
        return self._request("GET", "/api/v2/me")

    # --- Записи ---

    def upload(self, path: str | Path | None = None, *, files: dict[str, str | Path] | None = None,
               idempotency_key: str | None = None, **fields) -> dict:
        """Отправляет файл (``path``) или каналы (``files={"mic": ..., "system": ...}``)."""
        parts = dict(files or {})
        if path is not None:
            parts["file"] = path
        if not parts:
            raise ValueError("Нужен path или files")
        boundary = uuid.uuid4().hex
        chunks: list[bytes] = []
        for name, value in fields.items():
            if value is None:
                continue
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            if isinstance(value, bool):
                value = "true" if value else "false"
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        for name, file_path in parts.items():
            file_path = Path(file_path)
            mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{file_path.name}"\r\n'
                f"Content-Type: {mime}\r\n\r\n".encode()
            )
            chunks.append(file_path.read_bytes())
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request("POST", "/api/v2/recordings", body=b"".join(chunks),
                             content_type=f"multipart/form-data; boundary={boundary}", headers=headers)

    def create_from_url(self, audio_url: str, *, idempotency_key: str | None = None, **fields) -> dict:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._json("POST", "/api/v2/recordings", {"audio_url": audio_url, **fields}, headers=headers)

    def recordings(self, **filters):
        """Генератор по всем записям с учётом страниц."""
        cursor = None
        while True:
            page = self._request("GET", "/api/v2/recordings", query={**filters, "cursor": cursor})
            yield from page["items"]
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def recording(self, recording_id: str, include: str = "") -> dict:
        return self._request("GET", f"/api/v2/recordings/{recording_id}", query={"include": include or None})

    def update(self, recording_id: str, **fields) -> dict:
        return self._json("PATCH", f"/api/v2/recordings/{recording_id}", fields)

    def delete(self, recording_id: str, permanent: bool = False) -> None:
        self._request("DELETE", f"/api/v2/recordings/{recording_id}", query={"permanent": "true" if permanent else None})

    def restore(self, recording_id: str) -> dict:
        return self._request("POST", f"/api/v2/recordings/{recording_id}/restore")

    def transcript(self, recording_id: str, format: str = "json"):  # noqa: A002
        if format == "json":
            return self._request("GET", f"/api/v2/recordings/{recording_id}/transcript")
        data = self._request("GET", f"/api/v2/recordings/{recording_id}/transcript", query={"format": format}, raw=True)
        return data.decode("utf-8")

    def note(self, recording_id: str) -> dict:
        return self._request("GET", f"/api/v2/recordings/{recording_id}/note")

    def make_note(self, recording_id: str, template: str | None = None) -> dict:
        return self._json("POST", f"/api/v2/recordings/{recording_id}/note", {"template": template} if template else {})

    def wait(self, recording_id: str, timeout: float = 3600, interval: float = 2.0) -> dict:
        """Ждёт статуса done или failed. Бросает TimeoutError."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = self.recording(recording_id)
            if current["status"] in ("done", "failed"):
                return current
            time.sleep(interval)
        raise TimeoutError(f"Запись {recording_id} не готова за {timeout} с")

    def search(self, query: str, limit: int = 50) -> list[dict]:
        return self._request("GET", "/api/v2/search", query={"q": query, "limit": limit})["items"]

    def events(self, after: str | None = None, types: str | None = None, limit: int = 100) -> dict:
        return self._request("GET", "/api/v2/events", query={"after": after, "types": types, "limit": limit, "stream": "false"})

    # --- Звонки ---

    def start_call(self, *, idempotency_key: str | None = None, **fields) -> dict:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._json("POST", "/api/v2/calls", fields, headers=headers)

    def end_call(self, call_id: str) -> dict:
        return self._request("POST", f"/api/v2/calls/{call_id}/end")

    # --- Вебхуки и ключи ---

    def add_webhook(self, url: str, events: list[str] | None = None, description: str = "") -> dict:
        return self._json("POST", "/api/v2/webhooks", {"url": url, "events": events or ["*"], "description": description})

    def create_key(self, name: str, scopes: list[str], **extra) -> dict:
        return self._json("POST", "/api/v2/keys", {"name": name, "scopes": scopes, **extra})

    @staticmethod
    def verify_webhook(secret: str, body: bytes, timestamp: str, signature: str, tolerance: float = 300.0) -> bool:
        """Проверяет X-MAS-Signature у входящего вебхука."""
        try:
            if abs(time.time() - int(timestamp)) > tolerance:
                return False
        except ValueError:
            return False
        expected = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        return hmac.compare_digest("sha256=" + expected, signature)
