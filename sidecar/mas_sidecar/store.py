"""Хранилище записей: SQLite плюс файлы WAV.

Схема повторяет дизайн из openspec/changes/mas-mvp/design.md:
recordings, segments, notes. Поиск — FTS5 по тексту сегментов.

Правило: аудио не теряется. Если расшифровка упала, файл остаётся на диске,
а запись получает статус failed с текстом ошибки.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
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

CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text,
    recording_id UNINDEXED,
    segment_id UNINDEXED,
    tokenize = 'unicode61'
);
"""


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
        self._conn.executescript(SCHEMA)
        self._conn.commit()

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

    def get_recording(self, recording_id: str) -> Recording | None:
        row = self._conn.execute(
            "SELECT * FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()
        if row is None:
            return None
        return Recording(
            id=row["id"],
            title=row["title"],
            started_at=row["started_at"],
            duration=row["duration"],
            status=row["status"],
            model_id=row["model_id"],
            error=row["error"],
            channels=json.loads(row["channels"] or "{}"),
        )

    def list_recordings(self, limit: int = 100) -> list[Recording]:
        rows = self._conn.execute(
            "SELECT * FROM recordings ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            Recording(
                id=row["id"],
                title=row["title"],
                started_at=row["started_at"],
                duration=row["duration"],
                status=row["status"],
                model_id=row["model_id"],
                error=row["error"],
                channels=json.loads(row["channels"] or "{}"),
            )
            for row in rows
        ]

    def delete_recording(self, recording_id: str) -> bool:
        self._conn.execute("DELETE FROM segments_fts WHERE recording_id = ?", (recording_id,))
        self._conn.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
        self._conn.commit()
        for file in self.audio_dir.glob(f"{recording_id}-*.wav"):
            file.unlink(missing_ok=True)
        return True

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
