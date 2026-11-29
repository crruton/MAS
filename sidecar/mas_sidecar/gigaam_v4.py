"""GigaAM-v4 в ONNX Runtime без PyTorch.

Модель вышла в ноябре 2026. Она точнее GigaAM-v3 на русском языке и понимает
английский. Официальный пакет ``onnx-asr`` 0.12.0 v4 не поддерживает. Поэтому
модуль читает готовый ONNX-экспорт ``ai-babai/gigaam-v4-onnx`` напрямую через
ONNX Runtime.

Два варианта:

- ``ctc`` — быстрый CTC с готовой пунктуацией и регистром;
- ``rnnt`` — RNN-T с двумя головами, форматированным и сырым текстом.

Файлы скачиваются с Hugging Face при первом запуске и кэшируются. Версия
экспорта закреплена тегом, чтобы обновление не меняло поведение незаметно.
"""

from __future__ import annotations

import logging
import os
import time
from itertools import groupby
from pathlib import Path

import numpy as np

_log = logging.getLogger(__name__)

# Репозиторий и тег ONNX-экспорта. Менять вместе с ADR 0028.
REPO_ID = "ai-babai/gigaam-v4-onnx"
REVISION = "v0.3.1"
SAMPLE_RATE = 16000
# Модель принимает от 20 мс до 30 с звука за один вызов.
MIN_SAMPLES = 320
MAX_SAMPLES = 30 * SAMPLE_RATE

_CTC_FILES = (
    "ctc-e2e/preprocessor.onnx",
    "ctc-e2e/model.int8.onnx",
    "ctc-e2e/tokens.txt",
)
_RNNT_FILES = (
    "rnnt/manifest.json",
    "rnnt/v4_rnnt_mel.npz",
    "rnnt/v4_rnnt_e2e_tokenizer.model",
    "rnnt/v4_rnnt_raw_tokenizer.model",
    "rnnt/v4_rnnt_encoder.int8.onnx",
    "rnnt/v4_rnnt_advance.onnx",
)

# Кэш общий для всех провайдеров: модель не зависит от записи.
_CACHE: dict[tuple[str, int], GigaAMV4Model] = {}


class GigaAMV4Error(RuntimeError):
    """Ошибка загрузки или расшифровки GigaAM-v4."""


def _download(filename: str) -> Path:
    # Xet-загрузчик huggingface_hub 2.4.0 зависает на этом репозитории: файл
    # 242 МБ не качается, в кэше остаётся blob 0 байт. Обычный HTTP качает
    # тот же файл за 20 с. Поэтому xet отключён до отдельной проверки.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as error:  # pragma: no cover — зависимость ставится с onnx-asr[hub]
        raise GigaAMV4Error(
            "Нет пакета huggingface_hub. Установите зависимости sidecar: "
            "pip install -r sidecar/requirements.txt"
        ) from error

    try:
        return Path(hf_hub_download(REPO_ID, filename, revision=REVISION))
    except Exception as error:
        raise GigaAMV4Error(
            f"Не удалось скачать файл {filename} модели GigaAM-v4: {error}. "
            "Проверьте сеть и место на диске."
        ) from error


def _providers(available: list[str]) -> list[str]:
    """Выбирает провайдеры ONNX по тому, что собрано в пакете.

    CPU-сборка `onnxruntime` знает только CPU. Сборки с DirectML и CUDA
    добавляют свои провайдеры. Жёсткий CPU отключал бы ускорение, поэтому
    GPU-провайдер ставится первым, а CPU остаётся запасным.
    """
    providers = [
        name
        for name in ("CUDAExecutionProvider", "DmlExecutionProvider")
        if name in available
    ]
    providers.append("CPUExecutionProvider")
    return providers


def _session(path: Path, threads: int):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    # Поток не должен крутиться в ожидании: рядом работают Docker и WSL.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(
        str(path),
        sess_options=options,
        providers=_providers(ort.get_available_providers()),
    )


def _resample(samples: np.ndarray, source_rate: int) -> np.ndarray:
    """Приводит звук к 16 кГц линейной интерполяцией.

    Так же поступает потоковый режим MAS. Для речи этого достаточно, а модель
    всё равно считает мел-признаки заново.
    """
    samples = samples.astype(np.float32, copy=False)
    if source_rate == SAMPLE_RATE or samples.size == 0:
        return samples
    target = max(1, round(samples.size * SAMPLE_RATE / source_rate))
    source_positions = np.arange(samples.size, dtype=np.float64)
    target_positions = np.linspace(0.0, samples.size - 1, target, dtype=np.float64)
    return np.interp(target_positions, source_positions, samples).astype(np.float32)


class GigaAMV4Model:
    """Загруженная модель v4: признаки, сессии ONNX и декодирование."""

    def __init__(self, variant: str, threads: int) -> None:
        if variant not in ("ctc", "rnnt"):
            raise GigaAMV4Error(f"Неизвестный вариант GigaAM-v4: {variant}")
        self.variant = variant
        self.threads = threads
        self._vad = None
        self._loaded = False
        # Заполняется в load_model: сколько секунд заняла загрузка весов.
        self.load_seconds = 0.0

    # --- Загрузка ---

    def load(self) -> None:
        if self._loaded:
            return
        if self.variant == "ctc":
            self._load_ctc()
        else:
            self._load_rnnt()
        self._vad = self._load_vad()
        self._loaded = True

    def _load_ctc(self) -> None:
        paths = {name: _download(name) for name in _CTC_FILES}
        self._frontend = _session(paths["ctc-e2e/preprocessor.onnx"], self.threads)
        self._asr = _session(paths["ctc-e2e/model.int8.onnx"], self.threads)
        metadata = self._asr.get_modelmeta().custom_metadata_map
        self._blank = int(metadata.get("blank_id", 145))
        self._tokens: dict[int, str] = {}
        for line in paths["ctc-e2e/tokens.txt"].read_text(encoding="utf-8").splitlines():
            token, index = line.rsplit(" ", 1)
            self._tokens[int(index)] = token.replace("\u2581", " ")

    def _load_rnnt(self) -> None:
        import json

        paths = {name: _download(name) for name in _RNNT_FILES}
        manifest = json.loads(paths["rnnt/manifest.json"].read_text(encoding="utf-8"))
        self._heads = tuple(manifest["head_order"])
        self._preprocessor = manifest["preprocessor"]
        with np.load(paths["rnnt/v4_rnnt_mel.npz"]) as mel:
            self._window = mel["window"]
            self._filterbank = mel["filterbank"]
        try:
            import sentencepiece as spm
        except ImportError as error:
            raise GigaAMV4Error(
                "Для GigaAM-v4 RNNT нужен пакет sentencepiece. "
                "Установите зависимости sidecar: pip install -r sidecar/requirements.txt"
            ) from error
        self._tokenizers = {
            head: spm.SentencePieceProcessor(
                model_file=str(paths[f"rnnt/v4_rnnt_{head}_tokenizer.model"])
            )
            for head in self._heads
        }
        self._encoder = _session(paths["rnnt/v4_rnnt_encoder.int8.onnx"], self.threads)
        self._advance = _session(paths["rnnt/v4_rnnt_advance.onnx"], self.threads)
        self._encoder_inputs = [node.name for node in self._encoder.get_inputs()]
        if len(self._encoder_inputs) != 2:
            raise GigaAMV4Error(
                "ONNX-экспорт GigaAM-v4 RNNT неожиданный: энкодер должен "
                "принимать признаки и длины."
            )

    def _load_vad(self):
        """Silero VAD из onnx-asr. Без него работают окна по 20 с."""
        try:
            import onnx_asr
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = self.threads
            options.inter_op_num_threads = 1
            return onnx_asr.load_vad("silero", sess_options=options)
        except Exception:  # noqa: BLE001 — VAD не должен ронять расшифровку
            return None

    # --- Расшифровка ---

    def recognize(self, samples: np.ndarray) -> str:
        """Один отрезок 16 кГц длиной до 30 с. Возвращает текст."""
        if samples.size < MIN_SAMPLES:
            return ""
        samples = samples[:MAX_SAMPLES]
        if self.variant == "ctc":
            return self._recognize_ctc(samples)
        return self._recognize_rnnt(samples)

    def _recognize_ctc(self, samples: np.ndarray) -> str:
        features, lengths = self._frontend.run(
            None,
            {
                "waveforms": samples[None, :],
                "waveform_lengths": np.array([samples.size], dtype=np.int64),
            },
        )
        log_probs, encoded_lengths = self._asr.run(
            None,
            {"features": features, "feature_lengths": lengths},
        )
        labels = log_probs[0, : int(encoded_lengths[0])].argmax(axis=-1)
        # Неизвестная метка не должна ронять расшифровку: пропускаем её.
        return "".join(
            self._tokens.get(int(label), "")
            for label, _ in groupby(labels)
            if int(label) != self._blank
        )

    def _recognize_rnnt(self, samples: np.ndarray) -> str:
        window = int(self._preprocessor["win_length"])
        hop = int(self._preprocessor["hop_length"])
        n_fft = int(self._preprocessor["n_fft"])
        frames = np.lib.stride_tricks.sliding_window_view(samples, window)[::hop]
        spectrum = np.fft.rfft(frames * self._window, n=n_fft)
        power = spectrum.real**2 + spectrum.imag**2
        mel = np.log(np.clip(power @ self._filterbank, 1e-9, 1e9))
        features = mel.T[None, :, :]
        sizes = np.array([features.shape[-1]], dtype=np.int64)

        lengths, projected = self._encoder.run(
            None,
            dict(zip(self._encoder_inputs, (features, sizes), strict=True)),
        )
        (tokens,) = self._advance.run(
            None,
            {"projected": projected, "lengths": lengths},
        )
        rows = tokens.transpose(1, 2, 0)[:, 0, :]
        texts = {
            head: self._tokenizers[head].decode(row[row >= 0].tolist())
            for head, row in zip(self._heads, rows, strict=True)
        }
        # Форматированный текст с пунктуацией. Сырой нужен только для отладки.
        return texts.get("e2e") or texts.get("raw") or ""

    def segments(self, samples: np.ndarray, sample_rate: int) -> list[tuple[float, float, str]]:
        """Режет длинный звук по тишине и расшифровывает куски по 20 с."""
        audio = _resample(samples, sample_rate)
        spans = self._speech_spans(audio)
        result: list[tuple[float, float, str]] = []
        for start, end in spans:
            clip = audio[start:end]
            if clip.size < MIN_SAMPLES:
                continue
            text = self.recognize(clip).strip()
            if not text:
                continue
            result.append((start / SAMPLE_RATE, end / SAMPLE_RATE, text))
        return result

    def _speech_spans(self, audio: np.ndarray) -> list[tuple[int, int]]:
        if audio.size == 0:
            return []
        if self._vad is not None and audio.size >= MIN_SAMPLES:
            try:
                spans = next(
                    self._vad.segment_batch(
                        audio[None, :],
                        np.array([audio.size], dtype=np.int64),
                        SAMPLE_RATE,
                        max_speech_duration_s=20.0,
                        min_silence_duration_ms=300,
                        speech_pad_ms=200,
                    )
                )
                spans = [(int(start), int(end)) for start, end in spans if end > start]
                if spans:
                    return spans
            except Exception as error:  # noqa: BLE001 — VAD не должен ронять расшифровку
                _log.warning("VAD не сработал, окна по 20 с: %s", error)
        window = 20 * SAMPLE_RATE
        return [
            (offset, min(offset + window, audio.size))
            for offset in range(0, audio.size, window)
        ]


def load_model(variant: str, threads: int) -> GigaAMV4Model:
    """Возвращает загруженную модель из кэша или создаёт новую."""
    key = (variant, threads)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached

    started = time.monotonic()
    model = GigaAMV4Model(variant, threads)
    try:
        model.load()
    except GigaAMV4Error:
        raise
    except Exception as error:
        raise GigaAMV4Error(f"Не удалось загрузить GigaAM-v4 ({variant}): {error}") from error
    model.load_seconds = time.monotonic() - started
    _CACHE[key] = model
    return model


def release_model(variant: str, threads: int) -> None:
    """Убирает модель из кэша. Память освобождает сборщик мусора."""
    _CACHE.pop((variant, threads), None)
