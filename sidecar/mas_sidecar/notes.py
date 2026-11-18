"""Заметки по расшифровке через OpenAI-совместимый API.

Правило деградации: если ключа нет, сеть недоступна или сервер ответил
ошибкой, поднимается ``NoteError`` с понятным текстом. Расшифровка при этом
не теряется: она уже сохранена в SQLite.

Провайдер один — ``POST {base_url}/chat/completions``. Этого достаточно для
OpenAI, OpenRouter, Ollama, LM Studio и vLLM. Ключ берётся из окружения,
чтобы не хранить секреты в базе и в репозитории.
"""

from __future__ import annotations

import os
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
PROMPT_FILE = "meeting_default.md"

# Шаблоны заметок (NOTES-1): идентификатор → файл промпта и подпись.
TEMPLATES: dict[str, tuple[str, str]] = {
    "meeting": ("meeting_default.md", "Встреча"),
    "call": ("call.md", "Звонок с клиентом"),
    "interview": ("interview.md", "Интервью"),
}
DEFAULT_TEMPLATE = "meeting"
# Длинная расшифровка делится на части (NOTES-2). Предел в символах.
DEFAULT_MAX_CHARS = 48000

PART_PROMPT = """Ты помощник, который делает черновые заметки по части длинной встречи.
Верни Markdown: факты, решения, задачи с ответственными и сроками, вопросы.
Пиши только то, что есть в этой части. Не делай общих выводов: их сделают
по всем частям сразу."""

FALLBACK_PROMPT = """Ты помощник, который делает заметки по встрече на русском языке.
Верни только Markdown: краткое резюме, решения, задачи с ответственными и
сроками, открытые вопросы. Не выдумывай факты, которых нет в расшифровке."""


class NoteError(RuntimeError):
    """Ошибка генерации заметок с понятным пользователю текстом."""


@dataclass(frozen=True)
class LLMConfig:
    """Настройки LLM из переменных окружения."""

    base_url: str
    model: str
    api_key: str | None
    timeout: float = 120.0

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @property
    def key_source(self) -> str | None:
        """Имя переменной, из которой взят ключ. Само значение не раскрываем."""
        if os.environ.get("MAS_LLM_API_KEY"):
            return "MAS_LLM_API_KEY"
        if os.environ.get("OPENAI_API_KEY"):
            return "OPENAI_API_KEY"
        return None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "LLMConfig":
        source = env if env is not None else os.environ
        raw_timeout = source.get("MAS_LLM_TIMEOUT") or "120"
        try:
            timeout = max(5.0, float(raw_timeout))
        except ValueError:
            timeout = 120.0
        return cls(
            base_url=(source.get("MAS_LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
            model=source.get("MAS_LLM_MODEL") or DEFAULT_MODEL,
            api_key=source.get("MAS_LLM_API_KEY") or source.get("OPENAI_API_KEY"),
            timeout=timeout,
        )


def _prompt_path(template: str = DEFAULT_TEMPLATE) -> Path:
    filename = TEMPLATES.get(template, TEMPLATES[DEFAULT_TEMPLATE])[0]
    return Path(__file__).resolve().with_name("prompts") / filename


def list_templates() -> list[dict]:
    return [{"id": key, "label": label} for key, (_file, label) in TEMPLATES.items()]


def max_chars() -> int:
    try:
        return max(2000, int(os.environ.get("MAS_LLM_MAX_CHARS", DEFAULT_MAX_CHARS)))
    except ValueError:
        return DEFAULT_MAX_CHARS


def tls_verify() -> bool | str | ssl.SSLContext:
    """Возвращает параметр ``verify`` для httpx.

    Порядок выбора:

    1. ``MAS_LLM_CA_BUNDLE`` — путь к своему CA-файлу;
    2. ``MAS_LLM_INSECURE=1`` — отключить проверку явно (крайний случай);
    3. системное хранилище сертификатов через ``truststore``;
    4. встроенный набор ``certifi``, если ``truststore`` недоступен.

    Системное хранилище нужно потому, что корпоративные и национальные CA
    часто установлены в Windows, но отсутствуют в ``certifi``.
    """
    bundle = (os.environ.get("MAS_LLM_CA_BUNDLE") or "").strip()
    if bundle:
        return bundle
    insecure = (os.environ.get("MAS_LLM_INSECURE") or "").strip().lower()
    if insecure in {"1", "true", "yes", "on"}:
        return False
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001 — нет пакета или ОС без поддержки
        return True


def load_system_prompt(template: str = DEFAULT_TEMPLATE) -> str:
    """Читает промпт шаблона из пакета. Если файла нет, работает встроенный текст."""
    try:
        text = _prompt_path(template).read_text(encoding="utf-8").strip()
    except OSError:
        return FALLBACK_PROMPT
    return text or FALLBACK_PROMPT


def _speaker(segment: Any, speakers: dict | None = None) -> str:
    channel = segment.get("channel") if isinstance(segment, dict) else getattr(segment, "channel", "")
    names = {"mic": "Вы", "system": "Собеседник", **(speakers or {})}
    return names.get("mic" if channel == "mic" else "system", "Собеседник")


def _text(segment: Any) -> str:
    value = segment.get("text") if isinstance(segment, dict) else getattr(segment, "text", "")
    return str(value or "").strip()


def _start(segment: Any) -> float:
    value = segment.get("start") if isinstance(segment, dict) else getattr(segment, "start", 0.0)
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def format_transcript(segments: list[Any], speakers: dict | None = None) -> str:
    """Собирает расшифровку в текст с таймкодами и метками говорящих."""
    return "\n".join(transcript_lines(segments, speakers))


def transcript_lines(segments: list[Any], speakers: dict | None = None) -> list[str]:
    lines: list[str] = []
    for segment in segments:
        text = _text(segment)
        if not text:
            continue
        position = int(_start(segment))
        minutes, seconds = divmod(position, 60)
        lines.append(f"[{minutes:02d}:{seconds:02d}] {_speaker(segment, speakers)}: {text}")
    return lines


def split_lines(lines: list[str], limit: int) -> list[str]:
    """Делит строки на части не длиннее ``limit`` символов. Строку не режет."""
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        if current and size + len(line) + 1 > limit:
            parts.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        parts.append("\n".join(current))
    return parts


def build_messages(
    segments: list[Any],
    title: str,
    template: str = DEFAULT_TEMPLATE,
    speakers: dict | None = None,
) -> list[dict[str, str]]:
    transcript = format_transcript(segments, speakers)
    user = (
        f"Название встречи: {title.strip() or 'без названия'}\n\n"
        f"Расшифровка:\n{transcript}"
    )
    return [
        {"role": "system", "content": load_system_prompt(template)},
        {"role": "user", "content": user},
    ]


def generate_note(
    segments: list[Any],
    title: str = "",
    config: LLMConfig | None = None,
    client: Any | None = None,
    template: str = DEFAULT_TEMPLATE,
    speakers: dict | None = None,
) -> str:
    """Возвращает Markdown с заметками. Бросает ``NoteError`` при ошибке.

    Длинная расшифровка (больше ``MAS_LLM_MAX_CHARS`` символов) делится на
    части. LLM делает черновик по каждой части, затем сводит черновики по
    шаблону (NOTES-2).
    """
    settings = config or LLMConfig.from_env()
    if not settings.configured:
        raise NoteError(
            "Нет ключа LLM. Задайте MAS_LLM_API_KEY или OPENAI_API_KEY "
            "в настройках приложения или в окружении."
        )
    if not any(_text(segment) for segment in segments):
        raise NoteError("В расшифровке нет текста. Заметки не из чего собирать.")

    if template not in TEMPLATES:
        template = DEFAULT_TEMPLATE
    lines = transcript_lines(segments, speakers)
    limit = max_chars()
    if sum(len(line) + 1 for line in lines) <= limit:
        return _chat(build_messages(segments, title, template, speakers), settings, client)

    parts = split_lines(lines, limit)
    drafts: list[str] = []
    for index, part in enumerate(parts, start=1):
        drafts.append(
            _chat(
                [
                    {"role": "system", "content": PART_PROMPT},
                    {"role": "user", "content": f"Название встречи: {title.strip() or 'без названия'}\nЧасть {index} из {len(parts)}.\n\nРасшифровка:\n{part}"},
                ],
                settings,
                client,
            )
        )
    merged = "\n\n".join(f"### Часть {index}\n\n{draft}" for index, draft in enumerate(drafts, start=1))
    return _chat(
        [
            {"role": "system", "content": load_system_prompt(template)},
            {
                "role": "user",
                "content": (
                    f"Название встречи: {title.strip() or 'без названия'}\n\n"
                    f"Встреча длинная. Ниже черновые заметки по {len(parts)} частям по порядку. "
                    "Сведи их в одни заметки по структуре. Убери повторы.\n\n" + merged
                ),
            },
        ],
        settings,
        client,
    )


def _chat(messages: list[dict[str, str]], settings: LLMConfig, client: Any | None = None) -> str:
    """Один вызов chat/completions. Бросает ``NoteError`` с понятным текстом."""
    payload = {
        "model": settings.model,
        "messages": messages,
        "temperature": 0.2,
    }
    http = client or httpx
    try:
        response = http.post(
            f"{settings.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.api_key}"},
            json=payload,
            timeout=settings.timeout,
            verify=tls_verify(),
        )
    except httpx.TimeoutException as error:
        raise NoteError(
            f"LLM не ответила за {settings.timeout:.0f} с. "
            "Проверьте сеть или выберите локальную модель."
        ) from error
    except httpx.HTTPError as error:
        text = str(error)
        if "CERTIFICATE_VERIFY_FAILED" in text:
            raise NoteError(
                "Не удалось проверить сертификат LLM. Установите корневой "
                "сертификат в систему или задайте MAS_LLM_CA_BUNDLE."
            ) from error
        raise NoteError(f"Сеть недоступна для LLM: {error}") from error

    if response.status_code == 401:
        raise NoteError("Ключ LLM отклонён сервером. Проверьте ключ в настройках.")
    if response.status_code == 429:
        raise NoteError("Превышен лимит запросов LLM. Повторите позже.")
    if response.status_code >= 400:
        raise NoteError(f"LLM вернула {response.status_code}: {response.text[:300]}")

    try:
        body = response.json()
    except ValueError as error:
        raise NoteError(f"LLM вернула не JSON: {response.text[:200]}") from error

    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise NoteError("LLM вернула ответ без текста заметок.") from error

    markdown = str(content or "").strip()
    if not markdown:
        raise NoteError("LLM вернула пустой ответ.")
    return markdown
