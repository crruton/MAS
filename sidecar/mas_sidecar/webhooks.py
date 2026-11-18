"""Доставка вебхуков: подпись HMAC-SHA256, повторы, выключение после неудач.

Доставка — отдельный поток. Он берёт из базы доставки, у которых подошло
время, и отправляет ``POST``. Сеть получателя не влияет на расшифровку:
ошибка только переносит доставку на потом.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time

import httpx

from .events import envelope

# Паузы между попытками: 30 с, 2 мин, 10 мин, 1 ч, 6 ч. Всего 6 попыток.
DEFAULT_BACKOFF = (30.0, 120.0, 600.0, 3600.0, 21600.0)
DISABLE_AFTER_FAILURES = 50


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256)
    return "sha256=" + digest.hexdigest()


def verify(secret: str, timestamp: str, body: bytes, signature: str, tolerance: float = 300.0) -> bool:
    """Проверка подписи на стороне получателя. Нужна тестам и примерам."""
    try:
        if abs(time.time() - int(timestamp)) > tolerance:
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)


def _backoff() -> tuple[float, ...]:
    raw = os.environ.get("MAS_WEBHOOK_BACKOFF")
    if not raw:
        return DEFAULT_BACKOFF
    try:
        return tuple(float(item) for item in raw.split(",") if item.strip())
    except ValueError:
        return DEFAULT_BACKOFF


class WebhookDispatcher:
    """Фоновый поток доставки."""

    def __init__(self, store, timeout: float | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.store = store
        self.timeout = timeout or float(os.environ.get("MAS_WEBHOOK_TIMEOUT_S", "10") or 10)
        self.backoff = _backoff()
        self._transport = transport
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="mas-webhooks", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as error:  # noqa: BLE001 — поток доставки не должен умирать
                print(f"MAS webhooks: {error}", flush=True)
            self._wake.wait(timeout=5.0)
            self._wake.clear()

    def run_once(self, now: float | None = None) -> int:
        """Отправляет все доставки, у которых подошло время. Возвращает число попыток."""
        due = self.store.due_deliveries(now)
        for delivery in due:
            self._deliver(delivery)
        return len(due)

    def _deliver(self, delivery: dict) -> None:
        if not delivery.get("active"):
            self.store.record_delivery(
                delivery["id"],
                status="failed",
                attempts=delivery["attempts"],
                next_attempt_at=time.time(),
                status_code=None,
                error="вебхук выключен",
            )
            return
        event = self.store.get_event(delivery["event_seq"])
        if event is None:
            self.store.record_delivery(
                delivery["id"], status="failed", attempts=delivery["attempts"],
                next_attempt_at=time.time(), status_code=None, error="событие удалено",
            )
            return
        payload = envelope(event)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "MAS-Webhooks/1",
            "X-MAS-Event": payload["type"],
            "X-MAS-Delivery": delivery["id"],
            "X-MAS-Timestamp": timestamp,
            "X-MAS-Signature": sign(delivery["secret"], timestamp, body),
        }
        attempts = delivery["attempts"] + 1
        status_code: int | None = None
        error: str | None = None
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport, follow_redirects=False) as client:
                response = client.post(delivery["url"], content=body, headers=headers)
            status_code = response.status_code
            if 200 <= status_code < 300:
                self.store.record_delivery(
                    delivery["id"], status="delivered", attempts=attempts,
                    next_attempt_at=time.time(), status_code=status_code, error=None,
                )
                self.store.webhook_succeeded(delivery["webhook_id"])
                return
            error = f"HTTP {status_code}"
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]

        disabled = self.store.webhook_failed(delivery["webhook_id"], DISABLE_AFTER_FAILURES)
        if disabled or attempts > len(self.backoff):
            status = "failed"
            next_at = time.time()
        else:
            status = "pending"
            next_at = time.time() + self.backoff[attempts - 1]
        self.store.record_delivery(
            delivery["id"], status=status, attempts=attempts,
            next_attempt_at=next_at, status_code=status_code, error=error,
        )
