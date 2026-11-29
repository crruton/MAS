"""Проверить расшифровку через запущенный sidecar.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/check-transcribe-endpoint.py 8790 recordings/packaged-data recordings/test-speech.wav

Загружает WAV, запускает расшифровку и печатает статус и первые сегменты.
Токен читается из файла api-token и не печатается.
"""

from __future__ import annotations

import json
import pathlib
import sys
import time
import urllib.request
import uuid


def main() -> int:
    port = sys.argv[1] if len(sys.argv) > 1 else "8765"
    data_dir = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "data")
    wav = pathlib.Path(sys.argv[3] if len(sys.argv) > 3 else "recordings/test-speech.wav")
    model = sys.argv[4] if len(sys.argv) > 4 else "gigaam-v4-e2e-ctc"

    token = (data_dir / "api-token").read_text(encoding="utf-8").strip()
    base = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}

    boundary = uuid.uuid4().hex
    payload = bytearray()
    payload += f"--{boundary}\r\n".encode()
    payload += b'Content-Disposition: form-data; name="file"; filename="test.wav"\r\n'
    payload += b"Content-Type: audio/wav\r\n\r\n"
    payload += wav.read_bytes()
    payload += f"\r\n--{boundary}\r\n".encode()
    payload += b'Content-Disposition: form-data; name="model"\r\n\r\n'
    payload += model.encode()
    payload += f"\r\n--{boundary}--\r\n".encode()

    request = urllib.request.Request(
        f"{base}/api/v2/recordings",
        data=bytes(payload),
        headers={**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        created = json.loads(response.read().decode("utf-8"))
    recording = created["recording"]
    recording_id = recording["id"]
    print(f"Запись создана: {recording_id}, статус {recording.get('status')}")

    deadline = time.monotonic() + 300
    status = recording.get("status")
    detail = recording
    while time.monotonic() < deadline:
        request = urllib.request.Request(
            f"{base}/api/v2/recordings/{recording_id}?include=segments",
            headers=headers,
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            detail = json.loads(response.read().decode("utf-8"))
        status = detail.get("status")
        if status in ("done", "failed"):
            break
        time.sleep(3)

    print(f"Итоговый статус: {status}")
    if detail.get("error"):
        print(f"Ошибка: {detail['error']}")
    segments = detail.get("segments") or []
    print(f"Сегментов: {len(segments)}")
    for segment in segments[:5]:
        print(f"  [{segment.get('start'):.2f} - {segment.get('end'):.2f}] {segment.get('text')}")
    return 0 if status == "done" and segments else 1


if __name__ == "__main__":
    raise SystemExit(main())
