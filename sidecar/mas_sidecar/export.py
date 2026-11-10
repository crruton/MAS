"""Экспорт встречи в Markdown.

Формат стабилен: его читает человек и разбирает внешний инструмент. Заголовки
фиксированы, таймкоды в формате ``mm:ss``.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def stamp(seconds: float) -> str:
    """Секунды в ``mm:ss``. Часы не нужны: встреча короче суток."""
    total = max(0, int(seconds or 0))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def safe_filename(title: str, recording_id: str = "") -> str:
    """Имя файла без недопустимых символов. Пустое название заменяется датой."""
    base = _INVALID.sub("-", (title or "").strip()).strip(" .-")
    base = re.sub(r"\s+", " ", base)
    base = re.sub(r"\s*-\s*", "-", base).strip(" .-")
    base = re.sub(r"-{2,}", "-", base)
    if not base:
        base = f"встреча-{recording_id[:8]}" if recording_id else "встреча"
    return f"{base[:80]}.md"


def to_markdown(recording: Any, segments: list[Any], note: str | None = None) -> str:
    """Собирает Markdown из записи, сегментов и заметки.

    ``recording`` — объект с полями ``title``, ``started_at``, ``duration``,
    ``model_id``. Сегменты — словари или объекты с ``channel``, ``start``,
    ``text``.
    """
    title = (getattr(recording, "title", "") or "").strip() or "Встреча без названия"
    lines: list[str] = [f"# {title}", ""]

    started = getattr(recording, "started_at", None)
    duration = getattr(recording, "duration", 0.0) or 0.0
    model_id = getattr(recording, "model_id", "") or ""

    meta: list[str] = []
    if started:
        from datetime import datetime

        meta.append(datetime.fromtimestamp(started).strftime("%d.%m.%Y %H:%M"))
    meta.append(f"длительность {stamp(duration)}")
    if model_id:
        meta.append(f"модель {model_id}")
    lines.append(f"*{' · '.join(meta)}*")
    lines.append("")

    if note:
        lines += ["## Заметки", "", note.strip(), ""]

    lines += ["## Расшифровка", ""]
    if not segments:
        lines += ["Речь не распознана.", ""]
    for segment in segments:
        channel = segment.get("channel") if isinstance(segment, dict) else getattr(segment, "channel", "")
        text = segment.get("text") if isinstance(segment, dict) else getattr(segment, "text", "")
        start = segment.get("start") if isinstance(segment, dict) else getattr(segment, "start", 0.0)
        who = "Вы" if channel == "mic" else "Собеседник"
        cleaned = str(text or "").strip()
        if not cleaned:
            continue
        lines.append(f"**{stamp(start)} · {who}:** {cleaned}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_export(
    recording: Any,
    segments: list[Any],
    note: str | None,
    export_dir: str | Path,
) -> Path:
    """Сохраняет Markdown в ``export_dir/ГГГГ-ММ-ДД/ЧЧ-ММ-СС Название.md``.

    Папка дня создаётся автоматически. Если имя уже занято, добавляется
    короткий id записи, чтобы не перезаписать чужой файл.
    """
    started = getattr(recording, "started_at", None)
    moment = datetime.fromtimestamp(started) if started else datetime.now()
    day_dir = Path(export_dir) / moment.strftime("%Y-%m-%d")
    day_dir.mkdir(parents=True, exist_ok=True)

    title = getattr(recording, "title", "") or ""
    recording_id = getattr(recording, "id", "") or ""
    filename = f"{moment.strftime('%H-%M-%S')} {safe_filename(title, recording_id)}"
    path = day_dir / filename
    if path.exists():
        stem = safe_filename(title, recording_id)[:-3]
        path = day_dir / f"{moment.strftime('%H-%M-%S')} {stem}-{recording_id[:6]}.md"

    path.write_text(to_markdown(recording, segments, note), encoding="utf-8")
    return path
