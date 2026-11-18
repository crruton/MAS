# Интеграционный API v2

Актуально на 2026-11-18. Версия MAS 0.3.0.

API v2 подключает к MAS другие сервисы: телефонию, CRM, таск-трекеры,
скрипты. MAS сам сообщает о готовых расшифровках через вебхуки и поток
событий. API v1 ([API.md](API.md)) остаётся без изменений.

| Задача | Эндпоинт |
|---|---|
| Отдать файл встречи или звонка | `POST /api/v2/recordings` |
| Отдать ссылку на запись звонка | `POST /api/v2/recordings` с `audio_url` |
| Вести звонок в реальном времени | `POST /api/v2/calls` + WebSocket или AudioSocket |
| Узнать о готовности | вебхук или `GET /api/v2/events` (SSE) |
| Забрать текст и заметки | `GET /api/v2/recordings/{id}/transcript`, `/note` |
| Выдать сервису ключ с правами | `POST /api/v2/keys` |
| Вернуть удалённую запись | `POST /api/v2/recordings/{id}/restore` |
| Сделать копию базы | `POST /api/v2/admin/backup` |

Готовые клиенты без зависимостей — [clients/](../clients/README.md):
Python и JavaScript.

Машиночитаемая схема — [openapi-v2.json](openapi-v2.json). Её собирает
команда `npm run api:schema`.

## Общие правила

### Адрес

Sidecar слушает `http://127.0.0.1:8765`. Порт может сдвинуться, если 8765
занят: см. строку `PORT=` в журнале. На сервере Linux адрес задаёт
`MAS_HOST` (см. [развёртывание](deploy-linux.md)).

### Проверка подлинности

Каждый запрос несёт ключ:

```http
Authorization: Bearer <ключ>
```

`X-API-Key: <ключ>` тоже принимается. Для WebSocket и SSE ключ можно передать
параметром `?token=`: браузерный `EventSource` не умеет заголовки.

| Ключ | Откуда | Права |
|---|---|---|
| Главный токен | файл `<данные>/api-token` | `admin` |
| Ключ сервиса | `POST /api/v2/keys` | выбранные права |

Права:

| Право | Что разрешает |
|---|---|
| `recordings:read` | читать записи, текст, заметки, аудио, поиск, события |
| `recordings:write` | создавать, менять, удалять записи; заметки и повторная расшифровка |
| `transcribe` | `/api/v1/transcribe`, `/v1/audio/transcriptions`, `/ws/transcribe` |
| `calls:write` | регистрировать звонки и передавать звук |
| `webhooks:manage` | управлять вебхуками |
| `admin` | всё, включая ключи и внутренние эндпоинты оболочки |

Ключ сервиса показывается один раз при создании. В базе лежит только хеш
SHA-256.

### Защита от DNS rebinding

Sidecar принимает только запросы с `Host` из списка: `127.0.0.1`,
`localhost`, `[::1]` и значения `MAS_ALLOWED_HOSTS` через запятую. Другой
`Host` получает `421 Misdirected Request`. Для Tailscale Funnel и Caddy
добавьте публичное имя в `MAS_ALLOWED_HOSTS`.

### Ошибки

Ошибки v2 приходят в формате `application/problem+json` (RFC 9457):

```json
{
  "type": "https://mas.local/errors/not-found",
  "title": "Not Found",
  "status": 404,
  "code": "not_found",
  "detail": "Запись не найдена"
}
```

| Код | `code` | Причина |
|---|---|---|
| 400 | `bad_request` | неверные поля запроса |
| 401 | `unauthorized` | нет ключа или ключ неверный |
| 403 | `forbidden` | у ключа нет права |
| 404 | `not_found` | объекта нет |
| 409 | `conflict` | состояние не позволяет действие |
| 413 | `too_large` | файл больше `MAS_MAX_UPLOAD_MB` |
| 415 | `unsupported_media` | формат звука не поддержан |
| 421 | `misdirected` | чужой `Host` |
| 422 | `validation_error` | поле не прошло проверку |
| 429 | `rate_limited` | ключ превысил `MAS_RATE_LIMIT`; ждать `Retry-After` секунд |
| 502 | `upstream_error` | ошибка модели или LLM |
| 503 | `unavailable` | модель недоступна |

### Идемпотентность

`POST` с заголовком `Idempotency-Key` выполняется один раз. Повтор с тем же
ключом в течение 24 часов возвращает первый ответ и заголовок
`Idempotent-Replay: true`. Телефонии это нужно: АТС повторяет запрос при
обрыве связи.

### Страницы

Списки возвращают `items` и `next_cursor`. Следующая страница —
`?cursor=<next_cursor>`. `limit` — от 1 до 200, по умолчанию 50.

### Время

Время — секунды Unix (`started_at`) и ISO 8601 в событиях (`created_at`).
Тайминги сегментов — секунды от начала записи.

## Записи

Запись — встреча или звонок. У неё до двух каналов: `mic` и `system`.
Подписи каналов задаёт поле `speakers`, например
`{"mic": "Оператор", "system": "Клиент"}`.

### Объект записи

```json
{
  "id": "a1b2c3d4e5f6",
  "title": "Звонок +7 900 000-00-00",
  "status": "done",
  "source": "telephony",
  "external_id": "mango-7781234",
  "metadata": {"direction": "inbound", "from": "+79000000000", "to": "101"},
  "speakers": {"mic": "Оператор", "system": "Клиент"},
  "model_id": "gigaam-v3-e2e-ctc",
  "started_at": 1763400000.0,
  "duration": 182.4,
  "error": null,
  "has_note": true,
  "has_audio": true,
  "channels": {"mic": {"seconds": 182.4, "rms_dbfs": -24.1}}
}
```

| Статус | Значение |
|---|---|
| `recording` | идёт приём звука |
| `queued` | ждёт очереди расшифровки |
| `processing` | очередь приняла задание |
| `transcribing` | модель работает |
| `done` | текст готов; заметки — если LLM настроена |
| `failed` | ошибка; аудио сохранено, можно повторить |

| Источник `source` | Кто создаёт |
|---|---|
| `desktop` | окно MAS |
| `api` | внешний сервис через `POST /api/v2/recordings` |
| `telephony` | звонок: `/api/v2/calls`, AudioSocket или загрузка записи |
| `mobile` | PWA на телефоне |

### `POST /api/v2/recordings`

Создаёт запись из файла или ссылки и ставит расшифровку в очередь. Право
`recordings:write`.

Вариант 1 — файл, `multipart/form-data`:

| Поле | Обязательно | Значение |
|---|---|---|
| `file` | да, если нет `mic` и `system` | звук одного канала; канал задаёт `channel` |
| `mic`, `system` | нет | два файла: два канала одной записи |
| `channel` | нет | `system` (по умолчанию) или `mic` |
| `title` | нет | название |
| `model` | нет | модель, по умолчанию `gigaam-v3-e2e-ctc` |
| `source` | нет | `api` по умолчанию |
| `external_id` | нет | идентификатор во внешней системе, до 200 символов |
| `metadata` | нет | JSON-объект строкой, до 16 КБ |
| `speakers` | нет | JSON-объект строкой |
| `notes` | нет | `true` — собрать заметки, если LLM настроена (по умолчанию) |
| `note_template` | нет | шаблон заметок: `meeting`, `call`, `interview` |
| `split_stereo` | нет | `true` — левый канал стерео в `mic`, правый в `system` |

```bash
curl -sS http://127.0.0.1:8765/api/v2/recordings \
  -H "Authorization: Bearer $MAS_TOKEN" \
  -H "Idempotency-Key: mango-7781234" \
  -F file=@call.wav -F source=telephony -F external_id=mango-7781234 \
  -F 'metadata={"direction":"inbound","from":"+79000000000"}'
```

Вариант 2 — ссылка, `application/json`:

```json
{
  "audio_url": "https://records.example.ru/7781234.mp3",
  "title": "Входящий звонок",
  "source": "telephony",
  "external_id": "mango-7781234",
  "metadata": {"direction": "inbound"}
}
```

MAS скачивает файл в фоне. Хост ссылки должен быть в `MAS_FETCH_ALLOW`
(через запятую). Без этой переменной ссылки отклоняются: это защита от
запросов во внутреннюю сеть (SSRF).

Ответ `202`:

```json
{"recording": {"id": "a1b2c3d4e5f6", "status": "queued"}, "job": {"id": "j-9f8e7d6c", "type": "transcribe", "status": "queued"}}
```

Форматы: WAV и PCM16 всегда. MP3, OGG, WebM, M4A — если в `PATH` есть
`ffmpeg`. Без него ответ `415`.

### `GET /api/v2/recordings`

Право `recordings:read`. Фильтры:

| Параметр | Значение |
|---|---|
| `status` | статус записи |
| `source` | источник |
| `external_id` | точное совпадение |
| `since`, `until` | время начала, секунды Unix |
| `limit`, `cursor` | страницы |
| `deleted` | `true` — только корзина |

### `GET /api/v2/recordings/{id}`

Объект записи. `?include=segments,note` добавляет сегменты и заметку.

### `PATCH /api/v2/recordings/{id}`

Меняет `title`, `external_id`, `metadata`, `speakers`. Право
`recordings:write`. `metadata` заменяется целиком.

### `DELETE /api/v2/recordings/{id}`

Переносит запись в корзину. Ответ `204`. Право `recordings:write`. Запись в
корзине не видна в списке, поиске и карточке. Через `MAS_TRASH_DAYS` дней
(30) MAS удаляет её вместе с аудио. `?permanent=true` удаляет сразу.

### `POST /api/v2/recordings/{id}/restore`

Возвращает запись из корзины. Событие `recording.restored`.

### `GET /api/v2/recordings/{id}/transcript`

| `format` | Ответ |
|---|---|
| `json` (по умолчанию) | `{"text": "...", "segments": [...]}` |
| `txt` | текст с подписями говорящих |
| `srt`, `vtt` | субтитры |
| `md` | Markdown: заметки и расшифровка |

### `GET /api/v2/recordings/{id}/note`

`{"note": "<markdown>", "created_at": ...}` или `404`, если заметок нет.

### `POST /api/v2/recordings/{id}/note`

Ставит сборку заметок в очередь. Ответ `202` и задание. Если LLM не
настроена — `503`. Тело `{"template": "call"}` выбирает шаблон.

| Шаблон | Для чего |
|---|---|
| `meeting` | рабочая встреча: кратко, решения, задачи, вопросы |
| `call` | звонок с клиентом: потребность, договорённости, следующий шаг, настроение |
| `interview` | интервью: ответы по темам, цитаты, что уточнить |

Без шаблона: `metadata.note_template` записи, для телефонии — `call`, иначе
`meeting`. Список — `GET /api/v2/note-templates`. Расшифровка длиннее
`MAS_LLM_MAX_CHARS` символов обрабатывается по частям.

### `POST /api/v2/recordings/{id}/retranscribe`

Тело: `{"model": "gigaam-v3-e2e-rnnt"}` (необязательно). Ответ `202` и
задание.

### `GET /api/v2/recordings/{id}/audio/{channel}`

WAV канала `mic` или `system`. Право `recordings:read`.

## Задания

Долгие операции идут через очередь. Очередь хранится в SQLite и переживает
перезапуск sidecar. Задания выполняются по одному: модель одна.

| Тип | Что делает |
|---|---|
| `transcribe` | расшифровка, заметки, экспорт |
| `retranscribe` | повторная расшифровка |
| `note` | сборка заметок |
| `fetch` | скачивание файла по `audio_url`, затем `transcribe` |

`GET /api/v2/jobs/{id}`:

```json
{"id": "j-9f8e7d6c", "type": "transcribe", "status": "running", "recording_id": "a1b2c3d4e5f6",
 "attempts": 1, "error": null, "created_at": "2026-11-17T10:00:00Z", "finished_at": null}
```

Статусы: `queued`, `running`, `done`, `failed`. `GET /api/v2/jobs?status=`
— список.

## Поиск

`GET /api/v2/search?q=бюджет&limit=20` — поиск по словам расшифровок. Запрос
понимает слова и фразы; спецсимволы FTS экранируются. Право
`recordings:read`.

## События

Каждое изменение записи создаёт событие.

| Событие | Когда |
|---|---|
| `recording.created` | запись создана |
| `recording.status_changed` | статус изменился |
| `recording.completed` | расшифровка готова (`done`) |
| `recording.failed` | обработка не удалась |
| `recording.deleted` | запись в корзине или удалена (`permanent`) |
| `recording.restored` | запись возвращена из корзины |
| `note.ready` | заметки собраны |
| `note.failed` | LLM вернула ошибку |
| `call.started` | звонок зарегистрирован |
| `call.ended` | звонок завершён, запись ушла в очередь |

Конверт события:

```json
{
  "id": "evt_000000000042",
  "type": "recording.completed",
  "created_at": "2026-11-17T10:03:12Z",
  "data": {"recording": {"id": "a1b2c3d4e5f6", "status": "done", "external_id": "mango-7781234"}}
}
```

### Поток SSE

`GET /api/v2/events?token=<ключ>` — поток `text/event-stream`. Заголовок
`Last-Event-ID` или параметр `after=` продолжает поток после разрыва.
`types=recording.completed,note.ready` фильтрует события. Каждые 15 с идёт
комментарий `: ping`.

`GET /api/v2/events?after=<id>&limit=100&stream=false` — те же события
списком, для опроса.

## Вебхуки

Вебхук — адрес, на который MAS отправляет события.

### Управление

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/v2/webhooks` | список |
| POST | `/api/v2/webhooks` | создать: `url`, `events`, `description` |
| GET | `/api/v2/webhooks/{id}` | один вебхук |
| PATCH | `/api/v2/webhooks/{id}` | изменить `url`, `events`, `active` |
| DELETE | `/api/v2/webhooks/{id}` | удалить |
| POST | `/api/v2/webhooks/{id}/test` | отправить `ping` |
| POST | `/api/v2/webhooks/{id}/rotate-secret` | новый секрет |
| GET | `/api/v2/webhooks/{id}/deliveries` | журнал доставок |

`events: ["*"]` подписывает на всё. Секрет приходит только в ответах на
создание и смену секрета.

### Доставка

MAS отправляет `POST` с телом-конвертом события и заголовками:

| Заголовок | Значение |
|---|---|
| `X-MAS-Event` | тип события |
| `X-MAS-Delivery` | идентификатор доставки |
| `X-MAS-Timestamp` | секунды Unix |
| `X-MAS-Signature` | `sha256=<hex(HMAC-SHA256(секрет, timestamp + "." + тело))>` |

Ответ `2xx` за 10 с — доставка принята. Иначе MAS повторяет через 30 с,
2 мин, 10 мин, 1 ч, 6 ч. После шестой неудачи доставка получает статус
`failed`. После 50 неудач подряд вебхук выключается (`active: false`).

Проверка подписи на Python:

```python
import hashlib, hmac, time

def verify(secret: str, body: bytes, timestamp: str, signature: str) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("sha256=" + expected, signature)
```

## Звонки

Звонок — запись с источником `telephony` и двумя ногами. Нога `operator`
пишется в канал `mic`, нога `client` — в канал `system`. Подписи по
умолчанию: «Оператор» и «Клиент».

### Порядок

1. АТС или коннектор вызывает `POST /api/v2/calls` при ответе на звонок.
2. MAS возвращает запись, UUID для AudioSocket и адреса WebSocket.
3. АТС отправляет звук каждой ноги: AudioSocket с выданным UUID или
   WebSocket.
4. При завершении АТС вызывает `POST /api/v2/calls/{id}/end`. Если звук
   идёт по AudioSocket, завершение наступает само после закрытия обоих
   сокетов.
5. MAS ставит расшифровку в очередь и шлёт `call.ended`, затем
   `recording.completed` и `note.ready`.

### `POST /api/v2/calls`

Право `calls:write`.

```json
{
  "external_id": "asterisk-1763400000.42",
  "direction": "inbound",
  "from": "+79000000000",
  "to": "101",
  "title": "Входящий от +7 900 000-00-00",
  "metadata": {"queue": "sales"},
  "model": "gigaam-v3-e2e-ctc"
}
```

Ответ `201` (поле `consent_notice` — текст напоминания оператору о
согласии клиента на запись, `MAS_CONSENT_NOTICE`):

```json
{
  "call": {"id": "a1b2c3d4e5f6", "status": "recording", "external_id": "asterisk-1763400000.42"},
  "audiosocket": {
    "host": "127.0.0.1", "port": 9092,
    "operator": "5f2b7c1e-0d4a-4c8e-9a51-3b6f2a7d9e10",
    "client": "8c1d4e2f-7a3b-4d6c-8e9f-1a2b3c4d5e6f"
  },
  "stream": {
    "operator": "ws://127.0.0.1:8765/api/v2/calls/a1b2c3d4e5f6/stream?leg=operator",
    "client": "ws://127.0.0.1:8765/api/v2/calls/a1b2c3d4e5f6/stream?leg=client"
  }
}
```

`audiosocket` есть, только если сервер AudioSocket запущен.

### `WS /api/v2/calls/{id}/stream`

| Параметр | Значение |
|---|---|
| `leg` | `operator` или `client` |
| `sample_rate` | 8000–48000, по умолчанию 8000 |
| `token` | ключ, если нет заголовка |

Клиент шлёт двоичные кадры PCM16 little-endian, моно. Сервер присылает
`ready`, затем `partial` с живым текстом. Сообщение `{"type":"stop"}` или
закрытие сокета завершает ногу. Звук сохраняется в WAV.

### `POST /api/v2/calls/{id}/end`

Закрывает ноги, ставит запись в очередь. Ответ `202` и задание. Повторный
вызов возвращает то же задание.

### `GET /api/v2/calls/{id}`

Объект записи и состояние ног: сколько секунд принято по каждой.

### Запись после звонка

Если АТС записывает разговор сама (Mango Office, облачные АТС), используйте
`POST /api/v2/recordings` с `source=telephony` и `audio_url` или файлом.
Стерео-файл (оператор слева, клиент справа) делится на два канала при
`split_stereo=true`.

## Ключи

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/v2/keys` | список без значений |
| POST | `/api/v2/keys` | создать: `name`, `scopes`, `expires_in_days`, `sources` |
| DELETE | `/api/v2/keys/{id}` | отозвать |

Право `admin`. Ответ на создание содержит `key` один раз:

```json
{"id": "k-3f9a", "name": "asterisk", "scopes": ["calls:write"], "key": "mas_3f9a..._...", "created_at": "..."}
```

## Состояние

`GET /api/v2/health` — без права, но с любым действующим ключом:

```json
{
  "status": "ok", "version": "0.3.0", "api": 2,
  "model_loaded": "gigaam-v3-e2e-ctc",
  "queue": {"queued": 0, "running": 1},
  "capabilities": {"webhooks": true, "events": true, "calls": true, "audiosocket": true, "ffmpeg": false}
}
```

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `MAS_HOST` | `127.0.0.1` | адрес HTTP-сервера |
| `MAS_ALLOWED_HOSTS` | — | дополнительные значения `Host` через запятую |
| `MAS_MAX_UPLOAD_MB` | `512` | предел файла загрузки |
| `MAS_FETCH_ALLOW` | — | хосты для `audio_url` через запятую |
| `MAS_WEBHOOK_TIMEOUT_S` | `10` | таймаут доставки вебхука |
| `MAS_PUBLIC_URL` | — | внешний адрес для ссылок `stream` в ответах |
| `MAS_RATE_LIMIT` | `600` | запросов в минуту на ключ сервиса; `0` — без предела |
| `MAS_TRASH_DAYS` | `30` | сколько дней запись лежит в корзине |
| `MAS_BACKUP_KEEP` | `7` | сколько резервных копий хранить |
| `MAS_LLM_MAX_CHARS` | `48000` | порог заметок по частям |
| `MAS_CONSENT_NOTICE` | текст по умолчанию | напоминание о согласии в `call.started` |

## Проверено

Проверено тестами sidecar на заглушке модели (`sidecar/tests/test_api_v2.py`,
`test_webhooks.py`, `test_calls.py`). С настоящими Asterisk, Mango Office и
CRM связка не проверена.

## Связанные документы

- [Подключение телефонии](TELEPHONY.md) — пошаговые рецепты для Asterisk,
  FreeSWITCH и облачных АТС.
- [ADR 0017](adr/0017-api-v2-ochered-sobytiya-vebhuki.md) — решение по API v2.
- [ADR 0018](adr/0018-zvonki-i-nogi.md) — модель звонка.

## Срок и источники ключей

```json
{"name": "crm", "scopes": ["recordings:read"], "sources": ["telephony"], "expires_in_days": 90}
```

- `expires_in_days` — срок действия. Истёкший ключ получает `401`.
- `sources` — какие записи видит ключ. Чужая запись — `404`, создание записи
  с чужим источником — `403`, события чужих записей не приходят.

## Аудит

`GET /api/v2/audit?limit=100&before=<id>` — право `admin`. Журнал
действий: создание и отзыв ключей, изменения вебхуков, удаление, возврат и
очистка записей, резервные копии.

```json
{"items": [{"id": 12, "at": 1763400000.0, "principal": "k-3f9a12bc", "action": "recording.delete",
            "target": "a1b2c3d4e5f6", "detail": {"permanent": false}}]}
```

## Резервная копия

`POST /api/v2/admin/backup` — право `admin`. Копирует базу в
`<данные>/backups/mas-ГГГГММДД-ЧЧММСС.db` через backup API SQLite: копия
согласована даже во время записи. Хранятся последние `MAS_BACKUP_KEEP`
копий. Аудио в копию не входит: папка `audio/` копируется отдельно.

## Предел частоты

Ключ сервиса делает не больше `MAS_RATE_LIMIT` запросов в минуту. Сверх
предела — `429`, заголовок `Retry-After` и `code: rate_limited`. Главный
токен не ограничен. Клиенты из `clients/` повторяют запрос сами.
