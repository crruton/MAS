"""Клиенты Python и JavaScript против настоящего HTTP-сервера MAS (заглушка модели)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from mas_sidecar import processing
from mas_sidecar.server import create_app

from test_api_v2 import FakePool, FakeProvider, wav_bytes

ROOT = Path(__file__).resolve().parents[2]


def load_client():
    spec = importlib.util.spec_from_file_location("mas_client", ROOT / "clients" / "python" / "mas_client.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(processing, "create_provider", lambda *a, **k: FakeProvider())
    app = create_app(tmp_path)
    app.state.pool = FakePool()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not instance.started and time.monotonic() < deadline:
        time.sleep(0.05)
    token = (tmp_path / "api-token").read_text().strip()
    yield f"http://127.0.0.1:{port}", token, tmp_path
    instance.should_exit = True
    thread.join(5)


def test_python_client_end_to_end(server):
    base, token, tmp_path = server
    module = load_client()
    mas = module.MasClient(base, key=token, retries=1)
    assert mas.health()["api"] == 2
    audio = tmp_path / "call.wav"
    audio.write_bytes(wav_bytes(1.0))
    created = mas.upload(audio, source="telephony", external_id="pbx-1", metadata={"from": "+7"}, idempotency_key="pbx-1")
    again = mas.upload(audio, source="telephony", idempotency_key="pbx-1")
    assert created["recording"]["id"] == again["recording"]["id"]
    done = mas.wait(created["recording"]["id"], timeout=20, interval=0.1)
    assert done["status"] == "done"
    assert "Собеседник: тестовая речь" in mas.transcript(done["id"], format="txt")
    assert [item["id"] for item in mas.recordings(source="telephony")] == [done["id"]]
    assert mas.search("тестовая")
    mas.delete(done["id"])
    assert list(mas.recordings()) == []
    mas.restore(done["id"])
    with pytest.raises(module.MasError) as error:
        mas.recording("nope")
    assert error.value.status == 404 and error.value.code == "not_found"
    signature_ok = module.MasClient.verify_webhook("s", b"x", str(int(time.time())), "sha256=0")
    assert signature_ok is False


@pytest.mark.skipif(shutil.which("node") is None, reason="нет Node.js")
def test_js_client_end_to_end(server, tmp_path):
    base, token, data_dir = server
    script = tmp_path / "run.mjs"
    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_bytes(1.0))
    client_path = (ROOT / "clients" / "js" / "mas-client.mjs").as_uri()
    script.write_text(
        f"""
import {{ readFileSync }} from 'node:fs';
import {{ MasClient, MasError }} from '{client_path}';
const mas = new MasClient({{ baseUrl: {json.dumps(base)}, key: {json.dumps(token)}, retries: 1 }});
const out = {{}};
out.health = (await mas.health()).api;
const {{ recording }} = await mas.upload(new Blob([readFileSync({json.dumps(str(wav))})]), {{ filename: 'a.wav', source: 'api' }});
const done = await mas.wait(recording.id, {{ intervalMs: 100, timeoutMs: 20000 }});
out.status = done.status;
out.srt = (await mas.transcript(done.id, 'srt')).includes('-->');
out.list = [];
for await (const item of mas.recordings()) out.list.push(item.id);
try {{ await mas.recording('nope'); }} catch (error) {{ out.err = error instanceof MasError ? error.code : String(error); }}
console.log(JSON.stringify(out));
""",
        encoding="utf-8",
    )
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out == {"health": 2, "status": "done", "srt": True, "list": [out["list"][0]], "err": "not_found"}
