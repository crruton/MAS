# Сборка и выпуск MAS

Актуально на 2026-11-21. Версия 0.3.0.

## Что входит в установщик

| Часть | Путь внутри установки |
|---|---|
| Electron-оболочка | `MAS.exe`, `resources/app.asar` |
| Python-sidecar | `resources/sidecar/mas-sidecar.exe`, `resources/sidecar/_internal` |
| Промпт заметок | внутри sidecar |

Python, Node.js и Visual C++ Runtime на машине пользователя не нужны. Модели
расшифровки не входят: локальная модель скачивается при первом использовании.

## Требования к машине сборки

- Windows 10 или 11, x64.
- Python 3.12 с зависимостями из `sidecar/requirements-dev.txt`.
- Node.js 20 или новее.
- Свободное место: около 2 ГБ на сборку.

## Известный блокер: кэш winCodeSign

Первая сборка на чистой машине может упасть с ошибкой:

```
ERROR: Cannot create symbolic link : ... winCodeSign\<номер>\darwin\10.12\lib\libcrypto.dylib
app-builder.exe process failed ERR_ELECTRON_BUILDER_CANNOT_EXECUTE
```

Причина: electron-builder скачивает архив `winCodeSign-2.6.0.7z`, внутри
которого лежат символьные ссылки macOS. Windows создаёт их только с правами
администратора или в режиме разработчика. Сборка не доходит до правки ресурсов
exe, поэтому иконка в `MAS.exe` остаётся от Electron.

Обход без прав администратора: распаковать архив без символьных ссылок в
каталог, который ожидает electron-builder.

```powershell
$cache = "$env:LOCALAPPDATA\electron-builder\Cache\winCodeSign"
$archive = Get-ChildItem $cache -Filter *.7z | Select-Object -First 1
node_modules\7zip-bin\win\x64\7za.exe x $archive.FullName -o"$cache\winCodeSign-2.6.0" -y -snl-
```

Флаг `-snl-` отключает создание символьных ссылок. После этого
`npm.cmd run build:app` проходит до конца. Проверено 2026-11-21.

## Сборка

```powershell
# из корня репозитория
npm.cmd install
python -m pip install -r sidecar/requirements-dev.txt
python -m pip install --upgrade "pyinstaller>=6.10"

# sidecar и установщик одной командой
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-installer.ps1
```

Раздельные шаги:

```powershell
npm.cmd run build:sidecar   # sidecar/dist/mas-sidecar
npm.cmd run build:app       # release/MAS-<версия>-setup.exe
```

## Результат

| Артефакт | Назначение |
|---|---|
| `release/MAS-0.3.0-setup.exe` | установщик NSIS |
| `release/MAS-0.3.0-setup.exe.blockmap` | карта блоков для будущих обновлений |
| `release/win-unpacked/MAS.exe` | распакованная сборка для проверки |
| `sidecar/dist/mas-sidecar/` | sidecar отдельно, для отладки |

Установщик ставится для текущего пользователя. Права администратора не нужны.
Папку установки можно выбрать. Ярлыки создаются на рабочем столе и в меню
«Пуск».

## Проверка после сборки

1. Запустить `release/win-unpacked/MAS.exe`.
2. Убедиться, что бейдж показывает `sidecar: работает` и протокол 2.
3. Убедиться, что в списке моделей две группы.
4. Запустить короткую запись, остановить её и проверить расшифровку.
5. Открыть «Настройки», задать адрес LLM и ключ, собрать заметки.
6. Нажать «Экспорт .md» и открыть файл.
7. Закрыть окно и убедиться, что приложение осталось в трее.
8. Выйти через меню трея.

Проверка без интерфейса:

```powershell
# sidecar отдельно
.\sidecar\dist\mas-sidecar\mas-sidecar.exe
# в другом окне: строка PORT=<n> напечатана в stdout
Invoke-RestMethod http://127.0.0.1:<n>/health
```

## Данные пользователя

| Что | Где |
|---|---|
| Настройки | `%APPDATA%\MAS\settings.json` |
| База | `%APPDATA%\MAS\data\mas.db` |
| Аудио | `%APPDATA%\MAS\data\audio\` |
| Копии WAV оболочки | `%APPDATA%\MAS\recordings\` |
| Журнал | `%APPDATA%\MAS\mas.log` |

Удаление приложения не удаляет эти файлы. Это защита от потери встреч.

## Ограничения выпуска

- Подпись кода не настроена. SmartScreen покажет предупреждение.
- Автообновления нет. Новую версию ставят поверх старой вручную.
- Сборка проверена на машине разработчика. Установка на чистую Windows **не
  проверена**.
- Работа с настоящим микрофоном и системным звуком в собранной версии **не
  проверена**. Проверены запуск, sidecar, модели и интерфейс.
- Живой текст во время записи не реализован.

## CI

`.github/workflows/build.yml` выполняет два задания:

1. `test`: тесты sidecar, проверка синтаксиса JS, `docs:check`.
2. `build`: PyInstaller, electron-builder, артефакт `MAS-installer`.

Запуск: push в `main`, тег `v*`, pull request или ручной `workflow_dispatch`.

## Откат

Установщик ставит новую версию поверх старой. Для отката:

1. Удалить MAS через «Параметры → Приложения».
2. Установить нужную версию установщика.
3. Данные в `%APPDATA%\MAS` останутся на месте.

## Ссылки

- [ADR 0007](adr/0007-sborka-i-vypusk.md)
- [Этапы 4–7](STAGE-4-7.md)
- [Архитектура](ARCHITECTURE.md)
