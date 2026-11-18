# Клиенты API v2

Актуально на 2026-11-18. Клиенты без зависимостей: копируйте файл в проект.

| Язык | Файл | Требования |
|---|---|---|
| Python | `python/mas_client.py` | Python 3.10+ |
| JavaScript | `js/mas-client.mjs` | Node.js 18+ или браузер |

Оба клиента повторяют запрос при `429` (с учётом `Retry-After`), `5xx` и
сбое сети. Ошибку API возвращают как `MasError` с полями `status`, `code`,
`detail`. Справочник — `docs/API-V2.md`.

Проверка: `sidecar/tests/test_clients.py` поднимает MAS и прогоняет оба
клиента.
