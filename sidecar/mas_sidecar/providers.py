"""Провайдеры расшифровки.

Один интерфейс, четыре реализации: GigaAM-v4 и GigaAM-v3 в ONNX Runtime,
faster-whisper и облачный OpenAI-совместимый API. Выбор делает фабрика по
описанию модели.

Правило деградации: провайдер не роняет приложение. Если модель не загружена
или сеть недоступна, поднимается AsrError с понятным текстом, а вызывающий
код решает, что делать.

Правило ресурсов: локальные модели работают на CPU с ограниченным числом
потоков. После задания сервер вызывает ``release``. Это освобождает память,
чтобы расшифровка не вытесняла Docker и WSL.
"""

from __future__ import annotations

import gc
import io
import math
import os
import time
import wave
from abc import ABC, abstractmethod

import numpy as np

from . import gigaam_v4
from .models import ModelSpec
from .types import AsrResult, AsrSegment, Channel, Word


def total_ram_gb() -> float | None:
    """Физическая память в гигабайтах. None, если определить нельзя."""
    try:
        if os.name == "nt":
            import ctypes

            value = ctypes.c_ulonglong(0)
            # Функция возвращает размер в килобайтах.
            ok = ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(value))
            if not ok:
                return None
            return value.value / (1024 * 1024)
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return pages * page_size / (1024 ** 3)
    except Exception:  # noqa: BLE001 — ограничение не критично для работы
        return None


def cpu_threads() -> int:
    """Число потоков CPU для локальных моделей.

    На машине с 8 ГБ и меньше — два потока: четыре забирают время у Docker и
    WSL. На большей памяти — до четырёх. Переменная ``MAS_ASR_THREADS``
    задаёт точное значение.
    """
    raw = os.environ.get("MAS_ASR_THREADS")
    if raw:
        try:
            return max(1, min(32, int(raw)))
        except ValueError:
            pass
    cpus = os.cpu_count() or 1
    limit = 4
    ram = total_ram_gb()
    if ram is not None and ram <= 8.0:
        limit = 2
    return max(1, min(limit, cpus))


def whisper_device() -> str:
    """Устройство для faster-whisper. По умолчанию CPU."""
    return os.environ.get("MAS_ASR_DEVICE", "cpu")


def whisper_compute_type() -> str:
    """Тип вычислений для faster-whisper. По умолчанию int8."""
    return os.environ.get("MAS_ASR_COMPUTE_TYPE", "int8")


class AsrError(RuntimeError):
    """Ошибка расшифровки с понятным пользователю текстом."""


class AsrProvider(ABC):
    """Общий интерфейс провайдера расшифровки."""

    def __init__(self, spec: ModelSpec) -> None:
        self.spec = spec

    @abstractmethod
    def transcribe(self, samples: np.ndarray, sample_rate: int, channel: Channel) -> AsrResult:
        """Расшифровывает моно-сигнал float32 в диапазоне [-1, 1]."""

    def release(self) -> None:
        """Освобождает память модели. Базовая реализация ничего не делает."""

    def warmup(self) -> None:
        """Загружает веса модели без расшифровки.

        Нужно для прогрева при старте: создание провайдера не читает веса.
        Базовая реализация ничего не делает: облачным моделям грузить нечего.
        """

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

    Модель кэшируется на уровне класса: повторная загрузка стоит секунды.
    По умолчанию используется CPU и int8. Это медленнее GPU, но не отнимает
    память у видеокарты и лучше уживается с Docker.
    """

    _cache: dict[tuple[str, str, str], object] = {}

    def __init__(self, spec: ModelSpec, device: str | None = None, compute_type: str | None = None) -> None:
        super().__init__(spec)
        self.device = device or whisper_device()
        self.compute_type = compute_type or whisper_compute_type()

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
                cpu_threads=cpu_threads(),
                num_workers=1,
            )
        except Exception as error:  # noqa: BLE001 — нужен понятный текст любой ошибки
            raise AsrError(
                f"Не удалось загрузить модель {self.spec.id}: {error}. "
                "Проверьте место на диске и доступ к сети для первой загрузки."
            ) from error

        self._cache[key] = model
        return model

    def release(self) -> None:
        """Убирает модель из кэша, чтобы освободить память после задания."""
        self._cache.pop((self.spec.id, self.device, self.compute_type), None)
        gc.collect()

    def warmup(self) -> None:
        """Загружает веса Whisper заранее."""
        self._load()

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


class GigaAMOnnxProvider(AsrProvider):
    """Локальная русская расшифровка через GigaAM-v3 в ONNX Runtime.

    Модель int8 занимает около 226 МБ и не требует PyTorch. Это главный
    провайдер для русского языка. Он точнее Whisper small на русской речи и
    расходует меньше памяти.

    Длинная запись режется по тишине через Silero VAD. Если VAD не
    загрузился, провайдер делит звук на окна по 25 с. Слово с таймингом
    модель не отдаёт, поэтому ``words`` остаётся пустым.
    """

    _cache: dict[tuple[str, int], tuple[object, object | None]] = {}
    MAX_WINDOW_S = 20.0

    def __init__(self, spec: ModelSpec, threads: int | None = None) -> None:
        super().__init__(spec)
        self.threads = threads or cpu_threads()
        self._model: object | None = None
        self._vad: object | None = None

    @property
    def _onnx_name(self) -> str:
        return str(self.spec.extra.get("onnx_model") or self.spec.id)

    def _load(self) -> None:
        import onnx_asr
        import onnxruntime

        key = (self._onnx_name, self.threads)
        cached = self._cache.get(key)
        if cached is not None:
            self._model, self._vad = cached
            return

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1

        try:
            model = onnx_asr.load_model(
                self._onnx_name,
                quantization=str(self.spec.extra.get("quantization") or "int8"),
                sess_options=options,
            )
        except Exception as error:  # noqa: BLE001 — нужен понятный текст любой ошибки
            raise AsrError(
                f"Не удалось загрузить модель {self.spec.label}: {error}. "
                "Проверьте место на диске и доступ к сети для первой загрузки."
            ) from error

        try:
            # VAD не квантуем: int8-файл отсутствует в репозитории Silero.
            vad = onnx_asr.load_vad("silero", sess_options=options)
        except Exception:  # noqa: BLE001 — без VAD работает разбиение на окна
            vad = None

        self._cache[key] = (model, vad)
        self._model, self._vad = model, vad

    def warmup(self) -> None:
        """Загружает веса GigaAM и VAD заранее."""
        self._load()

    def _recognize(
        self,
        samples: np.ndarray,
        sample_rate: int,
    ) -> list[tuple[float, float, str, float | None]]:
        """Возвращает список (начало, конец, текст, уверенность)."""
        if self._vad is not None:
            try:
                segmenter = self._model.with_vad(  # type: ignore[attr-defined]
                    self._vad,
                    max_speech_duration_s=self.MAX_WINDOW_S,
                    min_silence_duration_ms=300,
                    speech_pad_ms=200,
                    # Один сегмент за раз: память не умножается на размер батча.
                    batch_size=1,
                ).with_timestamps()
                raw = list(segmenter.recognize(samples, sample_rate=sample_rate))
                return [
                    (
                        float(item.start),
                        float(item.end),
                        str(item.text),
                        _mean_probability(getattr(item, "logprobs", None)),
                    )
                    for item in raw
                ]
            except Exception:  # noqa: BLE001 — VAD не должен ронять расшифровку
                pass
        return self._recognize_windows(samples, sample_rate)

    def _recognize_windows(
        self,
        samples: np.ndarray,
        sample_rate: int,
    ) -> list[tuple[float, float, str, float | None]]:
        window = max(1, int(self.MAX_WINDOW_S * sample_rate))
        results: list[tuple[float, float, str, float | None]] = []
        for offset in range(0, len(samples), window):
            chunk = samples[offset : offset + window]
            if chunk.size == 0:
                continue
            text = self._model.recognize(chunk, sample_rate=sample_rate)  # type: ignore[attr-defined]
            results.append(
                (
                    offset / sample_rate,
                    (offset + chunk.size) / sample_rate,
                    str(text),
                    None,
                )
            )
        return results

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel: Channel) -> AsrResult:
        started = time.monotonic()
        self._load()

        try:
            raw = self._recognize(samples, sample_rate)
        except AsrError:
            raise
        except Exception as error:  # noqa: BLE001
            raise AsrError(f"Ошибка расшифровки моделью {self.spec.label}: {error}") from error

        segments = [
            AsrSegment(
                text=text.strip(),
                start=start,
                end=end,
                channel=channel,
                language="ru",
                probability=probability,
            )
            for start, end, text, probability in raw
            if text.strip()
        ]

        return AsrResult(
            channel=channel,
            segments=segments,
            language="ru",
            model_id=self.spec.id,
            elapsed=time.monotonic() - started,
        )

    def release(self) -> None:
        """Убирает модель из кэша и освобождает память ONNX Runtime."""
        self._cache.pop((self._onnx_name, self.threads), None)
        self._model = None
        self._vad = None
        gc.collect()


class GigaAMV4Provider(AsrProvider):
    """Локальная русская расшифровка через GigaAM-v4 в ONNX Runtime.

    Модель v4 вышла в ноябре 2026. Она точнее v3 и понимает английский.
    Пакет ``onnx-asr`` v4 не поддерживает, поэтому провайдер читает готовый
    ONNX-экспорт ``ai-babai/gigaam-v4-onnx`` напрямую. PyTorch не нужен.

    Два варианта в ``ModelSpec.extra["variant"]``: ``ctc`` (быстрый, с
    пунктуацией) и ``rnnt`` (точнее, с двумя головами). Длинная запись
    режется по тишине через Silero VAD. Если VAD не загрузился, звук делится
    на окна по 20 с.
    """

    def __init__(self, spec: ModelSpec, threads: int | None = None) -> None:
        super().__init__(spec)
        self.threads = threads or cpu_threads()
        self._model: gigaam_v4.GigaAMV4Model | None = None

    @property
    def _variant(self) -> str:
        return str(self.spec.extra.get("variant") or "ctc")

    def _load(self) -> None:
        try:
            self._model = gigaam_v4.load_model(self._variant, self.threads)
        except gigaam_v4.GigaAMV4Error as error:
            raise AsrError(
                f"Не удалось загрузить модель {self.spec.label}: {error}. "
                "Проверьте место на диске и доступ к сети для первой загрузки."
            ) from error

    def warmup(self) -> None:
        """Загружает веса GigaAM-v4 и VAD заранее."""
        self._load()

    def transcribe(self, samples: np.ndarray, sample_rate: int, channel: Channel) -> AsrResult:
        started = time.monotonic()
        self._load()
        assert self._model is not None

        try:
            raw = self._model.segments(samples, sample_rate)
        except gigaam_v4.GigaAMV4Error as error:
            raise AsrError(f"Ошибка расшифровки моделью {self.spec.label}: {error}") from error
        except Exception as error:  # noqa: BLE001
            raise AsrError(f"Ошибка расшифровки моделью {self.spec.label}: {error}") from error

        segments = [
            AsrSegment(
                text=text.strip(),
                start=start,
                end=end,
                channel=channel,
                language="ru",
            )
            for start, end, text in raw
            if text.strip()
        ]

        return AsrResult(
            channel=channel,
            segments=segments,
            language="ru",
            model_id=self.spec.id,
            elapsed=time.monotonic() - started,
        )

    def release(self) -> None:
        """Убирает модель из кэша и освобождает память ONNX Runtime."""
        gigaam_v4.release_model(self._variant, self.threads)
        self._model = None
        gc.collect()


def _mean_probability(logprobs: object) -> float | None:
    """Средняя вероятность по логпробам токенов. None, если их нет."""
    if not isinstance(logprobs, (list, tuple)) or not logprobs:
        return None
    values = [float(value) for value in logprobs if isinstance(value, (int, float))]
    if not values:
        return None
    return math.exp(sum(values) / len(values))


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
    device: str | None = None,
    compute_type: str | None = None,
    threads: int | None = None,
) -> AsrProvider:
    """Создаёт провайдер по описанию модели."""
    if spec.kind == "local":
        if spec.provider == "gigaam-onnx":
            return GigaAMOnnxProvider(spec, threads=threads)
        if spec.provider == "gigaam-v4-onnx":
            return GigaAMV4Provider(spec, threads=threads)
        return FasterWhisperProvider(spec, device=device, compute_type=compute_type)
    return OpenAICompatibleProvider(
        spec,
        api_key=api_key,
        base_url=base_url,
        api_model=api_model,
    )
