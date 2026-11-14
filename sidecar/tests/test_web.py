"""Тесты PWA-клиента: страница отдаётся с того же адреса, что и API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from mas_sidecar.server import create_app


def test_pwa_shell_is_served(tmp_path) -> None:
    response = TestClient(create_app(tmp_path)).get("/app/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "manifest.webmanifest" in response.text
    assert "app.js" in response.text


def test_manifest_has_json_type(tmp_path) -> None:
    response = TestClient(create_app(tmp_path)).get("/app/manifest.webmanifest")
    assert response.status_code == 200
    assert "manifest+json" in response.headers["content-type"]
    assert response.json()["short_name"] == "MAS"


def test_root_redirects_to_pwa(tmp_path) -> None:
    client = TestClient(create_app(tmp_path), follow_redirects=False)
    response = client.get("/")
    assert response.status_code in (307, 308)
    assert response.headers["location"] == "/app/"
