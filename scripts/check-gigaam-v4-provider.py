"""Проверка провайдера GigaAM-v4 через реестр моделей.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/check-gigaam-v4-provider.py recordings/test-speech.wav gigaam-v4-e2e-ctc

Скрипт проверяет не движок, а путь приложения: реестр моделей, фабрику
провайдеров и приведение сегментов к AsrResult.
"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sidecar"))

from mas_sidecar.models import get_model
from mas_sidecar.providers import create_provider


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        raw = wav.readframes(wav.getnframes())
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def main() -> int:
    audio_path = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "recordings" / "test-speech.wav")
    model_id = sys.argv[2] if len(sys.argv) > 2 else "gigaam-v4-e2e-ctc"
    samples, rate = read_wav(audio_path)
    print(f"Файл: {audio_path.name}, {samples.size / rate:.2f} с, {rate} Гц")

    provider = create_provider(get_model(model_id), threads=4)
    started = time.monotonic()
    result = provider.transcribe(samples, rate, "mic")
    elapsed = time.monotonic() - started

    print(f"Модель: {result.model_id}, язык {result.language}")
    print(f"Расшифровка: {elapsed:.1f} с, сегментов {len(result.segments)}")
    for segment in result.segments:
        print(f"  [{segment.start:.2f} - {segment.end:.2f}] {segment.channel}: {segment.text}")
    return 0 if result.segments else 1


if __name__ == "__main__":
    raise SystemExit(main())
