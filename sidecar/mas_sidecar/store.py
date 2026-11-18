"""Хранилище записей: SQLite плюс файлы WAV.

Схема повторяет дизайн из openspec/changes/mas-mvp/design.md:
recordings, segments, notes. Поиск — FTS5 по тексту сегментов.

Правило: аудио не теряется. Если расшифровка упала, файл остаётся на диске,
а запись получает статус failed с текстом ошибки.

Миграции: номер схемы хранится в ``PRAGMA user_version``. Новое изменение
добавляется в ``MIGRATIONS`` с следующим номером. Старые базы обновляются
при старте, данные не удаляются.
"""

from __future__ import annotations

import functools
import json
import math
import re
import sqlite3
import threading
import time
import uuid
import wave
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .store_ext import IntegrationMixin

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    duration REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'recording',
    model_id TEXT NOT NULL DEFAULT '',
    error TEXT,
    channels TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id TEXT NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    text TEXT NOT NULL,
    language TEXT,
    probability REAL
);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id TEXT NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    markdown TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_segments_recording ON segments(recording_id, start);
CREATE INDEX IF NOT EXISTS idx_notes_recording ON notes(recording_id);
CREATE INDEX IF NOT EXISTS idx_recordings_started ON recordings(started_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text,
    recording_id UNINDEXED,
    segment_id UNINDEXED,
    tokenize = 'unicode61'
);
"""

# Версия 2: быстрый поиск по заметкам не нужен, но нужен признак, что запись
# отредактирована вручную. Колонка не влияет на чтение старых баз.
SCHEMA_V2 = """
ALTER TABLE recordings ADD COLUMN title_edited INTEGER NOT NULL DEFAULT 0;
"""

SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Версия 4: интеграционный API v2 (ADR 0017, 0018). Источник и внешний
# идентификатор записи, метаданные, очередь заданий, события, вебхуки, ключи
# сервисов, ответы для Idempotency-Key и ноги звонков.
SCHEMA_V4 = """
ALTER TABLE recordings ADD COLUMN source TEXT NOT NULL DEFAULT 'desktop';
ALTER TABLE recordings ADD COLUMN external_id TEXT;
ALTER TABLE recordings ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}';
ALTER TABLE recordings ADD COLUMN speakers TEXT NOT NULL DEFAULT '{}';
ALTER TABLE recordings ADD COLUMN updated_at REAL;
CREATE INDEX IF NOT EXISTS idx_recordings_external ON recordings(external_id);
CREATE INDEX IF NOT EXISTS idx_recordings_status ON recordings(status);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    recording_id TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_recording ON jobs(recording_id);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    recording_id TEXT,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS webhooks (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    events TEXT NOT NULL DEFAULT '["*"]',
    secret TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    failures INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id TEXT PRIMARY KEY,
    webhook_id TEXT NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    event_seq INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    last_status_code INTEGER,
    last_error TEXT,
    created_at REAL NOT NULL,
    delivered_at REAL
);
CREATE INDEX IF NOT EXISTS idx_deliveries_due ON webhook_deliveries(status, next_attempt_at);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL
);

CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT NOT NULL,
    principal TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    body TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (key, principal)
);

CREATE TABLE IF NOT EXISTS call_legs (
    uuid TEXT PRIMARY KEY,
    recording_id TEXT NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    leg TEXT NOT NULL,
    channel TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'waiting',
    seconds REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_call_legs_recording ON call_legs(recording_id);
"""

# Версия 5: корзина (UX-17), срок и источники ключей (SEC-12, API-16),
# журнал аудита (SEC-12). См. ADR 0021.
SCHEMA_V5 = """
ALTER TABLE recordings ADD COLUMN deleted_at REAL;
CREATE INDEX IF NOT EXISTS idx_recordings_deleted ON recordings(deleted_at);
ALTER TABLE api_keys ADD COLUMN expires_at REAL;
ALTER TABLE api_keys ADD COLUMN sources TEXT;
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    principal TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit(at);
"""

MIGRATIONS: dict[int, str] = {
    1: SCHEMA_V1,
    2: SCHEMA_V2,
    3: SCHEMA_V3,
    4: SCHEMA_V4,
    5: SCHEMA_V5,
}

# Статусы, в которых запись ждёт или проходит обработку. После сбоя процесса
# такие записи без задания в очереди восстанавливаются при старте.
ACTIVE_STATUSES = ("queued", "processing", "transcribing")


@dataclass
class Recording:
    id: str
    title: str
    started_at: float
    duration: float
    status: str
    model_id: str
    error: str | None
    channels: dict
    title_edited: int = 0
    source: str = "desktop"
    external_id: str | None = None
    metadata: dict | None = None
    speakers: dict | None = None
    updated_at: float | None = None
    deleted_at: float | None = None


@dataclass(frozen=True)
class AudioInfo:
    """Сведения о WAV-канале без загрузки звука в память."""

    path: Path
    sample_rate: int
    samples: int
    # Средний уровень сигнала. -120 значит цифровую тишину.
    rms_dbfs: float = -120.0

    @property
    def duration(self) -> float:
        if self.sample_rate <= 0:
            return 0.0
        return self.samples / self.sample_rate


@dataclass(frozen=True)
class AudioBlock:
    """Один блок звука для расшифровки.

    ``keep_from`` и ``keep_to`` ограничивают время, за которое блок отвечает.
    Блок читается с запасом вперёд, чтобы модель видела конец фразы.
    """

    samples: np.ndarray
    sample_rate: int
    offset: float
    keep_from: float
    keep_to: float


def _rms_to_dbfs(value: float) -> float:
    """Переводит среднеквадратичную амплитуду в dBFS."""
    if value <= 0:
        return -120.0
    return max(-120.0, 20.0 * math.log10(value))


class ChannelWriter:
    """Пишет PCM-кадры канала сразу в WAV.

    Держать всю встречу в памяти нельзя: час записи стоит около 345 МБ на
    канал. Писатель хранит только счётчики, поэтому память не растёт.
    """

    def __init__(self, path: Path, sample_rate: int) -> None:
        self.path = path
        self.sample_rate = sample_rate
        self._wav = wave.open(str(path), "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)
        self._wav.setframerate(sample_rate)
        self._closed = False
        self._samples = 0
        self._sum_squares = 0.0

    def write(self, samples: np.ndarray) -> int:
        """Дописывает float32 в диапазоне [-1, 1]. Возвращает число отсчётов."""
        if samples.size == 0:
            return 0
        clipped = np.clip(samples, -1.0, 1.0)
        pcm = (clipped * 32767).astype(np.int16)
        self._wav.writeframes(pcm.tobytes())
        # Сумму считаем в float64: за час float32 накапливает заметную ошибку.
        values = samples.astype(np.float64)
        self._sum_squares += float(np.dot(values, values))
        self._samples += int(samples.size)
        return int(samples.size)

    @property
    def samples(self) -> int:
        return self._samples

    @property
    def duration(self) -> float:
        if self.sample_rate <= 0:
            return 0.0
        return self._samples / self.sample_rate

    @property
    def rms_dbfs(self) -> float:
        if self._samples == 0:
            return -120.0
        return _rms_to_dbfs(math.sqrt(self._sum_squares / self._samples))

    def info(self) -> AudioInfo:
        return AudioInfo(self.path, self.sample_rate, self._samples, self.rms_dbfs)

    def close(self) -> None:
        """Закрывает файл и записывает размер в заголовок WAV."""
        if not self._closed:
            self._wav.close()
            self._closed = True

    def discard(self) -> None:
        """Закрывает и удаляет файл: запись отменена."""
        self.close()
        self.path.unlink(missing_ok=True)


def scan_audio(path: Path) -> AudioInfo:
    """Читает WAV блоками и считает длительность и уровень сигнала."""
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        total = wav.getnframes()
        sum_squares = 0.0
        counted = 0
        while True:
            frames = wav.readframes(max(1, rate * 60))
            if not frames:
                break
            values = np.frombuffer(frames, dtype=np.int16).astype(np.float64) / 32768.0
            if channels > 1:
                values = values.reshape(-1, channels).mean(axis=1)
            sum_squares += float(np.dot(values, values))
            counted += int(values.size)
    rms = math.sqrt(sum_squares / counted) if counted else 0.0
    return AudioInfo(path, rate, total, _rms_to_dbfs(rms))


def iter_audio_blocks(
    path: Path,
    block_seconds: float = 300.0,
    overlap_seconds: float = 2.0,
) -> Iterator[AudioBlock]:
    """Читает WAV блоками. В памяти живёт один блок.

    Блок отвечает за отрезок ``[keep_from, keep_to)``. До конца отрезка
    читается ещё ``overlap_seconds`` звука: модель видит конец фразы, а
    следующий блок не повторяет уже принятые сегменты.
    """
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        total = wav.getnframes()
        step = max(1, int(block_seconds * rate))
        extra = max(0, int(overlap_seconds * rate))
        position = 0
        while position < total:
            wav.setpos(position)
            frames = wav.readframes(min(step + extra, total - position))
            if not frames:
                break
            values = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            if channels > 1:
                values = values.reshape(-1, channels).mean(axis=1)
            offset = position / rate
            yield AudioBlock(
                samples=values,
                sample_rate=rate,
                offset=offset,
                keep_from=offset,
                keep_to=min((position + step) / rate, total / rate),
            )
            position += step


def _split_sql(script: str) -> list[str]:
    """Делит скрипт миграции на операторы. Точка с запятой внутри строк не встречается."""
    return [part.strip() for part in script.split(";") if part.strip()]


_FTS_TOKEN = re.compile(r"[\w]+", re.UNICODE)


def fts_query(text: str) -> str:
    """Безопасный запрос FTS5: каждое слово — фраза в кавычках, связь «И».

    Последнее слово ищется по префиксу: так поиск работает при наборе.
    """
    tokens = _FTS_TOKEN.findall(text)
    if not tokens:
        return ""
    parts = [f'"{token}"' for token in tokens[:-1]]
    parts.append(f'"{tokens[-1]}"*')
    return " ".join(parts)


def repair_wav(path: Path) -> AudioInfo | None:
    """Чинит заголовок WAV после аварийного завершения процесса.

    ``wave`` пишет размер данных при закрытии файла. Если процесс упал, в
    заголовке остаётся ноль, а звук лежит в файле. Функция пересчитывает
    размер по длине файла. Поддержан только PCM16 моно без доп. блоков.
    """
    try:
        size = path.stat().st_size
        if size <= 44:
            return None
        with path.open("r+b") as handle:
            header = handle.read(44)
            if header[:4] != b"RIFF" or header[8:12] != b"WAVE" or header[36:40] != b"data":
                return None
            data_bytes = size - 44
            data_bytes -= data_bytes % 2
            handle.seek(4)
            handle.write((36 + data_bytes).to_bytes(4, "little"))
            handle.seek(40)
            handle.write(data_bytes.to_bytes(4, "little"))
        return scan_audio(path)
    except (OSError, wave.Error, EOFError):
        return None


def _locked(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class Store(IntegrationMixin):
    """Обёртка над SQLite. Один экземпляр на процесс."""

    def __init__(self, db_path: Path, audio_dir: Path) -> None:
        self.db_path = db_path
        self.audio_dir = audio_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        # Одно соединение делят поток HTTP, фоновая очередь, AudioSocket и
        # доставка вебхуков. Каждый вызов идёт под общим замком: курсоры
        # sqlite3 не потокобезопасны.
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 30000")
        try:
            # WAL: чтение не ждёт запись. Режим хранится в файле базы.
            self._conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError:
            pass
        self._migrate()

    def _migrate(self) -> None:
        """Применяет недостающие миграции по порядку."""
        current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            for statement in _split_sql(MIGRATIONS[version]):
                try:
                    self._conn.execute(statement)
                except sqlite3.OperationalError as error:
                    # Повторный запуск на базе, созданной до появления
                    # миграций: колонка уже есть, но версия ещё не записана.
                    if "duplicate column name" not in str(error).lower():
                        raise
            self._conn.execute(f"PRAGMA user_version = {int(version)}")
            self._conn.commit()

    @property
    def schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        self._conn.close()

    # --- Записи ---

    def create_recording(
        self,
        title: str = "",
        model_id: str = "",
        *,
        source: str = "desktop",
        external_id: str | None = None,
        metadata: dict | None = None,
        speakers: dict | None = None,
        status: str = "recording",
    ) -> Recording:
        recording_id = uuid.uuid4().hex[:12]
        started = time.time()
        self._conn.execute(
            "INSERT INTO recordings (id, title, started_at, status, model_id, source, "
            "external_id, metadata, speakers, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                recording_id,
                title,
                started,
                status,
                model_id,
                source,
                external_id,
                json.dumps(metadata or {}, ensure_ascii=False),
                json.dumps(speakers or {}, ensure_ascii=False),
                started,
            ),
        )
        self._conn.commit()
        return Recording(
            recording_id,
            title,
            started,
            0.0,
            status,
            model_id,
            None,
            {},
            source=source,
            external_id=external_id,
            metadata=metadata or {},
            speakers=speakers or {},
            updated_at=started,
        )

    def set_status(self, recording_id: str, status: str, error: str | None = None) -> None:
        self._conn.execute(
            "UPDATE recordings SET status = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, error, time.time(), recording_id),
        )
        self._conn.commit()

    def update_fields(self, recording_id: str, **fields) -> bool:
        """Меняет title, external_id, metadata, speakers, model_id."""
        allowed = {"title", "external_id", "metadata", "speakers", "model_id"}
        sets: list[str] = []
        values: list = []
        for key, value in fields.items():
            if key not in allowed:
                raise KeyError(key)
            if key in ("metadata", "speakers"):
                value = json.dumps(value or {}, ensure_ascii=False)
            sets.append(f"{key} = ?")
            values.append(value)
            if key == "title":
                sets.append("title_edited = 1")
        if not sets:
            return self.get_recording(recording_id) is not None
        sets.append("updated_at = ?")
        values.append(time.time())
        values.append(recording_id)
        cursor = self._conn.execute(
            f"UPDATE recordings SET {', '.join(sets)} WHERE id = ?", values
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def set_channels(self, recording_id: str, channels: dict) -> None:
        self._conn.execute(
            "UPDATE recordings SET channels = ? WHERE id = ?",
            (json.dumps(channels, ensure_ascii=False), recording_id),
        )
        self._conn.commit()

    def set_duration(self, recording_id: str, duration: float) -> None:
        self._conn.execute(
            "UPDATE recordings SET duration = ? WHERE id = ?",
            (duration, recording_id),
        )
        self._conn.commit()

    def update_title(self, recording_id: str, title: str) -> bool:
        cursor = self._conn.execute(
            "UPDATE recordings SET title = ?, title_edited = 1 WHERE id = ?",
            (title, recording_id),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def get_recording(self, recording_id: str) -> Recording | None:
        row = self._conn.execute(
            "SELECT * FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_recording(row)

    def list_recordings(self, limit: int = 100) -> list[Recording]:
        rows = self._conn.execute(
            "SELECT * FROM recordings WHERE deleted_at IS NULL ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row_to_recording(row) for row in rows]

    def query_recordings(
        self,
        *,
        status: str | None = None,
        source: str | None = None,
        external_id: str | None = None,
        since: float | None = None,
        until: float | None = None,
        before: tuple[float, str] | None = None,
        limit: int = 50,
        sources: tuple[str, ...] | None = None,
        deleted: bool = False,
    ) -> list[Recording]:
        """Список с фильтрами и курсором (started_at, id) по убыванию.

        ``deleted=True`` — только корзина. ``sources`` — разрешённые источники.
        """
        where: list[str] = ["deleted_at IS NOT NULL" if deleted else "deleted_at IS NULL"]
        values: list = []
        if sources is not None:
            if not sources:
                return []
            where.append(f"source IN ({','.join('?' for _ in sources)})")
            values.extend(sources)
        for column, value in (("status", status), ("source", source), ("external_id", external_id)):
            if value is not None:
                where.append(f"{column} = ?")
                values.append(value)
        if since is not None:
            where.append("started_at >= ?")
            values.append(since)
        if until is not None:
            where.append("started_at < ?")
            values.append(until)
        if before is not None:
            where.append("(started_at < ? OR (started_at = ? AND id < ?))")
            values.extend([before[0], before[0], before[1]])
        sql = "SELECT * FROM recordings"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ?"
        values.append(limit)
        rows = self._conn.execute(sql, values).fetchall()
        return [self._row_to_recording(row) for row in rows]

    def recordings_in_status(self, statuses: tuple[str, ...]) -> list[Recording]:
        marks = ",".join("?" for _ in statuses)
        rows = self._conn.execute(
            f"SELECT * FROM recordings WHERE status IN ({marks}) AND deleted_at IS NULL ORDER BY started_at", statuses
        ).fetchall()
        return [self._row_to_recording(row) for row in rows]

    def _row_to_recording(self, row: sqlite3.Row) -> Recording:
        return Recording(
            id=row["id"],
            title=row["title"],
            started_at=row["started_at"],
            duration=row["duration"],
            status=row["status"],
            model_id=row["model_id"],
            error=row["error"],
            channels=json.loads(row["channels"] or "{}"),
            title_edited=int(row["title_edited"] or 0) if "title_edited" in row.keys() else 0,
            source=row["source"] if "source" in row.keys() else "desktop",
            external_id=row["external_id"] if "external_id" in row.keys() else None,
            metadata=json.loads(row["metadata"] or "{}") if "metadata" in row.keys() else {},
            speakers=json.loads(row["speakers"] or "{}") if "speakers" in row.keys() else {},
            updated_at=row["updated_at"] if "updated_at" in row.keys() else None,
            deleted_at=row["deleted_at"] if "deleted_at" in row.keys() else None,
        )

    def trash_recording(self, recording_id: str) -> bool:
        """Переносит запись в корзину. Аудио и текст остаются до очистки."""
        cursor = self._conn.execute(
            "UPDATE recordings SET deleted_at = ?, updated_at = ? WHERE id = ? AND deleted_at IS NULL",
            (time.time(), time.time(), recording_id),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def restore_recording(self, recording_id: str) -> bool:
        cursor = self._conn.execute(
            "UPDATE recordings SET deleted_at = NULL, updated_at = ? WHERE id = ? AND deleted_at IS NOT NULL",
            (time.time(), recording_id),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def expired_trash(self, older_than_seconds: float) -> list[str]:
        rows = self._conn.execute(
            "SELECT id FROM recordings WHERE deleted_at IS NOT NULL AND deleted_at < ?",
            (time.time() - older_than_seconds,),
        ).fetchall()
        return [row["id"] for row in rows]

    def backup(self, target: Path) -> int:
        """Копирует базу через backup API SQLite. Возвращает размер файла."""
        target.parent.mkdir(parents=True, exist_ok=True)
        destination = sqlite3.connect(str(target))
        try:
            self._conn.commit()
            self._conn.backup(destination)
        finally:
            destination.close()
        return target.stat().st_size

    def delete_recording(self, recording_id: str) -> bool:
        self._conn.execute("DELETE FROM segments_fts WHERE recording_id = ?", (recording_id,))
        self._conn.execute("DELETE FROM notes WHERE recording_id = ?", (recording_id,))
        self._conn.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
        self._conn.execute("DELETE FROM call_legs WHERE recording_id = ?", (recording_id,))
        self._conn.commit()
        for channel in ("mic", "system"):
            self.audio_path(recording_id, channel).unlink(missing_ok=True)
        return True

    # --- Аудио ---

    def audio_path(self, recording_id: str, channel: str) -> Path:
        return self.audio_dir / f"{recording_id}-{channel}.wav"

    def open_audio_writer(self, recording_id: str, channel: str, sample_rate: int) -> ChannelWriter:
        """Открывает потоковый писатель канала. Кадры сразу идут на диск."""
        return ChannelWriter(self.audio_path(recording_id, channel), sample_rate)

    def audio_info(self, recording_id: str, channel: str) -> AudioInfo | None:
        """Длительность и уровень сигнала канала без загрузки всего WAV."""
        target = self.audio_path(recording_id, channel)
        if not target.exists():
            return None
        return scan_audio(target)

    def save_audio(
        self,
        recording_id: str,
        channel: str,
        samples: np.ndarray,
        sample_rate: int,
    ) -> str:
        """Сохраняет канал в WAV: 16 бит, моно. Нужно для повторной расшифровки."""
        clipped = np.clip(samples, -1.0, 1.0)
        pcm = (clipped * 32767).astype(np.int16)
        target = self.audio_path(recording_id, channel)
        with wave.open(str(target), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            wav.writeframes(pcm.tobytes())
        return str(target)

    def load_audio(self, recording_id: str, channel: str) -> tuple[np.ndarray, int] | None:
        target = self.audio_path(recording_id, channel)
        if not target.exists():
            return None
        with wave.open(str(target), "rb") as wav:
            rate = wav.getframerate()
            frames = wav.readframes(wav.getnframes())
        samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        return samples, rate

    def list_audio_channels(self, recording_id: str) -> list[str]:
        channels: list[str] = []
        for channel in ("mic", "system"):
            if self.audio_path(recording_id, channel).exists():
                channels.append(channel)
        return channels

    # --- Сегменты ---

    def add_segments(self, recording_id: str, segments: list) -> int:
        """Сохраняет сегменты и обновляет поисковый индекс."""
        inserted = 0
        for segment in segments:
            cursor = self._conn.execute(
                "INSERT INTO segments (recording_id, channel, start, end, text, language, probability) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    recording_id,
                    segment.channel,
                    segment.start,
                    segment.end,
                    segment.text,
                    segment.language,
                    segment.probability,
                ),
            )
            # Индекс FTS5 обновляем вручную: нужен segment_id.
            self._conn.execute(
                "INSERT INTO segments_fts (text, recording_id, segment_id) VALUES (?, ?, ?)",
                (segment.text, recording_id, cursor.lastrowid),
            )
            inserted += 1
        self._conn.commit()
        return inserted

    def clear_segments(self, recording_id: str) -> None:
        self._conn.execute("DELETE FROM segments_fts WHERE recording_id = ?", (recording_id,))
        self._conn.execute("DELETE FROM segments WHERE recording_id = ?", (recording_id,))
        self._conn.commit()

    def replace_segments(self, recording_id: str, segments: list) -> int:
        self.clear_segments(recording_id)
        return self.add_segments(recording_id, segments)

    def get_segments(self, recording_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT channel, start, end, text, language, probability FROM segments "
            "WHERE recording_id = ? ORDER BY start",
            (recording_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def search(self, query: str, limit: int = 50, *, raw: bool = False) -> list[dict]:
        """Полнотекстовый поиск по расшифровкам.

        По умолчанию запрос пользователя превращается в набор фраз FTS5:
        кавычки, скобки и операторы не ломают поиск. ``raw=True`` передаёт
        запрос в FTS5 как есть.
        """
        if not query.strip():
            return []
        if not raw:
            query = fts_query(query)
            if not query:
                return []
        rows = self._conn.execute(
            "SELECT s.recording_id, s.channel, s.start, s.text, r.title, r.started_at, r.source "
            "FROM segments_fts f "
            "JOIN segments s ON s.id = f.segment_id "
            "JOIN recordings r ON r.id = s.recording_id "
            "WHERE segments_fts MATCH ? AND r.deleted_at IS NULL "
            "ORDER BY rank LIMIT ?",
            (query, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    # --- Заметки ---

    def save_note(self, recording_id: str, markdown: str) -> None:
        self._conn.execute(
            "INSERT INTO notes (recording_id, markdown, created_at) VALUES (?, ?, ?)",
            (recording_id, markdown, time.time()),
        )
        self._conn.commit()

    def get_note_info(self, recording_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT markdown, created_at FROM notes WHERE recording_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (recording_id,),
        ).fetchone()
        return {"note": row["markdown"], "created_at": row["created_at"]} if row else None

    def get_note(self, recording_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT markdown FROM notes WHERE recording_id = ? ORDER BY created_at DESC LIMIT 1",
            (recording_id,),
        ).fetchone()
        return row["markdown"] if row else None

    # --- Настройки ---

    def set_setting(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


# Все методы, которые трогают соединение, идут под замком. Список явный:
# новые методы с SQL нужно добавлять сюда.
for _name in (
    "close",
    "create_recording",
    "set_status",
    "update_fields",
    "set_channels",
    "set_duration",
    "update_title",
    "get_recording",
    "list_recordings",
    "query_recordings",
    "recordings_in_status",
    "delete_recording",
    "add_segments",
    "clear_segments",
    "replace_segments",
    "get_segments",
    "search",
    "save_note",
    "get_note",
    "get_note_info",
    "set_setting",
    "get_setting",
    "trash_recording",
    "restore_recording",
    "expired_trash",
    "backup",
):
    setattr(Store, _name, _locked(getattr(Store, _name)))
