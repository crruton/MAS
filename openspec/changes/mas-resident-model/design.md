# Design: автозапуск MAS и резидентная модель

## Модули

| Модуль | Ответственность |
|---|---|
| `electron/main.js` | настройки, автозапуск, скрытый старт, окружение sidecar |
| `electron/sidecar.js` | запуск дочернего процесса и чтение `PORT=` |
| `sidecar/mas_sidecar/api.py` | пул провайдеров, замок сборки, `never`, прогрев |
| `sidecar/mas_sidecar/server.py` | фоновый прогрев после `PORT=` и `API=` |
| `renderer/index.html` | флаги «Запускать при входе» и «Держать модель» |
| `renderer/renderer.js` | чтение и сохранение флагов |

## Настройки

```json
{
  "autoStart": true,
  "keepModel": true
}
```

Старые файлы `settings.json` не содержат этих ключей. `normalizeSettings`
приводит значения к типу по умолчанию: для флагов это `boolean`. Строка
`"false"` флагом не считается.

`config:set` принимает строки только для строковых ключей и `boolean` только
для флагов. Маска `***` по-прежнему означает «не менять ключ».

## Автозапуск

```js
app.setLoginItemSettings({
  openAtLogin: settings.autoStart,
  path: process.execPath,
  args: ['--hidden'],
});
```

Вызов идёт при старте приложения и после сохранения настроек. В режиме
разработки (`!app.isPackaged`) вызов пропускается: иначе в реестр попал бы
`electron.exe`.

`--hidden` снимает флаг `pendingHiddenShow`. Окно создаётся, но
`ready-to-show` не вызывает `show()`. Трей, хоткей и sidecar работают.
Повторный запуск MAS открывает окно через `second-instance`.

## Окружение sidecar

| Настройка | Переменная | Значение |
|---|---|---|
| `keepModel: true` | `MAS_ASR_KEEPALIVE_S` | `never` |
| `keepModel: true` | `MAS_ASR_PRELOAD` | `1` |
| `keepModel: false` | — | переменные не задаются, таймаут 120 с |

## Пул провайдеров

```
acquire(model_id)
  под основным замком: модель уже в памяти? — вернуть
  под замком сборки:
    проверить ещё раз
    освободить прошлую модель
    собрать новую
    записать в память
```

`preload(model_id)` вызывает `acquire` и возвращает `loaded_model`. Ошибку
поднимает наверх: `server.main` пишет её в stdout и продолжает работу.

Создание провайдера не читает веса: GigaAM и Whisper загружают их лениво.
Поэтому `_build` после `create_provider` вызывает `warmup()`. Загрузка идёт
под замком сборки, и в память попадает уже готовая модель.

`release_idle` при `keepalive is None` сразу возвращает `False`. Сторож
продолжает работать, но модель не трогает.

## Прогрев

```python
print(f"PORT={port}")
print(f"API=http://127.0.0.1:{port}")
# фоновый поток
model = pool.preload(DEFAULT_MODEL_ID)
print(f"MODEL={model}")
```

Порт открывается до сборки модели. `/health` не ждёт прогрева. Первый запрос
ждёт замок сборки, а не строит вторую копию.

## Проверка

- `python -m pytest sidecar/tests -q`
- `node --check electron/main.js`
- `node --check renderer/renderer.js`
- `npm.cmd run docs:check`
- Ручная проверка: реестр, `MODEL=`, RSS, первый запрос.
