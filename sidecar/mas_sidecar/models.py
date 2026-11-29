"""Реестр моделей расшифровки.

Один список для локальных и облачных моделей. Оболочка получает его через
GET /models и строит выпадающий список. Пользователь не должен думать, где
считается модель: он выбирает модель, а sidecar решает, как её вызвать.

Правила:
- локальная модель не требует ключа и работает без сети;
- облачная модель требует ключ провайдера и сеть;
- если ключа нет, модель остаётся в списке, но помечается available=false
  с причиной. Скрывать её нельзя: пользователь должен видеть, что есть.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from typing import Literal

Kind = Literal["local", "api"]

# Пакеты, без которых локальный провайдер не работает.
# Контейнер собирается без них (см. sidecar/requirements-container.txt),
# поэтому проверка нужна: иначе список врёт, что модель доступна.
LOCAL_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "gigaam-v4-onnx": ("onnxruntime", "huggingface_hub", "sentencepiece"),
    "gigaam-onnx": ("onnx_asr",),
    "faster-whisper": ("faster_whisper",),
}


@dataclass(frozen=True)
class ModelSpec:
    """Описание модели расшифровки."""

    id: str
    label: str
    kind: Kind
    provider: str
    description: str
    # Размер на диске в мегабайтах. Для облачных моделей — None.
    size_mb: int | None = None
    # Переменная окружения с ключом. Для локальных моделей — None.
    key_env: str | None = None
    # Базовый URL API. Для локальных моделей — None.
    base_url: str | None = None
    # Имя модели в API провайдера, если отличается от id.
    api_model: str | None = None
    # Поддерживает ли модель русский язык.
    russian: bool = True
    # Нужен ли GPU для работы в реальном времени.
    needs_gpu: bool = False
    # Дополнительные сведения для интерфейса.
    notes: str = ""
    extra: dict = field(default_factory=dict)


# --- Локальные модели: GigaAM и faster-whisper -----------------------------

LOCAL_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="gigaam-v4-e2e-ctc",
        label="GigaAM-v4 CTC (локально)",
        kind="local",
        provider="gigaam-v4-onnx",
        description="Новая русская модель GigaAM-v4 в ONNX. Модель по умолчанию: точнее v3 и понимает английский.",
        size_mb=231,
        notes="Русский и английский, пунктуация. Не требует PyTorch.",
        extra={"variant": "ctc", "quantization": "int8"},
    ),
    ModelSpec(
        id="gigaam-v4-e2e-rnnt",
        label="GigaAM-v4 RNNT (локально)",
        kind="local",
        provider="gigaam-v4-onnx",
        description="Русская модель GigaAM-v4 в ONNX. Точнее CTC на сложной речи, но медленнее.",
        size_mb=244,
        notes="Русский и английский, пунктуация. Не требует PyTorch.",
        extra={"variant": "rnnt", "quantization": "int8"},
    ),
    ModelSpec(
        id="gigaam-v3-e2e-ctc",
        label="GigaAM-v3 CTC (локально)",
        kind="local",
        provider="gigaam-onnx",
        description="Русская модель GigaAM-v3 в ONNX. Модель по умолчанию: быстрее RNNT и меньше памяти, чем у Whisper small.",
        size_mb=215,
        notes="Русский язык, пунктуация. Около 1 ГБ ОЗУ при работе. Не требует PyTorch.",
        extra={"onnx_model": "gigaam-v3-e2e-ctc", "quantization": "int8"},
    ),
    ModelSpec(
        id="gigaam-v3-e2e-rnnt",
        label="GigaAM-v3 RNNT (локально)",
        kind="local",
        provider="gigaam-onnx",
        description="Русская модель GigaAM-v3 в ONNX. Точнее CTC на сложной речи, но медленнее.",
        size_mb=217,
        notes="Русский язык, пунктуация. Около 1 ГБ ОЗУ при работе. Не требует PyTorch.",
        extra={"onnx_model": "gigaam-v3-e2e-rnnt", "quantization": "int8"},
    ),
    ModelSpec(
        id="tiny",
        label="Whisper tiny (локально)",
        kind="local",
        provider="faster-whisper",
        description="Самая быстрая и самая неточная. Для проверки, что всё работает.",
        size_mb=75,
        russian=False,
        notes="Русский распознаёт плохо. Для черновика.",
    ),
    ModelSpec(
        id="base",
        label="Whisper base (локально)",
        kind="local",
        provider="faster-whisper",
        description="Быстрая, качество ниже среднего.",
        size_mb=145,
        russian=False,
        notes="Русский распознаёт слабо.",
    ),
    ModelSpec(
        id="small",
        label="Whisper small (локально)",
        kind="local",
        provider="faster-whisper",
        description="Запасная модель. Разумный баланс скорости и качества, но требует больше памяти, чем GigaAM.",
        size_mb=484,
        notes="Рекомендуется для CPU. Может вытеснять Docker при нехватке ОЗУ.",
    ),
    ModelSpec(
        id="medium",
        label="Whisper medium (локально)",
        kind="local",
        provider="faster-whisper",
        description="Заметно точнее small, но медленнее.",
        size_mb=1530,
        notes="На CPU может отставать от реального времени. Требует много ОЗУ.",
    ),
    ModelSpec(
        id="large-v3",
        label="Whisper large-v3 (локально)",
        kind="local",
        provider="faster-whisper",
        description="Лучшее качество среди локальных моделей.",
        size_mb=3090,
        needs_gpu=True,
        notes="На CPU без GPU отстаёт от реального времени. Требует много ОЗУ.",
    ),
    ModelSpec(
        id="large-v3-turbo",
        label="Whisper large-v3-turbo (локально)",
        kind="local",
        provider="faster-whisper",
        description="Почти качество large-v3 при скорости в несколько раз выше.",
        size_mb=1620,
        notes="Хороший выбор при наличии GPU. Требует много ОЗУ.",
    ),
)


# --- Облачные модели -------------------------------------------------------

API_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="openai-whisper-1",
        label="OpenAI whisper-1 (API)",
        kind="api",
        provider="openai",
        description="Облачная расшифровка OpenAI. Стабильное качество, нужна сеть.",
        key_env="OPENAI_API_KEY",
        base_url="https://api.openai.com/v1",
        api_model="whisper-1",
        notes="Данные уходят на сервер OpenAI.",
    ),
    ModelSpec(
        id="openai-gpt-4o-transcribe",
        label="OpenAI gpt-4o-transcribe (API)",
        kind="api",
        provider="openai",
        description="Новая модель OpenAI. Точнее whisper-1 на шумных записях.",
        key_env="OPENAI_API_KEY",
        base_url="https://api.openai.com/v1",
        api_model="gpt-4o-transcribe",
        notes="Данные уходят на сервер OpenAI.",
    ),
    ModelSpec(
        id="openai-gpt-4o-mini-transcribe",
        label="OpenAI gpt-4o-mini-transcribe (API)",
        kind="api",
        provider="openai",
        description="Дешевле gpt-4o-transcribe, качество немного ниже.",
        key_env="OPENAI_API_KEY",
        base_url="https://api.openai.com/v1",
        api_model="gpt-4o-mini-transcribe",
        notes="Данные уходят на сервер OpenAI.",
    ),
    ModelSpec(
        id="groq-whisper-large-v3",
        label="Groq whisper-large-v3 (API)",
        kind="api",
        provider="groq",
        description="large-v3 на быстрых серверах Groq. Очень низкая задержка.",
        key_env="GROQ_API_KEY",
        base_url="https://api.groq.com/openai/v1",
        api_model="whisper-large-v3",
        notes="Данные уходят на сервер Groq.",
    ),
    ModelSpec(
        id="groq-whisper-large-v3-turbo",
        label="Groq whisper-large-v3-turbo (API)",
        kind="api",
        provider="groq",
        description="Быстрая и дешёвая расшифровка через Groq.",
        key_env="GROQ_API_KEY",
        base_url="https://api.groq.com/openai/v1",
        api_model="whisper-large-v3-turbo",
        notes="Данные уходят на сервер Groq.",
    ),
    ModelSpec(
        id="custom-openai-compatible",
        label="Свой OpenAI-совместимый сервер (API)",
        kind="api",
        provider="custom",
        description="Любой сервер с эндпоинтом /audio/transcriptions. Например, локальный vLLM или LM Studio.",
        key_env="MAS_ASR_API_KEY",
        base_url=None,
        api_model=None,
        notes="Нужно указать base_url и имя модели в настройках.",
    ),
)


ALL_MODELS: tuple[ModelSpec, ...] = LOCAL_MODELS + API_MODELS

DEFAULT_MODEL_ID = "gigaam-v4-e2e-ctc"

_BY_ID = {spec.id: spec for spec in ALL_MODELS}


def get_model(model_id: str) -> ModelSpec:
    """Возвращает описание модели или поднимает KeyError."""
    try:
        return _BY_ID[model_id]
    except KeyError:
        raise KeyError(f"Неизвестная модель: {model_id}") from None


def list_models() -> list[ModelSpec]:
    """Все модели: сначала локальные, затем облачные."""
    return list(ALL_MODELS)


def availability(spec: ModelSpec) -> tuple[bool, str | None]:
    """Проверяет, можно ли использовать модель прямо сейчас.

    Возвращает пару (доступна, причина отказа). Причина — текст для человека.
    """
    import os

    if spec.kind == "local":
        missing = [
            name
            for name in LOCAL_REQUIREMENTS.get(spec.provider, ())
            if importlib.util.find_spec(name) is None
        ]
        if missing:
            return False, f"нет пакета: {', '.join(missing)}"
        return True, None
    if spec.provider == "custom":
        # Свой сервер: ключ не обязателен, но адрес нужен.
        if not os.environ.get("MAS_ASR_BASE_URL"):
            return False, "не задан адрес: переменная MAS_ASR_BASE_URL"
        return True, None
    if spec.key_env and not os.environ.get(spec.key_env):
        return False, f"нет ключа: задайте {spec.key_env}"
    return True, None


def model_to_dict(spec: ModelSpec, available: bool, reason: str | None) -> dict:
    """Описание модели для JSON. Секретов не содержит."""
    return {
        "id": spec.id,
        "label": spec.label,
        "kind": spec.kind,
        "provider": spec.provider,
        "description": spec.description,
        "size_mb": spec.size_mb,
        "key_env": spec.key_env,
        "russian": spec.russian,
        "needs_gpu": spec.needs_gpu,
        "notes": spec.notes,
        "available": available,
        "unavailable_reason": reason,
    }
