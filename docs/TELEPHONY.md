# Подключение телефонии

Актуально на 2026-11-17. MAS 0.3.0.

MAS не звонит сам. АТС отдаёт MAS звук разговора, а MAS расшифровывает его,
собирает заметки и сообщает о готовности. Справочник API —
[API-V2.md](API-V2.md), решение — [ADR 0018](adr/0018-zvonki-i-nogi.md).

## Какой путь выбрать

| Ваша АТС | Рецепт | Текст во время звонка | Состояние |
|---|---|---|---|
| Asterisk, нужен простой путь | A. MixMonitor + `mas-upload.sh` | нет, после звонка | проверен против MAS, без живого Asterisk |
| Asterisk 18+, нужен живой текст | B. ARI + AudioSocket | да | не проверен |
| FreeSWITCH | WebSocket ноги (`mod_audio_stream`) | да | не проверен, см. ниже |
| Облачная АТС (Mango Office, UIS, Zadarma) | C. Шлюз вебхука + `audio_url` | нет | проверен на заглушках |
| Софтфон на компьютере оператора | Окно MAS: микрофон + системный звук | нет | работает с 0.2.0 |

## Подготовка MAS

1. Создайте ключ сервиса с нужными правами. Главный токен не отдавайте в АТС.

   ```bash
   TOKEN=$(sudo cat /var/lib/mas/api-token)
   curl -s http://127.0.0.1:8765/api/v2/keys \
     -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"name":"asterisk","scopes":["recordings:write","calls:write"]}'
   ```

   Ответ содержит `key` один раз. Сохраните его в настройках АТС.

2. Подпишитесь на готовые расшифровки (необязательно):

   ```bash
   curl -s http://127.0.0.1:8765/api/v2/webhooks \
     -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"url":"https://crm.example.ru/mas-hook","events":["recording.completed","note.ready"]}'
   ```

   Сохраните `secret`: им проверяется подпись `X-MAS-Signature`.

3. Если MAS и АТС на разных машинах, оставьте MAS на `127.0.0.1` и
   пробросьте порт туннелем SSH или WireGuard. AudioSocket не имеет
   аутентификации: не открывайте порт 9092 в сеть.

## Рецепт A. Asterisk: запись после звонка

MixMonitor пишет каждую ногу в свой файл. После звонка скрипт отправляет оба
файла в MAS как каналы `mic` (оператор) и `system` (клиент).

1. Скопируйте файлы:

   ```bash
   sudo install -m 0755 deploy/telephony/asterisk/mas-upload.sh /usr/local/bin/mas-upload.sh
   sudo install -d -o asterisk -g asterisk /var/spool/asterisk/mas
   sudo cp deploy/telephony/asterisk/extensions-mas.conf.example /etc/asterisk/extensions-mas.conf
   ```

2. Создайте `/etc/mas/telephony.env` (права 0600, владелец `asterisk`):

   ```bash
   MAS_URL=http://127.0.0.1:8765
   MAS_KEY=mas_...
   MAS_SPOOL=/var/spool/asterisk/mas
   ```

3. Подключите подпрограмму в своём контексте перед `Dial()`:

   ```
   #include extensions-mas.conf

   [from-pstn]
   exten => _X.,1,Gosub(mas-record,s,1(inbound,${CALLERID(num)},${EXTEN}))
    same => n,Dial(PJSIP/101)
   ```

4. Запишите звуковой файл `custom/call-recorded` с фразой «Разговор
   записывается». Без предупреждения запись разговора может нарушать закон.
5. Перезагрузите dialplan: `asterisk -rx "dialplan reload"`.

Что проверено: скрипт `mas-upload.sh` отправил два WAV 8 кГц в MAS, запись
получила `source=telephony`, `external_id=asterisk-<uniqueid>`, два канала и
подписи «Оператор/Клиент». Повтор с тем же `Idempotency-Key` не создаёт
вторую запись. Живой Asterisk не проверялся.

## Рецепт B. Asterisk: текст во время звонка (ARI)

1. Включите ARI (`/etc/asterisk/ari.conf`) и HTTP (`http.conf`).
2. Включите в MAS AudioSocket: `MAS_AUDIOSOCKET=on`.
3. Установите зависимость и запустите мост:

   ```bash
   pip install websocket-client
   ARI_USER=mas ARI_PASSWORD=... MAS_KEY=mas_... \
     python3 deploy/telephony/asterisk/mas_ari_bridge.py
   ```

4. Направьте звонок в приложение Stasis:

   ```
   exten => _X.,1,Stasis(mas,inbound,${CALLERID(num)},${EXTEN})
    same => n,Dial(PJSIP/101)
   ```

Мост регистрирует звонок (`POST /api/v2/calls`), создаёт для каждой ноги
snoop-канал и `externalMedia` с `encapsulation=audiosocket` и UUID ноги.
Asterisk подключается к AudioSocket MAS сам. Когда оба сокета закрываются,
MAS через 5 секунд завершает звонок и ставит расшифровку.

**Не проверено** с настоящим Asterisk. Проверено: AudioSocket MAS принимает
две ноги по выданным UUID и собирает одну запись с двумя каналами
(`sidecar/tests/test_api_v2.py::test_call_over_audiosocket`).

## Рецепт C. Облачная АТС: шлюз вебхука

Облачные АТС записывают разговор сами и присылают вебхук со ссылкой.

1. В MAS разрешите хост с записями: `MAS_FETCH_ALLOW=records.example.ru`.
2. Запустите шлюз за обратным прокси с TLS:

   ```bash
   MAS_KEY=mas_... RELAY_SECRET=$(openssl rand -hex 16) \
   FIELD_URL=recording.url FIELD_ID=entry_id FIELD_FROM=from.number FIELD_TO=to.extension \
   SPLIT_STEREO=1 python3 deploy/telephony/cloud-pbx-relay.py
   ```

3. В кабинете АТС укажите адрес шлюза с секретом:
   `https://relay.example.ru/?secret=<RELAY_SECRET>`.

Поля `FIELD_*` задают, где в вебхуке АТС лежат ссылка, идентификатор и
номера. Шлюз понимает JSON и форму с полем `json` (так шлёт Mango Office).
Повтор вебхука не создаёт дубль: `Idempotency-Key = pbx-<id звонка>`.

Ограничение Mango Office: ссылка на запись требует подписанного запроса к
API Mango. Шлюз этого не умеет. Адаптер Mango — задача TEL-8 в
[бэклоге](BACKLOG.md).

## FreeSWITCH

Модуль `mod_audio_stream` отправляет звук канала в WebSocket. Используйте
адреса из ответа `POST /api/v2/calls` (`stream.operator`, `stream.client`)
и добавьте `&token=<ключ>&sample_rate=8000`. Формат — PCM16 моно. Рецепт не
проверен.

## Проверка без АТС

Звонок из двух ног через WebSocket — тест
`sidecar/tests/test_api_v2.py::test_call_over_websocket_two_legs`. Вручную:

```bash
python3 - <<'PY'
import json, math, struct, urllib.request
from websocket import create_connection  # pip install websocket-client
KEY = "mas_..."
req = urllib.request.Request("http://127.0.0.1:8765/api/v2/calls", data=b'{"from":"+79000000000"}',
    headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
call = json.load(urllib.request.urlopen(req))
tone = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / 8000))) for i in range(8000))
for leg in ("operator", "client"):
    ws = create_connection(call["stream"][leg] + f"&token={KEY}")
    print(ws.recv()); ws.send_binary(tone); ws.send('{"type":"stop"}'); print(ws.recv()); ws.close()
print("Звонок:", call["call"]["id"])
PY
```

## События для CRM

| Событие | Когда использовать |
|---|---|
| `call.started` | показать оператору карточку «идёт запись» и `consent_notice` — напоминание предупредить клиента |
| `call.ended` | закрыть карточку |
| `recording.completed` | забрать текст: `GET /api/v2/recordings/{id}/transcript?format=txt` |
| `note.ready` | забрать заметки: `GET /api/v2/recordings/{id}/note` |
| `recording.failed` | сообщить администратору |

`external_id` в событии — идентификатор звонка в АТС. По нему CRM находит
свою карточку.
