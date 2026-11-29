# Tasks: GigaAM-v4 как модель по умолчанию

- [x] Добавить `sidecar/mas_sidecar/gigaam_v4.py`: загрузка ONNX, признаки,
      декодирование, VAD.
- [x] Зафиксировать тег экспорта `v0.3.1`.
- [x] Добавить `GigaAMV4Provider` в `providers.py`.
- [x] Добавить `gigaam-v4-e2e-ctc` и `gigaam-v4-e2e-rnnt` в реестр.
- [x] Сделать `gigaam-v4-e2e-ctc` моделью по умолчанию.
- [x] Оставить GigaAM-v3 и Whisper в реестре.
- [x] Обновить запасные `modelId` в `electron/main.js`, `renderer/renderer.js`,
      `sidecar/mas_sidecar/web/app.js`.
- [x] Добавить тесты провайдера v4 и освобождения памяти.
- [x] Добавить `scripts/check-gigaam-v4.py`.
- [x] Добавить `scripts/check-gigaam-v4-provider.py`: проверка через реестр.
- [x] Проверить CTC на русской синтетической речи.
- [x] Проверить RNN-T на том же файле.
- [x] Проверить CTC и RNN-T на записи 191 с.
- [x] Проверить CTC и RNN-T на записи 320 с.
- [x] Замерить память на часовой записи: пик 623 МБ, дальше около 350 МБ.
- [x] Проверить CTC и RNN-T на английской речи.
- [x] Добавить `scripts/make-long-wav.py` и `scripts/make-speech-en.ps1`.
- [x] Добавить `scripts/compare-repeats.py`: сверка повторов в длинном файле.
- [x] Добавить `scripts/watch-memory.py`: замер памяти процесса.
- [x] Выбирать провайдер ONNX по сборке: CUDA, DirectML, CPU.
- [x] Отключить xet-загрузчик: он зависает на файле 242 МБ.
- [x] Добавить ADR 0028.
- [x] Обновить `CHANGELOG.md`, `docs/ARCHITECTURE.md`, `docs/API.md`,
      `docs/API-V2.md`, `docs/openapi-v2.json`.
- [x] Проверить расшифровку часовой записи целиком: 896 сегментов,
      3226,8 с, 4 различия из 896 только в регистре.
- [ ] Проверить живую английскую речь и другие акценты.
- [ ] Проверить GPU на настоящей видеокарте.
- [ ] Найти причину зависания xet в `huggingface_hub` 2.4.0.

## Проверка

```powershell
python -m pytest sidecar/tests -q
python scripts/make-long-wav.py recordings/test-speech.wav recordings/test-speech-long.wav 6
python scripts/make-long-wav.py recordings/test-speech.wav recordings/test-speech-320.wav 10
python scripts/make-long-wav.py recordings/test-speech.wav recordings/test-speech-3600.wav 112
python scripts/check-gigaam-v4.py recordings/test-speech.wav ctc
python scripts/check-gigaam-v4.py recordings/test-speech-long.wav rnnt
python scripts/check-gigaam-v4.py recordings/test-speech-320.wav ctc
python scripts/check-gigaam-v4.py recordings/test-speech-en.wav ctc
python scripts/compare-repeats.py recordings/long320-ctc.txt 8
python scripts/compare-repeats.py recordings/long3600-ctc.txt 8
python scripts/watch-memory.py check-gigaam-v4.py 600
python scripts/check-gigaam-v4-provider.py recordings/test-speech.wav gigaam-v4-e2e-ctc
npm.cmd run docs:check
node --check renderer/renderer.js
node --check electron/main.js
```
