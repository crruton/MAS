"""Проверить контейнер MAS: здоровье, модели, API v2.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/check-container.py [порт]

Скрипт читает токен из контейнера через docker exec и проверяет:
- GET /health без ключа;
- GET /api/v1/models с ключом: модель по умолчанию и доступность;
- GET /api/v2/recordings с ключом.

Токен не печатается. Скрипт нужен после пересборки образа.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request

CONTAINER = "mas-sidecar"


def read_token() -> str:
    result = subprocess.run(
        ["docker", "exec", CONTAINER, "cat", "/data/api-token"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def get(url: str, token: str | None = None) -> tuple[int, dict]:
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        try:
            return error.code, json.loads(body)
        except json.JSONDecodeError:
            return error.code, {"raw": body[:200]}


def main() -> int:
    port = sys.argv[1] if len(sys.argv) > 1 else "8766"
    base = f"http://127.0.0.1:{port}"
    failures = 0

    status, body = get(f"{base}/health")
    ok = status == 200 and body.get("status") == "ok"
    print(f"/health: {status} {body}")
    failures += 0 if ok else 1

    token = read_token()
    status, body = get(f"{base}/api/v1/models", token)
    models = body.get("models", [])
    default = body.get("default")
    print(f"/api/v1/models: {status}, моделей {len(models)}, по умолчанию {default}")
    for model in models:
        if model.get("kind") == "local":
            mark = "доступна" if model.get("available") else f"нет: {model.get('unavailable_reason')}"
            print(f"  {model.get('id')} — {mark}")
    failures += 0 if status == 200 and default == "gigaam-v4-e2e-ctc" else 1

    status, body = get(f"{base}/api/v2/recordings", token)
    count = len(body.get("items", []))
    print(f"/api/v2/recordings: {status}, записей {count}")
    failures += 0 if status == 200 else 1

    print("ИТОГ:", "OK" if failures == 0 else f"отказов {failures}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
