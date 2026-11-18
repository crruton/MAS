"""Шлюз облачной АТС: вебхук АТС → POST /api/v2/recordings в MAS (заглушка)."""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

RELAY = Path(__file__).resolve().parents[2] / "deploy" / "telephony" / "cloud-pbx-relay.py"


def load_relay():
    spec = importlib.util.spec_from_file_location("relay", RELAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_relay_forwards_mango_style_webhook():
    relay = load_relay()
    received: list[tuple[dict, dict]] = []

    class Mas(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(({k.lower(): v for k, v in self.headers.items()}, body))
            self.send_response(202)
            self.end_headers()
            self.wfile.write(b'{"recording":{"id":"x"}}')

        def log_message(self, *args):
            pass

    mas = HTTPServer(("127.0.0.1", 0), Mas)
    threading.Thread(target=mas.serve_forever, daemon=True).start()
    config = {
        "mas_url": f"http://127.0.0.1:{mas.server_address[1]}",
        "mas_key": "mas_test",
        "secret": "s3cret",
        "split": True,
        "fields": {"url": "recording.url", "id": "entry_id", "from": "from.number", "to": "to.extension", "direction": "direction"},
    }
    server = relay.serve(config, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        event = {
            "entry_id": "MToxMDE",
            "direction": "inbound",
            "from": {"number": "79001112233"},
            "to": {"extension": "101"},
            "recording": {"url": "https://records.example.ru/a.mp3"},
        }
        form = urllib.parse.urlencode({"json": json.dumps(event)}).encode()
        denied = urllib.request.Request(f"http://127.0.0.1:{port}/", data=form, method="POST")
        try:
            urllib.request.urlopen(denied)
            raise AssertionError("без секрета шлюз должен отказать")
        except urllib.error.HTTPError as error:
            assert error.code == 401
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/?secret=s3cret", data=form, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 200
        headers, body = received[0]
        assert headers["authorization"] == "Bearer mas_test"
        assert headers["idempotency-key"] == "pbx-MToxMDE"
        assert body["audio_url"] == "https://records.example.ru/a.mp3"
        assert body["source"] == "telephony" and body["split_stereo"] is True
        assert body["metadata"]["from"] == "79001112233" and body["title"] == "Звонок 79001112233"
    finally:
        server.shutdown()
        mas.shutdown()
