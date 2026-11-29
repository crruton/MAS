"""Тесты движка GigaAM-v4: признаки, декодирование, сегментация, кэш.

Тесты не скачивают веса: модель подменяется заглушкой, а проверяются
функции, которые не требуют ONNX-сессий.
"""

from __future__ import annotations

import numpy as np
import pytest

from mas_sidecar import gigaam_v4


def test_resample_changes_length_and_keeps_signal():
    """48 кГц приводится к 16 кГц, форма сигнала сохраняется."""
    source = np.sin(np.linspace(0, 2 * np.pi * 10, 4800)).astype(np.float32)
    result = gigaam_v4._resample(source, 48000)

    assert result.size == 1600
    assert result.dtype == np.float32
    assert np.max(np.abs(result)) > 0.9


def test_resample_keeps_16k_untouched():
    """Звук 16 кГц не пересчитывается."""
    source = np.zeros(1600, dtype=np.float32)
    assert gigaam_v4._resample(source, 16000) is source


def test_unknown_variant_is_rejected():
    """Неизвестный вариант — понятная ошибка, а не падение ONNX."""
    with pytest.raises(gigaam_v4.GigaAMV4Error):
        gigaam_v4.GigaAMV4Model("streaming", threads=1)


def test_ctc_decoding_skips_unknown_labels():
    """Неизвестная метка пропускается, а не роняет расшифровку."""
    model = gigaam_v4.GigaAMV4Model("ctc", threads=1)
    model._blank = 0
    model._tokens = {1: "при", 2: "вет"}

    class FakeAsr:
        def run(self, _outputs, _inputs):
            # 1, 1, 0, 2, 99 — повтор схлопывается, blank и 99 отбрасываются.
            log_probs = np.zeros((1, 5, 100), dtype=np.float32)
            for step, label in enumerate((1, 1, 0, 2, 99)):
                log_probs[0, step, label] = 1.0
            return log_probs, np.array([5], dtype=np.int64)

    class FakeFrontend:
        def run(self, _outputs, inputs):
            size = inputs["waveforms"].shape[1]
            return np.zeros((1, 1, size), dtype=np.float32), np.array([size], dtype=np.int64)

    model._frontend = FakeFrontend()
    model._asr = FakeAsr()

    assert model.recognize(np.zeros(1600, dtype=np.float32)) == "привет"


def test_short_audio_returns_empty_text():
    """Кусок короче 20 мс не идёт в модель."""
    model = gigaam_v4.GigaAMV4Model("ctc", threads=1)
    assert model.recognize(np.zeros(10, dtype=np.float32)) == ""


def test_segments_without_vad_uses_20s_windows():
    """Без VAD звук делится на окна по 20 с."""
    model = gigaam_v4.GigaAMV4Model("ctc", threads=1)
    model._vad = None
    seen: list[int] = []

    def fake_recognize(clip):
        seen.append(clip.size)
        return f"кусок {len(seen)}"

    model.recognize = fake_recognize
    audio = np.zeros(45 * gigaam_v4.SAMPLE_RATE, dtype=np.float32)

    result = model.segments(audio, gigaam_v4.SAMPLE_RATE)

    assert seen == [20 * gigaam_v4.SAMPLE_RATE, 20 * gigaam_v4.SAMPLE_RATE, 5 * gigaam_v4.SAMPLE_RATE]
    assert [text for _start, _end, text in result] == ["кусок 1", "кусок 2", "кусок 3"]
    assert result[0][0] == 0.0
    assert result[-1][1] == pytest.approx(45.0)


def test_segments_drop_empty_text():
    """Пустой текст не попадает в сегменты."""
    model = gigaam_v4.GigaAMV4Model("ctc", threads=1)
    model._vad = None
    model.recognize = lambda clip: "   "

    assert model.segments(np.zeros(25 * gigaam_v4.SAMPLE_RATE, dtype=np.float32), 16000) == []


def test_load_model_is_cached(monkeypatch):
    """Повторная загрузка берёт модель из кэша."""
    gigaam_v4._CACHE.clear()
    builds: list[str] = []

    def fake_load(self):
        builds.append(self.variant)
        self._loaded = True

    monkeypatch.setattr(gigaam_v4.GigaAMV4Model, "load", fake_load)

    first = gigaam_v4.load_model("ctc", threads=2)
    second = gigaam_v4.load_model("ctc", threads=2)

    assert first is second
    assert builds == ["ctc"]
    assert first.load_seconds >= 0.0
    gigaam_v4._CACHE.clear()


def test_load_model_wraps_errors(monkeypatch):
    """Ошибка загрузки превращается в GigaAMV4Error с понятным текстом."""
    gigaam_v4._CACHE.clear()

    def broken_load(self):
        raise RuntimeError("нет сети")

    monkeypatch.setattr(gigaam_v4.GigaAMV4Model, "load", broken_load)

    with pytest.raises(gigaam_v4.GigaAMV4Error, match="нет сети"):
        gigaam_v4.load_model("ctc", threads=1)
    assert gigaam_v4._CACHE == {}


def test_providers_cpu_only_build():
    """CPU-сборка onnxruntime даёт только CPU-провайдер."""
    assert gigaam_v4._providers(["AzureExecutionProvider", "CPUExecutionProvider"]) == [
        "CPUExecutionProvider"
    ]


def test_providers_prefer_gpu():
    """GPU-провайдер ставится первым, CPU остаётся запасным."""
    assert gigaam_v4._providers(["DmlExecutionProvider", "CPUExecutionProvider"]) == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert gigaam_v4._providers(["CUDAExecutionProvider", "CPUExecutionProvider"]) == [
        "CUDAExecutionProvider",
        "CPUExecutionProvider",
    ]


def test_providers_cuda_before_dml():
    """Если собраны оба GPU-провайдера, CUDA идёт первой."""
    assert gigaam_v4._providers(
        ["DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
    ) == ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"]
