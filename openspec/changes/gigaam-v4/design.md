# Design: GigaAM-v4 как модель по умолчанию

## Слои

| Слой | Файл | Ответственность |
|---|---|---|
| Реестр | `sidecar/mas_sidecar/models.py` | Описание моделей, `DEFAULT_MODEL_ID` |
| Провайдер | `sidecar/mas_sidecar/providers.py` | `GigaAMV4Provider`: сегменты, ошибки, `release` |
| Движок | `sidecar/mas_sidecar/gigaam_v4.py` | Загрузка ONNX, признаки, декодирование, VAD |
| Проверка | `scripts/check-gigaam-v4.py` | Живая расшифровка WAV |

## Загрузка

`gigaam_v4.load_model(variant, threads)` держит кэш по ключу
`(variant, threads)`. Файлы скачиваются `hf_hub_download` с фиксированным
тегом `REVISION`. Кэш общий для всех провайдеров: модель не зависит от
записи.

CTC-вариант скачивает три файла: `preprocessor.onnx`, `model.int8.onnx`,
`tokens.txt`. RNN-T-вариант скачивает шесть: `manifest.json`, `mel.npz`,
два токенизатора SentencePiece, `encoder.int8.onnx`, `advance.onnx`.

## Признаки

CTC: `preprocessor.onnx` принимает `waveforms` и `waveform_lengths`, отдаёт
`features` и `feature_lengths`. Мел-признаки считает граф.

RNN-T: признаки считаются в Python по параметрам из `manifest.json`:
окно 320, шаг 160, `n_fft` 320, 64 мел-канала, окно и фильтрбанк из
`mel.npz`. Формула повторяет `rnnt_transcribe.py` из репозитория экспорта.

## Декодирование

CTC: `argmax` по логитам, схлопывание повторов, удаление blank. Индекс blank
берётся из метаданных модели, по умолчанию 145. Неизвестная метка
пропускается, а не роняет расшифровку.

RNN-T: `advance.onnx` принимает `projected` и `lengths`, отдаёт токены для
каждой головы. Токены декодируются SentencePiece. Берётся голова `e2e`, при
пустом значении — `raw`.

## Сегментация

`segments()` приводит звук к 16 кГц линейной интерполяцией, режет по тишине
через Silero VAD (`max_speech_duration_s=20`, `min_silence_duration_ms=300`,
`speech_pad_ms=200`) и расшифровывает куски. Если VAD не загрузился или не
нашёл речи, звук делится на окна по 20 с.

## Ошибки

`GigaAMV4Error` — ошибка загрузки или расшифровки. Провайдер превращает её в
`AsrError` с понятным текстом. Приложение продолжает работать: запись
остаётся на диске, статус становится `failed` с причиной.

## Ресурсы

Потоки CPU — те же, что у GigaAM-v3: 2 при 8 ГБ и меньше, иначе до 4,
`MAS_ASR_THREADS` задаёт точное значение. `session.intra_op.allow_spinning=0`,
чтобы поток не крутился рядом с Docker и WSL. `release()` убирает модель из
кэша и вызывает сборщик мусора.

## Проверка

```powershell
python -m pytest sidecar/tests -q
python scripts/check-gigaam-v4.py recordings/test-speech.wav ctc
python scripts/check-gigaam-v4.py recordings/test-speech.wav rnnt
npm.cmd run docs:check
```
