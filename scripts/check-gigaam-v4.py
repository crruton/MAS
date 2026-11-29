"""Живая проверка GigaAM-v4: загрузка ONNX-экспорта и расшифровка WAV.

Запуск:
    set PYTHONIOENCODING=utf-8
    python scripts/check-gigaam-v4.py recordings/test-speech.wav ctc

Скрипт печатает время загрузки, время расшифровки и текст. Он нужен, чтобы
проверить провайдер на настоящей речи, а не только на заглушке в тестах.
"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sidecar"))

from mas_sidecar import gigaam_v4


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        raw = wav.readframes(wav.getnframes())
    if width != 2:
        raise SystemExit(f"Ожидался 16-битный WAV, получено {width * 8} бит")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def main() -> int:
    audio_path = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "recordings" / "test-speech.wav")
    variant = sys.argv[2] if len(sys.argv) > 2 else "ctc"
    samples, rate = read_wav(audio_path)
    print(f"Файл: {audio_path.name}, {samples.size / rate:.2f} с, {rate} Гц")

    started = time.monotonic()
    model = gigaam_v4.load_model(variant, threads=4)
    print(f"Загрузка: {time.monotonic() - started:.1f} с")

    started = time.monotonic()
    segments = model.segments(samples, rate)
    elapsed = time.monotonic() - started
    print(f"Расшифровка: {elapsed:.1f} с, сегментов {len(segments)}")
    for start, end, text in segments:
        print(f"  [{start:.2f} - {end:.2f}] {text}")
    return 0 if segments else 1


if __name__ == "__main__":
    raise SystemExit(main())
