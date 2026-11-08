"""Проверка расшифровки без Electron.

Зачем: полный прогон через окно занимает минуту и требует звука в колонках.
Этот скрипт берёт готовый WAV и прогоняет его через провайдер напрямую.

Запуск:
    python scripts/check-asr.py recordings/test-speech.wav --model tiny
    python scripts/check-asr.py recordings/test-speech.wav --model small
"""

from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

import numpy as np

# Пакет лежит в sidecar/, скрипт — в scripts/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sidecar"))

from mas_sidecar.models import get_model  # noqa: E402
from mas_sidecar.providers import AsrError, create_provider  # noqa: E402


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        rate = wav.getframerate()
        width = wav.getsampwidth()
        frames = wav.readframes(wav.getnframes())

    if width != 2:
        raise SystemExit(f"Ожидался 16-битный WAV, получено {width * 8} бит")

    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка расшифровки на готовом WAV")
    parser.add_argument("wav", type=Path, help="путь к WAV-файлу")
    parser.add_argument("--model", default="tiny", help="id модели из реестра")
    parser.add_argument("--channel", default="mic", choices=["mic", "system"])
    args = parser.parse_args()

    if not args.wav.exists():
        print(f"Файл не найден: {args.wav}")
        return 1

    samples, rate = read_wav(args.wav)
    print(f"Файл: {args.wav.name}, {len(samples) / rate:.2f} с, {rate} Гц")

    spec = get_model(args.model)
    print(f"Модель: {spec.label} ({spec.kind})")

    provider = create_provider(spec)
    try:
        result = provider.transcribe(samples, rate, args.channel)
    except AsrError as error:
        print(f"ОШИБКА: {error}")
        return 1

    print(f"Язык: {result.language}, время: {result.elapsed:.2f} с")
    print(f"Сегментов: {len(result.segments)}")
    print()

    if not result.segments:
        print("Речь не распознана. Проверьте, что в файле есть речь, а не тон.")
        return 1

    for segment in result.segments:
        print(f"[{segment.start:6.2f} - {segment.end:6.2f}] {segment.text}")

    print()
    print("Полный текст:")
    print(result.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
