"""Шлюз облачной АТС → MAS. Рецепт C, docs/TELEPHONY.md.

Облачная АТС (Mango Office, Zadarma, UIS и другие) сообщает о готовой записи
разговора своим вебхуком. Шлюз принимает вебхук, достаёт ссылку на запись и
метаданные и создаёт запись в MAS по ссылке (audio_url).

Статус: проверен тестом на заглушках АТС и MAS
(sidecar/tests/test_telephony_relay.py). С настоящими АТС не проверен:
формат вебхука у каждой АТС свой, поля задаются переменными окружения.

Запуск (только стандартная библиотека Python 3.10+):
  MAS_URL=http://127.0.0.1:8765 MAS_KEY=mas_... RELAY_SECRET=... \\
    python deploy/telephony/cloud-pbx-relay.py

Переменные:
  RELAY_PORT=8790             порт шлюза (слушает 127.0.0.1, наружу — через прокси с TLS)
  RELAY_SECRET=...            общий секрет: АТС передаёт его в ?secret= или X-Relay-Secret
  FIELD_URL=record_url        поле со ссылкой на запись (вложенные — через точку: data.record.url)
  FIELD_ID=call_id            идентификатор звонка в АТС
  FIELD_FROM=from             номер звонящего
  FIELD_TO=to                 номер или внутренний номер оператора
  FIELD_DIRECTION=direction   направление
  SPLIT_STEREO=1              запись стерео: оператор слева, клиент справа

В MAS задайте MAS_FETCH_ALLOW с хостом, где АТС хранит записи.
"""

from __future__ import annotations

import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def settings() -> dict:
    return {
        "mas_url": os.environ.get("MAS_URL", "http://127.0.0.1:8765").rstrip("/"),
        "mas_key": os.environ.get("MAS_KEY", ""),
        "secret": os.environ.get("RELAY_SECRET", ""),
        "split": os.environ.get("SPLIT_STEREO", "0") == "1",
        "fields": {
            "url": os.environ.get("FIELD_URL", "record_url"),
            "id": os.environ.get("FIELD_ID", "call_id"),
            "from": os.environ.get("FIELD_FROM", "from"),
            "to": os.environ.get("FIELD_TO", "to"),
            "direction": os.environ.get("FIELD_DIRECTION", "direction"),
        },
    }


def pick(data: dict, path: str):
    value = data
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def parse_body(raw: bytes, content_type: str) -> dict:
    if "json" in content_type:
        return json.loads(raw or b"{}")
    form = {key: values[-1] for key, values in urllib.parse.parse_qs(raw.decode("utf-8", "replace")).items()}
    # Mango Office присылает JSON внутри поля формы json.
    if "json" in form:
        try:
            return json.loads(form["json"])
        except json.JSONDecodeError:
            pass
    return form


def build_request(event: dict, config: dict) -> tuple[dict, str] | None:
    fields = config["fields"]
    url = pick(event, fields["url"])
    call_id = str(pick(event, fields["id"]) or "")
    if not url or not call_id:
        return None
    direction = str(pick(event, fields["direction"]) or "inbound")
    if direction not in ("inbound", "outbound", "internal"):
        direction = "inbound"
    caller = str(pick(event, fields["from"]) or "")
    callee = str(pick(event, fields["to"]) or "")
    who = caller if direction != "outbound" else callee
    body = {
        "audio_url": str(url),
        "source": "telephony",
        "external_id": f"pbx-{call_id}"[:200],
        "title": f"Звонок {who}".strip(),
        "metadata": {"direction": direction, "from": caller, "to": callee, "pbx_call_id": call_id},
        "speakers": {"mic": "Оператор", "system": "Клиент"},
        "split_stereo": config["split"],
    }
    return body, f"pbx-{call_id}"


def to_mas(event: dict, config: dict) -> tuple[int, str]:
    built = build_request(event, config)
    if built is None:
        return 400, "нет ссылки на запись или идентификатора звонка"
    body, key = built
    request = urllib.request.Request(
        f"{config['mas_url']}/api/v2/recordings",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {config['mas_key']}", "Content-Type": "application/json", "Idempotency-Key": key},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except urllib.error.URLError as error:
        return 502, f"MAS недоступен: {error.reason}"


def make_handler(config: dict):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            provided = self.headers.get("X-Relay-Secret") or (query.get("secret") or [""])[0]
            if not config["secret"] or not hmac.compare_digest(provided, config["secret"]):
                self.send_response(401)
                self.end_headers()
                return
            raw = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1024 * 1024))
            try:
                event = parse_body(raw, self.headers.get("Content-Type", ""))
                status, text = to_mas(event, config)
            except (ValueError, json.JSONDecodeError) as error:
                status, text = 400, str(error)
            # АТС повторяет вебхук при ошибке. 5xx — повторить, 4xx — нет.
            code = 200 if status in (200, 201, 202) else (502 if status >= 500 else 400)
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"mas_status": status, "detail": text[:500]}, ensure_ascii=False).encode())

        def log_message(self, fmt, *args):
            print("relay:", fmt % args, flush=True)

    return Handler


def serve(config: dict, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(config))


def main() -> None:
    config = settings()
    if not config["mas_key"] or not config["secret"]:
        raise SystemExit("Задайте MAS_KEY и RELAY_SECRET")
    port = int(os.environ.get("RELAY_PORT", "8790"))
    server = serve(config, port)
    print(f"Шлюз АТС → MAS: http://127.0.0.1:{port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
