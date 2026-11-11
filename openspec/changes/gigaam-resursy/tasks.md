# Tasks: GigaAM-v3 и ограничение ресурсов

- [x] Добавить `onnx-asr` в зависимости sidecar.
- [x] Добавить `GigaAMOnnxProvider` с int8 и VAD.
- [x] Добавить запасное разбиение на окна по 20 с.
- [x] Добавить `gigaam-v3-e2e-ctc` и `gigaam-v3-e2e-rnnt` в реестр.
- [x] Сделать `gigaam-v3-e2e-ctc` моделью по умолчанию.
- [x] Оставить Whisper в реестре.
- [x] Ограничить потоки CPU и батч VAD.
- [x] Освобождать провайдер после задания.
- [x] Понизить приоритет процесса sidecar в Windows.
- [x] Добавить тесты реестра, провайдера и освобождения памяти.
- [x] Добавить ADR 0010.
- [x] Обновить `CHANGELOG.md`, `README.md`, `docs/ARCHITECTURE.md`.
- [x] Замерить память и время GigaAM против Whisper small.
- [ ] Проверить встречу длиной больше часа.
- [ ] Проверить одновременную нагрузку Docker и записи звука.
- [ ] Проверить реальный системный звук.

## Проверка

```powershell
python -m pytest sidecar/tests -q
npm.cmd run docs:check
node --check renderer/renderer.js
node --check electron/main.js
```
