# Tasks: автозапуск MAS и резидентная модель

- [x] Добавить `keepalive=None` и значение `never` в `api.py`.
- [x] Добавить замок сборки в `ProviderPool`.
- [x] Добавить `ProviderPool.preload`.
- [x] Запускать прогрев после `PORT=` и `API=` в `server.py`.
- [x] Добавить `autoStart` и `keepModel` в настройки оболочки.
- [x] Приводить настройки к типам при чтении и записи.
- [x] Прописывать автозапуск через `app.setLoginItemSettings`.
- [x] Запускать окно скрыто при `--hidden`.
- [x] Передавать `MAS_ASR_KEEPALIVE_S=never` и `MAS_ASR_PRELOAD=1`.
- [x] Добавить флаги в окно настроек.
- [x] Добавить тесты `never`, разбора окружения и одной сборки.
- [x] Пересобрать sidecar и установщик.
- [x] Проверить запись автозапуска в реестре.
- [x] Проверить `MODEL=` и RSS sidecar с моделью.
- [x] Проверить первый запрос API без загрузки модели.
- [x] Написать ADR 0012.
- [x] Обновить `CHANGELOG.md`, `README.md`, `docs/API.md`,
      `docs/ARCHITECTURE.md`.
