# Design: интеграционный API v2

Полный справочник — `docs/API-V2.md`. Решения — ADR 0016–0018.

## Модули

| Модуль | Роль |
|---|---|
| `auth.py` | `Principal`, права, `require(scope)`, проверка `Host` |
| `store_ext.py` | таблицы схемы 4: задания, события, вебхуки, ключи, idempotency, ноги |
| `processing.py` | `Processor`: очередь в одном потоке, восстановление, расшифровка |
| `events.py` | `EventBus`: запись события, пробуждение SSE, доставки |
| `webhooks.py` | `WebhookDispatcher`: подпись, повторы, выключение |
| `calls.py` | `CallManager`: регистрация, ноги, автозавершение |
| `media.py` | разбор WAV с каналами, ffmpeg, скачивание с защитой от SSRF |
| `api_v2.py` | роутер, problem+json, курсоры, Idempotency-Key |

## Потоки

1. HTTP (uvicorn и пул потоков FastAPI).
2. `mas-jobs` — очередь заданий.
3. `mas-webhooks` — доставка.
4. `mas-audiosocket` — цикл asyncio AudioSocket.
5. Сторож пула моделей.

Все потоки пишут в одно соединение SQLite под `RLock`.

## Совместимость

- API v1 не меняется. Ключ с правом `transcribe` открывает v1.
- Внутренние эндпоинты требуют главный токен: протокол оболочки 3.
- Схема 4 применяется к старой базе без потери данных.
