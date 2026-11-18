"""Звонок Asterisk в MAS в реальном времени через ARI. Рецепт B, docs/TELEPHONY.md.

Статус: не проверен с настоящим Asterisk. Нужны Asterisk 18+ с ARI и
модулем chan_audiosocket, MAS с включённым AudioSocket.

Схема:
1. Звонок попадает в Stasis(mas) из dialplan:
     same => n,Stasis(mas,inbound,${CALLERID(num)},${EXTEN})
2. Скрипт регистрирует звонок: POST /api/v2/calls → UUID ног.
3. Для каждой ноги скрипт создаёт snoop-канал (spy=in — клиент,
   spy=out — оператор) и externalMedia с encapsulation=audiosocket и
   data=<UUID ноги>. Asterisk сам подключается к AudioSocket MAS.
4. Канал звонка продолжает обычный путь (continue).
5. Закрытие сокетов завершает звонок в MAS автоматически.

Зависимость: websocket-client (pip install websocket-client).

Переменные окружения:
  ARI_URL=http://127.0.0.1:8088   ARI_USER=mas   ARI_PASSWORD=...
  MAS_URL=http://127.0.0.1:8765   MAS_KEY=mas_... (право calls:write)
  MAS_AUDIOSOCKET=127.0.0.1:9092
"""

from __future__ import annotations

import base64
import json
import os
import urllib.parse
import urllib.request

ARI_URL = os.environ.get("ARI_URL", "http://127.0.0.1:8088").rstrip("/")
ARI_AUTH = "Basic " + base64.b64encode(
    f"{os.environ.get('ARI_USER', 'mas')}:{os.environ.get('ARI_PASSWORD', '')}".encode()
).decode()
MAS_URL = os.environ.get("MAS_URL", "http://127.0.0.1:8765").rstrip("/")
MAS_KEY = os.environ.get("MAS_KEY", "")
AUDIOSOCKET = os.environ.get("MAS_AUDIOSOCKET", "127.0.0.1:9092")
APP = "mas"


def http(method: str, url: str, headers: dict, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={**headers, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def ari(method: str, path: str, **params) -> dict:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    return http(method, f"{ARI_URL}/ari{path}?{query}", {"Authorization": ARI_AUTH})


def register_call(channel: dict, args: list[str]) -> dict:
    direction, caller, exten = (list(args) + ["inbound", "", ""])[:3]
    return http(
        "POST",
        f"{MAS_URL}/api/v2/calls",
        {"Authorization": f"Bearer {MAS_KEY}", "Idempotency-Key": f"asterisk-{channel['id']}"},
        {
            "external_id": f"asterisk-{channel['id']}",
            "direction": direction or "inbound",
            "from": caller or channel.get("caller", {}).get("number", ""),
            "to": exten,
        },
    )


def attach_legs(channel_id: str, call: dict) -> None:
    uuids = call.get("audiosocket")
    if not uuids:
        print("MAS не вернул UUID AudioSocket: включите MAS_AUDIOSOCKET=on", flush=True)
        return
    for leg, spy in (("client", "in"), ("operator", "out")):
        snoop = ari("POST", f"/channels/{channel_id}/snoop", app=APP, spy=spy, appArgs=f"snoop,{leg}")
        media = ari(
            "POST",
            "/channels/externalMedia",
            app=APP,
            external_host=AUDIOSOCKET,
            encapsulation="audiosocket",
            transport="tcp",
            format="slin16",
            data=uuids[leg],
        )
        bridge = ari("POST", "/bridges", type="mixing")
        ari("POST", f"/bridges/{bridge['id']}/addChannel", channel=f"{snoop['id']},{media['id']}")


def main() -> None:
    import websocket  # pip install websocket-client

    if not MAS_KEY:
        raise SystemExit("Задайте MAS_KEY: ключ MAS с правом calls:write")
    url = ARI_URL.replace("http", "ws", 1) + f"/ari/events?app={APP}&subscribeAll=false"
    ws = websocket.create_connection(url, header=[f"Authorization: {ARI_AUTH}"])
    print("MAS ARI bridge: слушаю события", flush=True)
    while True:
        event = json.loads(ws.recv())
        if event.get("type") != "StasisStart":
            continue
        args = event.get("args", [])
        if args[:1] == ["snoop"]:
            continue  # служебные snoop-каналы
        channel = event["channel"]
        if channel.get("dialplan", {}).get("app_name") == "AudioSocket":
            continue
        try:
            call = register_call(channel, args)
            attach_legs(channel["id"], call)
            print(f"MAS: звонок {call['call']['id']} ← канал {channel['id']}", flush=True)
        except Exception as error:  # noqa: BLE001 — звонок идёт дальше без записи
            print(f"MAS: звонок {channel['id']} не подключён: {error}", flush=True)
        try:
            ari("POST", f"/channels/{channel['id']}/continue")
        except Exception as error:  # noqa: BLE001
            print(f"MAS: канал {channel['id']} не продолжен: {error}", flush=True)


if __name__ == "__main__":
    main()
