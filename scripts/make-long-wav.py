"""Собрать длинный WAV из короткого: повторы с паузами.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/make-long-wav.py recordings/test-speech.wav recordings/test-speech-long.wav 6

Зачем: проверка расшифровки на записи длиннее 31 с. Повтор одной фразы с
паузами даёт предсказуемую длину и предсказуемый текст, поэтому результат
легко сверить.
"""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

SILENCE_SECONDS = 1.0


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        raw = wav.readframes(wav.getnframes())
    if width != 2:
        raise SystemExit(f"Ожидался 16-битный WAV, получено {width * 8} бит")
    data = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1).astype(np.int16)
    return data, rate


def write_wav(path: Path, data: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(data.astype("<i2").tobytes())


def main(argv: list[str]) -> int:
    source = Path(argv[0] if argv else "recordings/test-speech.wav")
    target = Path(argv[1] if len(argv) > 1 else "recordings/test-speech-long.wav")
    repeats = int(argv[2]) if len(argv) > 2 else 6

    data, rate = read_wav(source)
    gap = np.zeros(int(rate * SILENCE_SECONDS), dtype=np.int16)
    parts: list[np.ndarray] = []
    for index in range(repeats):
        if index:
            parts.append(gap)
        parts.append(data)
    long_data = np.concatenate(parts)

    target.parent.mkdir(parents=True, exist_ok=True)
    write_wav(target, long_data, rate)

    seconds = long_data.size / rate
    print(f"Записан {target}: {seconds:.1f} с, {repeats} повторов, {rate} Гц")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
