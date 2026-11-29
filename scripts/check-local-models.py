"""Проверить локальную копию MAS: реестр моделей и провайдер по умолчанию.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/check-local-models.py

Скрипт печатает модель по умолчанию и список моделей с признаком доступности.
Он нужен после обновления репозитория: так видно, что локальная копия отдаёт
GigaAM-v4, а не старую модель.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sidecar"))

from mas_sidecar.models import DEFAULT_MODEL_ID, availability, list_models


def main() -> int:
    print(f"Модель по умолчанию: {DEFAULT_MODEL_ID}")
    print("Модели:")
    for model in list_models():
        ok, reason = availability(model)
        mark = "доступна" if ok else f"нет: {reason}"
        print(f"  {model.id} — {model.label} — {mark}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
