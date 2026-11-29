"""Проверить список моделей у запущенного sidecar.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/check-models-endpoint.py 8790 recordings/packaged-data

Печатает модель по умолчанию и локальные модели с причиной недоступности.
Токен читается из файла api-token и не печатается.
"""

from __future__ import annotations

import json
import pathlib
import sys
import urllib.request


def main() -> int:
    port = sys.argv[1] if len(sys.argv) > 1 else "8765"
    data_dir = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "data")
    token = (data_dir / "api-token").read_text(encoding="utf-8").strip()

    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/models",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.loads(response.read().decode("utf-8"))

    default = body.get("default_model") or body.get("default")
    print(f"Модель по умолчанию: {default}")
    print(f"Всего моделей: {len(body['models'])}")
    for model in body["models"]:
        if model.get("kind") != "local":
            continue
        mark = "доступна" if model.get("available") else f"нет: {model.get('reason')}"
        print(f"  {model['id']} — {model['label']} — {mark}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
