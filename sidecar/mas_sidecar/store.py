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

import json
import math
import sqlite3
import time
import uuid
import wave
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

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

MIGRATIONS: dict[int, str] = {
    1: SCHEMA_V1,
    2: SCHEMA_V2,
    3: SCHEMA_V3,
}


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


class Store:
    """Обёртка над SQLite. Один экземпляр на процесс."""

    def __init__(self, db_path: Path, audio_dir: Path) -> None:
        self.db_path = db_path
        self.audio_dir = audio_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def _migrate(self) -> None:
        """Применяет недостающие миграции по порядку."""
        current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            try:
                self._conn.executescript(MIGRATIONS[version])
            except sqlite3.OperationalError as error:
                # Повторный запуск на базе, созданной до появления миграций:
                # колонка уже есть, но версия ещё не записана.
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

    def create_recording(self, title: str = "", model_id: str = "") -> Recording:
        recording_id = uuid.uuid4().hex[:12]
        started = time.time()
        self._conn.execute(
            "INSERT INTO recordings (id, title, started_at, status, model_id) "
            "VALUES (?, ?, ?, 'recording', ?)",
            (recording_id, title, started, model_id),
        )
        self._conn.commit()
        return Recording(recording_id, title, started, 0.0, "recording", model_id, None, {})

    def set_status(self, recording_id: str, status: str, error: str | None = None) -> None:
        self._conn.execute(
            "UPDATE recordings SET status = ?, error = ? WHERE id = ?",
            (status, error, recording_id),
        )
        self._conn.commit()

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
            "SELECT * FROM recordings ORDER BY started_at DESC LIMIT ?", (limit,)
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
        )

    def delete_recording(self, recording_id: str) -> bool:
        self._conn.execute("DELETE FROM segments_fts WHERE recording_id = ?", (recording_id,))
        self._conn.execute("DELETE FROM notes WHERE recording_id = ?", (recording_id,))
        self._conn.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
        self._conn.commit()
        for file in self.audio_dir.glob(f"{recording_id}-*.wav"):
            file.unlink(missing_ok=True)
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

    def search(self, query: str, limit: int = 50) -> list[dict]:
        """Полнотекстовый поиск по расшифровкам."""
        if not query.strip():
            return []
        rows = self._conn.execute(
            "SELECT s.recording_id, s.channel, s.start, s.text, r.title, r.started_at "
            "FROM segments_fts f "
            "JOIN segments s ON s.id = f.segment_id "
            "JOIN recordings r ON r.id = s.recording_id "
            "WHERE segments_fts MATCH ? "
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
