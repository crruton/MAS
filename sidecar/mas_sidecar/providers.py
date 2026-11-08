"""Провайдеры расшифровки.

Один интерфейс, две реализации: локальная через faster-whisper и облачная
через OpenAI-совместимый API. Выбор делает фабрика по описанию модели.

Правило деградации: провайдер не роняет приложение. Если модель не загружена
или сеть недоступна, поднимается AsrError с понятным текстом, а вызывающий
код решает, что делать.
"""

from __future__ import annotations

import io
import time
import wave
from abc import ABC, abstractmethod

import numpy as np

from .models import ModelSpec
from .types import AsrResult, AsrSegment, Channel, Word


class AsrError(RuntimeError):
    """Ошибка расшифровки с понятным пользователю текстом."""


class AsrProvider(ABC):
    """Общий интерфейс провайдера расшифровки."""

    def __init__(self, spec: ModelSpec) -> None:
        self.spec = spec

    @abstractmethod
    def transcribe(self, samples: np.ndarray, sample_rate: int, channel: Channel) -> AsrResult:
        """Расшифровывает моно-сигнал float32 в диапазоне [-1, 1]."""

    @property
    def model_id(self) -> str:
        return self.spec.id


def _to_wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
    """Собирает WAV в памяти. Нужно для облачных API: они принимают файл."""
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue()


class FasterWhisperProvider(AsrProvider):
    """Локальная расшифровка через faster-whisper.

    Модель загружается один раз и кэшируется на уровне класса: загрузка
    large-v3 занимает секунды и гигабайты памяти, повторять её нельзя.
    """

    _cache: dict[tuple[str, str, str], object] = {}

    def __init__(self, spec: ModelSpec, device: str = "auto", compute_type: str = "auto") -> None:
        super().__init__(spec)
        self.device = device
        self.compute_type = compute_type

    def _load(self):
        from faster_whisper import WhisperModel

        key = (self.spec.id, self.device, self.compute_type)
        if key in self._cache:
            return self._cache[key]

        try:
            model = WhisperModel(
                self.spec.id,
                device=self.device,
                compute_type=self.compute_type,
            )
        except Exception as error:  # noqa: BLE001 — нужен понятный текст любой ошибки
            raise AsrError(
                f"Не удалось загрузить модель {self.spec.id}: {error}. "
                "Проверьте место на диске и доступ к сети для первой загрузки."
            ) from error

        self._cache[key] = model
        return model

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel: Channel) -> AsrResult:
        started = time.monotonic()
        model = self._load()

        if sample_rate != 16000:
            # faster-whisper ожидает 16 кГц. Приводим линейной интерполяцией.
            target = int(len(samples) * 16000 / sample_rate)
            samples = np.interp(
                np.linspace(0, len(samples) - 1, target, dtype=np.float64),
                np.arange(len(samples)),
                samples,
            ).astype(np.float32)

        try:
            segments_iter, info = model.transcribe(
                samples,
                language=None,
                vad_filter=True,
                word_timestamps=True,
            )
            segments: list[AsrSegment] = []
            for item in segments_iter:
                words = [
                    Word(
                        text=word.word.strip(),
                        start=float(word.start),
                        end=float(word.end),
                        probability=float(word.probability) if word.probability is not None else None,
                    )
                    for word in (item.words or [])
                ]
                segments.append(
                    AsrSegment(
                        text=item.text.strip(),
                        start=float(item.start),
                        end=float(item.end),
                        channel=channel,
                        words=words,
                        language=info.language,
                        probability=float(item.avg_logprob) if item.avg_logprob is not None else None,
                    )
                )
        except Exception as error:  # noqa: BLE001
            raise AsrError(f"Ошибка расшифровки моделью {self.spec.id}: {error}") from error

        return AsrResult(
            channel=channel,
            segments=segments,
            language=info.language,
            model_id=self.spec.id,
            elapsed=time.monotonic() - started,
        )


class OpenAICompatibleProvider(AsrProvider):
    """Облачная расшифровка через OpenAI-совместимый эндпоинт.

    Работает с OpenAI, Groq и любым сервером, который повторяет
    POST /audio/transcriptions. Ключ берётся из переменной окружения.
    """

    def __init__(
        self,
        spec: ModelSpec,
        api_key: str | None = None,
        base_url: str | None = None,
        api_model: str | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(spec)
        self.api_key = api_key
        self.base_url = (base_url or spec.base_url or "").rstrip("/")
        self.api_model = api_model or spec.api_model or spec.id
        self.timeout = timeout

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel: Channel) -> AsrResult:
        import httpx

        if not self.api_key:
            raise AsrError(
                f"Нет ключа для модели {self.spec.label}. "
                f"Задайте переменную окружения {self.spec.key_env}."
            )
        if not self.base_url:
            raise AsrError(
                f"Не задан base_url для модели {self.spec.label}. "
                "Укажите адрес сервера в настройках."
            )

        started = time.monotonic()
        wav = _to_wav_bytes(samples, sample_rate)

        try:
            response = httpx.post(
                f"{self.base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                files={"file": ("audio.wav", wav, "audio/wav")},
                data={
                    "model": self.api_model,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "segment",
                },
                timeout=self.timeout,
            )
        except httpx.TimeoutException as error:
            raise AsrError(
                f"Сервер {self.spec.provider} не ответил за {self.timeout:.0f} с. "
                "Проверьте сеть или выберите локальную модель."
            ) from error
        except httpx.HTTPError as error:
            raise AsrError(f"Сеть недоступна для {self.spec.provider}: {error}") from error

        if response.status_code == 401:
            raise AsrError(f"Ключ {self.spec.key_env} отклонён сервером {self.spec.provider}.")
        if response.status_code == 429:
            raise AsrError(f"Превышен лимит запросов {self.spec.provider}. Повторите позже.")
        if response.status_code >= 400:
            raise AsrError(
                f"{self.spec.provider} вернул {response.status_code}: {response.text[:300]}"
            )

        try:
            payload = response.json()
        except ValueError as error:
            raise AsrError(f"{self.spec.provider} вернул не JSON: {response.text[:200]}") from error

        segments: list[AsrSegment] = []
        for item in payload.get("segments") or []:
            segments.append(
                AsrSegment(
                    text=str(item.get("text", "")).strip(),
                    start=float(item.get("start", 0.0)),
                    end=float(item.get("end", 0.0)),
                    channel=channel,
                    language=payload.get("language"),
                )
            )

        # Некоторые серверы не отдают segments, только text.
        if not segments and payload.get("text"):
            segments.append(
                AsrSegment(
                    text=str(payload["text"]).strip(),
                    start=0.0,
                    end=len(samples) / sample_rate,
                    channel=channel,
                    language=payload.get("language"),
                )
            )

        return AsrResult(
            channel=channel,
            segments=segments,
            language=payload.get("language"),
            model_id=self.spec.id,
            elapsed=time.monotonic() - started,
        )


def create_provider(
    spec: ModelSpec,
    api_key: str | None = None,
    base_url: str | None = None,
    api_model: str | None = None,
    device: str = "auto",
    compute_type: str = "auto",
) -> AsrProvider:
    """Создаёт провайдер по описанию модели."""
    if spec.kind == "local":
        return FasterWhisperProvider(spec, device=device, compute_type=compute_type)
    return OpenAICompatibleProvider(
        spec,
        api_key=api_key,
        base_url=base_url,
        api_model=api_model,
    )
