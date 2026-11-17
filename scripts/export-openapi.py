"""Собирает схему OpenAPI публичного API MAS в docs/openapi-v2.json.

В схему входят /health, API v1 (/api/v1, /v1) и API v2 (/api/v2).
Внутренние эндпоинты оболочки (/recordings, /search, /config) не входят:
это не контракт для внешних сервисов.

Запуск: python scripts/export-openapi.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sidecar"))

from mas_sidecar import __version__  # noqa: E402
from mas_sidecar.server import create_app  # noqa: E402

PUBLIC = ("/health", "/api/v1/", "/v1/", "/api/v2/")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Path(tmp), start_workers=False)
        schema = app.openapi()
        app.state.store.close()
    schema["paths"] = {path: item for path, item in sorted(schema["paths"].items()) if path.startswith(PUBLIC)}
    schema["info"] = {
        "title": "MAS API",
        "version": __version__,
        "description": (
            "Публичный API MAS: расшифровка (v1) и интеграции (v2). "
            "Ключ: Authorization: Bearer <ключ>. Справочник — docs/API-V2.md. "
            "WebSocket /ws/transcribe и /api/v2/calls/{id}/stream описаны в документации: "
            "OpenAPI не описывает WebSocket."
        ),
    }
    schema["servers"] = [{"url": "http://127.0.0.1:8765"}]
    schema.setdefault("components", {})["securitySchemes"] = {
        "bearer": {"type": "http", "scheme": "bearer"},
        "apiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
    }
    schema["security"] = [{"bearer": []}, {"apiKey": []}]
    target = ROOT / "docs" / "openapi-v2.json"
    target.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{target.relative_to(ROOT)}: {len(schema['paths'])} путей")


if __name__ == "__main__":
    main()
