"""Проверка живого текста на настоящей модели.

Запускает sidecar в процессе, создаёт запись, отправляет реальную речь
порциями и вызывает /peek после каждой порции. Печатает, что видит
пользователь во время записи.

Запуск: python scripts/check-live.py
Требует: recordings/test-speech.wav и установленный faster-whisper.
"""

from __future__ import annotations

import io
import os
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sidecar"))

os.environ.setdefault("MAS_DATA_DIR", str(ROOT / "data-live-check"))

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from mas_sidecar.server import SAMPLE_RATE, create_app  # noqa: E402

WAV = ROOT / "recordings" / "test-speech.wav"
MODEL = os.environ.get("MAS_LIVE_MODEL", "tiny")
# Порция звука между запросами живого текста. В приложении это 5 с.
STEP_SECONDS = 5


def load_wav(path: Path) -> np.ndarray:
    """Читает WAV и приводит к 48 кГц моно float32."""
    with wave.open(str(path), "rb") as source:
        rate = source.getframerate()
        channels = source.getnchannels()
        width = source.getsampwidth()
        frames = source.readframes(source.getnframes())

    if width != 2:
        raise SystemExit(f"Ожидался 16-битный WAV, получено {width * 8} бит")

    data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)

    if rate != SAMPLE_RATE:
        target = int(len(data) * SAMPLE_RATE / rate)
        data = np.interp(
            np.linspace(0, len(data) - 1, target, dtype=np.float64),
            np.arange(len(data)),
            data,
        ).astype(np.float32)

    return data


def main() -> int:
    if not WAV.exists():
        print(f"Нет файла {WAV}. Сначала: scripts/make-speech.ps1")
        return 1

    audio = load_wav(WAV)
    total = len(audio) / SAMPLE_RATE
    print(f"Аудио: {WAV.name}, {total:.1f} с, модель {MODEL}")

    app = create_app(ROOT / "data-live-check")
    with TestClient(app) as client:
        created = client.post(
            "/recordings", json={"title": "живой текст", "model_id": MODEL}
        ).json()
        recording_id = created["id"]
        print(f"Запись: {recording_id}")

        step = STEP_SECONDS * SAMPLE_RATE
        offset = 0
        seen = 0
        while offset < len(audio):
            piece = audio[offset : offset + step]
            pcm = (np.clip(piece, -1.0, 1.0) * 32767).astype(np.int16)
            client.post(
                f"/recordings/{recording_id}/chunk?channel=mic",
                content=pcm.tobytes(),
            )
            offset += step

            body = client.post(f"/recordings/{recording_id}/peek").json()
            elapsed = min(offset, len(audio)) / SAMPLE_RATE
            if body["error"]:
                print(f"  {elapsed:5.1f} с  ошибка: {body['error']}")
                continue

            segments = body["segments"]
            print(f"  {elapsed:5.1f} с  фрагментов: {len(segments)}")
            for segment in segments:
                print(f"          [{segment['start']:5.2f}] {segment['text']}")
            seen = max(seen, len(segments))

        stopped = client.post(f"/recordings/{recording_id}/stop").json()
        print(f"\nИтог: статус {stopped['status']}, сегментов {len(stopped['segments'])}")
        for segment in stopped["segments"]:
            print(f"  [{segment['start']:5.2f}] {segment['text']}")

        if seen == 0:
            print("\nЖивой текст не дал фрагментов. Проверьте модель и файл речи.")
            return 1

    print("\nЖивой текст работает: фрагменты появлялись до остановки записи.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
