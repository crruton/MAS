# Tasks: публичный API и AudioSocket

- [x] Добавить `decode_audio` для WAV и PCM16.
- [x] Добавить токен `api-token` и проверку `Bearer`.
- [x] Добавить `ProviderPool` с `release_idle` и сторожем.
- [x] Добавить `/api/v1/health` и `/api/v1/models`.
- [x] Добавить `/v1/models` в формате OpenAI.
- [x] Добавить `/api/v1/transcribe` и `/v1/audio/transcriptions`.
- [x] Добавить форматы `json`, `text`, `verbose_json`, `srt`, `vtt`.
- [x] Добавить WebSocket `/ws/transcribe`.
- [x] Вынести окна в `streaming.py`.
- [x] Добавить запас вперёд 1,5 с и правила `skip`/`replace`.
- [x] Добавить TCP-сервер AudioSocket.
- [x] Добавить allowlist UUID `MAS_AUDIOSOCKET_ALLOW`.
- [x] Выбирать порт 8765, затем следующий свободный.
- [x] Печатать `PORT=`, `API=`, `AUDIOSOCKET=`.
- [x] Добавить тесты API, WebSocket и AudioSocket.
- [x] Добавить клиент MAS в MAI Code.
- [x] Добавить кнопку микрофона и вставку текста в MAI Code.
- [x] Добавить раздел MAS в настройки MAI Code.
- [x] Написать `docs/API.md`.
- [x] Написать `docs/SIP-INTEGRATION.md`.
- [x] Добавить ADR 0011.
- [x] Обновить `CHANGELOG.md` и `docs/ARCHITECTURE.md`.
- [x] Проверить E2E с настоящей моделью GigaAM.
- [x] Проверить E2E MAI Code → MAS через Electron.
- [x] Проверить одновременную работу API и записи встречи.
- [x] Проверить поток WebSocket дольше 10 минут.
- [x] Пересобрать установщик с новым API.
- [ ] Проверить AudioSocket с настоящим Asterisk.
- [ ] Проверить SIP-транк Mango.

## Проверка

```powershell
python -m pytest sidecar/tests -q
npm.cmd run docs:check
```

```powershell
# MAI Code
npm.cmd test
node scripts/check-docs.mjs
```
