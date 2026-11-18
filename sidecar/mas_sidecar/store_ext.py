"""Таблицы интеграционного API v2: задания, события, вебхуки, ключи, звонки.

Методы подмешиваются в ``Store``. Все обращения к базе идут под общим замком
``Store._lock`` (декоратор ``locked``).
"""

from __future__ import annotations

import functools
import hashlib
import json
import secrets
import time
import uuid


def locked(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def hash_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _job(row) -> dict:
    return {
        "id": row["id"],
        "type": row["type"],
        "recording_id": row["recording_id"],
        "payload": json.loads(row["payload"] or "{}"),
        "status": row["status"],
        "attempts": row["attempts"],
        "error": row["error"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def _webhook(row, with_secret: bool = False) -> dict:
    item = {
        "id": row["id"],
        "url": row["url"],
        "events": json.loads(row["events"] or '["*"]'),
        "description": row["description"],
        "active": bool(row["active"]),
        "failures": row["failures"],
        "created_at": row["created_at"],
    }
    if with_secret:
        item["secret"] = row["secret"]
    return item


class IntegrationMixin:
    """Методы хранилища для API v2."""

    # --- Задания ---

    @locked
    def create_job(self, job_type: str, recording_id: str | None = None, payload: dict | None = None) -> dict:
        job_id = _new_id("j")
        now = time.time()
        self._conn.execute(
            "INSERT INTO jobs (id, type, recording_id, payload, status, created_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?)",
            (job_id, job_type, recording_id, json.dumps(payload or {}, ensure_ascii=False), now),
        )
        self._conn.commit()
        return self.get_job(job_id)

    @locked
    def get_job(self, job_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job(row) if row else None

    @locked
    def list_jobs(self, status: str | None = None, recording_id: str | None = None, limit: int = 50) -> list[dict]:
        where, values = [], []
        if status:
            where.append("status = ?")
            values.append(status)
        if recording_id:
            where.append("recording_id = ?")
            values.append(recording_id)
        sql = "SELECT * FROM jobs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ?"
        values.append(limit)
        return [_job(row) for row in self._conn.execute(sql, values).fetchall()]

    @locked
    def active_job_for(self, recording_id: str, types: tuple[str, ...] | None = None) -> dict | None:
        sql = "SELECT * FROM jobs WHERE recording_id = ? AND status IN ('queued', 'running')"
        values: list = [recording_id]
        if types:
            sql += f" AND type IN ({','.join('?' for _ in types)})"
            values.extend(types)
        row = self._conn.execute(sql + " ORDER BY created_at LIMIT 1", values).fetchone()
        return _job(row) if row else None

    @locked
    def claim_next_job(self) -> dict | None:
        """Берёт старейшее задание из очереди и помечает его running."""
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        self._conn.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = ? WHERE id = ?",
            (time.time(), row["id"]),
        )
        self._conn.commit()
        return self.get_job(row["id"])

    @locked
    def finish_job(self, job_id: str, status: str, error: str | None = None) -> None:
        self._conn.execute(
            "UPDATE jobs SET status = ?, error = ?, finished_at = ? WHERE id = ?",
            (status, error, time.time(), job_id),
        )
        self._conn.commit()

    @locked
    def requeue_running_jobs(self) -> int:
        """После перезапуска задания в состоянии running возвращаются в очередь."""
        cursor = self._conn.execute(
            "UPDATE jobs SET status = 'queued', started_at = NULL WHERE status = 'running'"
        )
        self._conn.commit()
        return cursor.rowcount

    @locked
    def queue_counts(self) -> dict:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM jobs WHERE status IN ('queued', 'running') GROUP BY status"
        ).fetchall()
        counts = {"queued": 0, "running": 0}
        for row in rows:
            counts[row["status"]] = row["n"]
        return counts

    # --- События ---

    @locked
    def add_event(self, event_type: str, data: dict, recording_id: str | None = None) -> dict:
        now = time.time()
        cursor = self._conn.execute(
            "INSERT INTO events (type, recording_id, data, created_at) VALUES (?, ?, ?, ?)",
            (event_type, recording_id, json.dumps(data, ensure_ascii=False), now),
        )
        self._conn.commit()
        return {"seq": cursor.lastrowid, "type": event_type, "recording_id": recording_id, "data": data, "created_at": now}

    @locked
    def events_after(self, seq: int, limit: int = 100, types: tuple[str, ...] | None = None) -> list[dict]:
        sql = "SELECT * FROM events WHERE seq > ?"
        values: list = [seq]
        if types:
            sql += f" AND type IN ({','.join('?' for _ in types)})"
            values.extend(types)
        sql += " ORDER BY seq LIMIT ?"
        values.append(limit)
        return [
            {
                "seq": row["seq"],
                "type": row["type"],
                "recording_id": row["recording_id"],
                "data": json.loads(row["data"]),
                "created_at": row["created_at"],
            }
            for row in self._conn.execute(sql, values).fetchall()
        ]

    @locked
    def get_event(self, seq: int) -> dict | None:
        rows = self.events_after(seq - 1, 1)
        return rows[0] if rows and rows[0]["seq"] == seq else None

    @locked
    def last_event_seq(self) -> int:
        row = self._conn.execute("SELECT MAX(seq) AS seq FROM events").fetchone()
        return int(row["seq"] or 0)

    @locked
    def prune_events(self, older_than_seconds: float = 30 * 86400) -> int:
        cursor = self._conn.execute(
            "DELETE FROM events WHERE created_at < ? AND seq NOT IN "
            "(SELECT event_seq FROM webhook_deliveries WHERE status = 'pending')",
            (time.time() - older_than_seconds,),
        )
        self._conn.commit()
        return cursor.rowcount

    # --- Вебхуки ---

    @locked
    def create_webhook(self, url: str, events: list[str], description: str = "") -> dict:
        webhook_id = _new_id("wh")
        secret = "whsec_" + secrets.token_hex(24)
        self._conn.execute(
            "INSERT INTO webhooks (id, url, events, secret, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (webhook_id, url, json.dumps(events), secret, description, time.time()),
        )
        self._conn.commit()
        return self.get_webhook(webhook_id, with_secret=True)

    @locked
    def get_webhook(self, webhook_id: str, with_secret: bool = False) -> dict | None:
        row = self._conn.execute("SELECT * FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
        return _webhook(row, with_secret) if row else None

    @locked
    def list_webhooks(self, with_secret: bool = False) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM webhooks ORDER BY created_at").fetchall()
        return [_webhook(row, with_secret) for row in rows]

    @locked
    def update_webhook(self, webhook_id: str, **fields) -> dict | None:
        sets, values = [], []
        for key, value in fields.items():
            if key == "events":
                value = json.dumps(value)
            elif key == "active":
                value = 1 if value else 0
                if value:
                    sets.append("failures = 0")
            elif key not in ("url", "description"):
                raise KeyError(key)
            sets.append(f"{key} = ?")
            values.append(value)
        if sets:
            values.append(webhook_id)
            self._conn.execute(f"UPDATE webhooks SET {', '.join(sets)} WHERE id = ?", values)
            self._conn.commit()
        return self.get_webhook(webhook_id)

    @locked
    def rotate_webhook_secret(self, webhook_id: str) -> dict | None:
        secret = "whsec_" + secrets.token_hex(24)
        self._conn.execute("UPDATE webhooks SET secret = ? WHERE id = ?", (secret, webhook_id))
        self._conn.commit()
        return self.get_webhook(webhook_id, with_secret=True)

    @locked
    def delete_webhook(self, webhook_id: str) -> bool:
        self._conn.execute("DELETE FROM webhook_deliveries WHERE webhook_id = ?", (webhook_id,))
        cursor = self._conn.execute("DELETE FROM webhooks WHERE id = ?", (webhook_id,))
        self._conn.commit()
        return cursor.rowcount > 0

    @locked
    def enqueue_deliveries(self, event_seq: int, event_type: str) -> int:
        """Создаёт доставки события всем подходящим активным вебхукам."""
        created = 0
        now = time.time()
        for hook in self.list_webhooks():
            if not hook["active"]:
                continue
            if "*" not in hook["events"] and event_type not in hook["events"]:
                continue
            self._conn.execute(
                "INSERT INTO webhook_deliveries (id, webhook_id, event_seq, next_attempt_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (_new_id("dl"), hook["id"], event_seq, now, now),
            )
            created += 1
        self._conn.commit()
        return created

    @locked
    def due_deliveries(self, now: float | None = None, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            "SELECT d.*, w.url, w.secret, w.active FROM webhook_deliveries d "
            "JOIN webhooks w ON w.id = d.webhook_id "
            "WHERE d.status = 'pending' AND d.next_attempt_at <= ? "
            "ORDER BY d.next_attempt_at LIMIT ?",
            (now if now is not None else time.time(), limit),
        ).fetchall()
        return [dict(row) for row in rows]

    @locked
    def record_delivery(
        self,
        delivery_id: str,
        *,
        status: str,
        attempts: int,
        next_attempt_at: float,
        status_code: int | None,
        error: str | None,
    ) -> None:
        delivered = time.time() if status == "delivered" else None
        self._conn.execute(
            "UPDATE webhook_deliveries SET status = ?, attempts = ?, next_attempt_at = ?, "
            "last_status_code = ?, last_error = ?, delivered_at = ? WHERE id = ?",
            (status, attempts, next_attempt_at, status_code, error, delivered, delivery_id),
        )
        self._conn.commit()

    @locked
    def webhook_failed(self, webhook_id: str, disable_after: int) -> bool:
        """Считает неудачу подряд. Возвращает True, если вебхук выключен."""
        self._conn.execute("UPDATE webhooks SET failures = failures + 1 WHERE id = ?", (webhook_id,))
        row = self._conn.execute("SELECT failures FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
        disabled = bool(row and row["failures"] >= disable_after)
        if disabled:
            self._conn.execute("UPDATE webhooks SET active = 0 WHERE id = ?", (webhook_id,))
            self._conn.execute(
                "UPDATE webhook_deliveries SET status = 'failed', last_error = 'вебхук выключен' "
                "WHERE webhook_id = ? AND status = 'pending'",
                (webhook_id,),
            )
        self._conn.commit()
        return disabled

    @locked
    def webhook_succeeded(self, webhook_id: str) -> None:
        self._conn.execute("UPDATE webhooks SET failures = 0 WHERE id = ?", (webhook_id,))
        self._conn.commit()

    @locked
    def list_deliveries(self, webhook_id: str, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT d.id, d.event_seq, d.status, d.attempts, d.next_attempt_at, d.last_status_code, "
            "d.last_error, d.created_at, d.delivered_at, e.type AS event_type "
            "FROM webhook_deliveries d LEFT JOIN events e ON e.seq = d.event_seq "
            "WHERE d.webhook_id = ? ORDER BY d.created_at DESC LIMIT ?",
            (webhook_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    # --- Ключи ---

    @locked
    def create_api_key(
        self,
        name: str,
        scopes: list[str],
        expires_at: float | None = None,
        sources: list[str] | None = None,
    ) -> dict:
        key_id = "k-" + secrets.token_hex(4)
        value = f"mas_{key_id[2:]}_{secrets.token_urlsafe(32)}"
        now = time.time()
        source_list = sorted(set(sources)) if sources is not None else None
        self._conn.execute(
            "INSERT INTO api_keys (id, name, hash, scopes, created_at, expires_at, sources) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                key_id, name, hash_key(value), json.dumps(sorted(set(scopes))), now, expires_at,
                json.dumps(source_list) if source_list is not None else None,
            ),
        )
        self._conn.commit()
        return {
            "id": key_id, "name": name, "scopes": sorted(set(scopes)), "key": value, "created_at": now,
            "expires_at": expires_at, "sources": source_list,
        }

    @locked
    def find_api_key(self, value: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM api_keys WHERE hash = ? AND revoked_at IS NULL", (hash_key(value),)
        ).fetchone()
        if row is None:
            return None
        # Ключ с истёкшим сроком не работает (SEC-12).
        if row["expires_at"] is not None and row["expires_at"] <= time.time():
            return None
        now = time.time()
        # Время последнего использования пишем не чаще раза в минуту.
        if not row["last_used_at"] or now - row["last_used_at"] > 60:
            self._conn.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (now, row["id"]))
            self._conn.commit()
        return {
            "id": row["id"],
            "name": row["name"],
            "scopes": json.loads(row["scopes"]),
            "sources": json.loads(row["sources"]) if row["sources"] else None,
        }

    @locked
    def list_api_keys(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT id, name, scopes, created_at, last_used_at, revoked_at, expires_at, sources FROM api_keys ORDER BY created_at"
        ).fetchall()
        now = time.time()
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "scopes": json.loads(row["scopes"]),
                "sources": json.loads(row["sources"]) if row["sources"] else None,
                "created_at": row["created_at"],
                "last_used_at": row["last_used_at"],
                "expires_at": row["expires_at"],
                "expired": row["expires_at"] is not None and row["expires_at"] <= now,
                "revoked": row["revoked_at"] is not None,
            }
            for row in rows
        ]

    @locked
    def revoke_api_key(self, key_id: str) -> bool:
        cursor = self._conn.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (time.time(), key_id)
        )
        self._conn.commit()
        return cursor.rowcount > 0

    # --- Журнал аудита (SEC-12) ---

    @locked
    def audit(self, principal: str, action: str, target: str | None = None, detail: dict | None = None) -> None:
        self._conn.execute(
            "INSERT INTO audit (at, principal, action, target, detail) VALUES (?, ?, ?, ?, ?)",
            (time.time(), principal, action, target, json.dumps(detail or {}, ensure_ascii=False)),
        )
        self._conn.commit()

    @locked
    def list_audit(self, limit: int = 100, before: int | None = None) -> list[dict]:
        sql = "SELECT * FROM audit"
        values: list = []
        if before:
            sql += " WHERE id < ?"
            values.append(before)
        sql += " ORDER BY id DESC LIMIT ?"
        values.append(limit)
        return [
            {
                "id": row["id"], "at": row["at"], "principal": row["principal"], "action": row["action"],
                "target": row["target"], "detail": json.loads(row["detail"] or "{}"),
            }
            for row in self._conn.execute(sql, values).fetchall()
        ]

    # --- Idempotency-Key ---

    @locked
    def get_idempotent(self, key: str, principal: str, ttl: float = 86400) -> tuple[int, dict] | None:
        row = self._conn.execute(
            "SELECT status_code, body, created_at FROM idempotency WHERE key = ? AND principal = ?",
            (key, principal),
        ).fetchone()
        if row is None or time.time() - row["created_at"] > ttl:
            return None
        return row["status_code"], json.loads(row["body"])

    @locked
    def save_idempotent(self, key: str, principal: str, status_code: int, body: dict) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO idempotency (key, principal, status_code, body, created_at) VALUES (?, ?, ?, ?, ?)",
            (key, principal, status_code, json.dumps(body, ensure_ascii=False), time.time()),
        )
        self._conn.execute("DELETE FROM idempotency WHERE created_at < ?", (time.time() - 86400,))
        self._conn.commit()

    # --- Ноги звонка ---

    @locked
    def add_call_leg(self, recording_id: str, leg: str, channel: str) -> str:
        leg_uuid = str(uuid.uuid4())
        self._conn.execute(
            "INSERT INTO call_legs (uuid, recording_id, leg, channel, updated_at) VALUES (?, ?, ?, ?, ?)",
            (leg_uuid, recording_id, leg, channel, time.time()),
        )
        self._conn.commit()
        return leg_uuid

    @locked
    def find_call_leg(self, leg_uuid: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM call_legs WHERE uuid = ?", (str(uuid.UUID(leg_uuid)) if _is_uuid(leg_uuid) else leg_uuid,)
        ).fetchone()
        return dict(row) if row else None

    @locked
    def call_legs(self, recording_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM call_legs WHERE recording_id = ? ORDER BY leg", (recording_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    @locked
    def set_call_leg(self, leg_uuid: str, state: str, seconds: float | None = None) -> None:
        if seconds is None:
            self._conn.execute(
                "UPDATE call_legs SET state = ?, updated_at = ? WHERE uuid = ?", (state, time.time(), leg_uuid)
            )
        else:
            self._conn.execute(
                "UPDATE call_legs SET state = ?, seconds = ?, updated_at = ? WHERE uuid = ?",
                (state, seconds, time.time(), leg_uuid),
            )
        self._conn.commit()


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError, TypeError):
        return False
