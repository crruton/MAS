# Architecture Decision Records (ADR)

ADR фиксируют решения, которые дорого менять: архитектуру, модель угроз,
форматы данных, внешние зависимости и способ эксплуатации.

## Правила

1. Один файл — одно решение. Имя: `NNNN-kratkoe-imya.md`.
2. Номер не переиспользуется. Следующий номер — максимальный + 1.
3. Статус меняется, текст решения — нет. Если решение устарело, создаётся
   новый ADR со статусом `accepted`, а старый получает `superseded` и ссылку.
4. ADR создаётся одновременно с изменением в `CHANGELOG.md`.
5. Шаблон: [`0000-template.md`](0000-template.md).

## Реестр

| № | Решение | Статус | Дата |
|---|---|---|---|
| [0001](0001-arhitektura-electron-i-sidecar.md) | Electron-оболочка и Python-sidecar | accepted | 2026-11-07 |
| [0002](0002-lokalnaya-rasshifrovka.md) | Локальная расшифровка через faster-whisper | accepted | 2026-11-07 |
| [0003](0003-dva-kanala-vmesto-diarizacii.md) | Два канала вместо диаризации на первом этапе | accepted | 2026-11-07 |
| [0004](0004-obshchij-audiocontext.md) | Один общий AudioContext на оба канала | accepted | 2026-11-07 |
| [0005](0005-edinyj-reestr-modelej.md) | Единый реестр моделей: локальные и облачные | accepted | 2026-11-08 |
| [0006](0006-zametki-cherez-llm.md) | Заметки через LLM с OpenAI-совместимым API | accepted | 2026-11-09 |
| [0007](0007-sborka-i-vypusk.md) | Сборка и выпуск: PyInstaller и electron-builder | accepted | 2026-11-09 |
| [0008](0008-doverie-tls-dlya-llm.md) | Проверка TLS для LLM через системное хранилище | accepted | 2026-11-09 |
| [0009](0009-fonovaya-obrabotka-i-eksport.md) | Фоновая обработка и автоэкспорт | accepted | 2026-11-10 |
| [0010](0010-gigaam-i-limit-resursov.md) | GigaAM-v3 и ограничение ресурсов расшифровки | accepted | 2026-11-11 |
| [0011](0011-api-i-audiosocket.md) | Публичный API, AudioSocket и голосовой ввод в MAI Code | accepted | 2026-11-12 |
| [0012](0012-avtozapusk-i-model-v-pamyati.md) | Автозапуск MAS и модель в памяти | accepted | 2026-11-13 |
| [0013](0013-razvertyvanie-sidecar-na-linux.md) | Развёртывание sidecar на Linux-сервере | accepted | 2026-11-14 |
| [0014](0014-pwa-v-sidecar.md) | PWA-клиент внутри sidecar | accepted | 2026-11-14 |
| [0015](0015-publichnyy-dostup-cherez-tailscale-funnel.md) | Публичный HTTPS через Tailscale Funnel | accepted | 2026-11-14 |
| [0016](0016-dostup-po-klyuchu-i-proverka-host.md) | Доступ по ключу ко всем данным и проверка Host | accepted | 2026-11-17 |
| [0017](0017-api-v2-ochered-sobytiya-vebhuki.md) | API v2: очередь заданий, события и вебхуки | accepted | 2026-11-17 |
| [0018](0018-zvonki-i-nogi.md) | Звонок как запись с двумя ногами | accepted | 2026-11-17 |
| [0019](0019-stil-mai-v-zelenom.md) | Интерфейс в стиле семьи MAI с зелёным акцентом | accepted | 2026-11-17 |
| [0020](0020-vkhod-s-telefona-po-qr.md) | Вход с телефона по QR-коду с отдельным ключом | accepted | 2026-11-18 |
| [0021](0021-korzina-audit-i-predely.md) | Корзина, срок и источники ключей, аудит, предел частоты, копия | accepted | 2026-11-18 |
| [0022](0022-zhivoy-tekst-v-okne.md) | Живой текст в окне во время записи | accepted | 2026-11-18 |
| [0023](0023-shablony-i-dlinnye-zametki.md) | Шаблоны заметок и длинные встречи по частям | accepted | 2026-11-18 |
| [0024](0024-diarizatsiya-odnogo-kanala.md) | Диаризация одного канала: отложить, план | proposed | 2026-11-18 |
| [0025](0025-sidecar-v-konteinere.md) | Sidecar в контейнере: образ без локальных моделей | proposed | 2026-11-20 |
| [0026](0026-zhivoj-tekst.md) | Живой текст повторной расшифровкой хвоста | superseded (0022) | 2026-11-08 |
| [0027](0027-trej-i-hotkej.md) | Приложение живёт в трее, запись управляется хоткеем | accepted | 2026-11-08 |
| [0028](0028-gigaam-v4-po-umolchaniyu.md) | GigaAM-v4 как модель по умолчанию | accepted | 2026-11-21 |