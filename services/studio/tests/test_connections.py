import json
import os
from pathlib import Path
import time
from fastapi.testclient import TestClient
import httpx
import pytest

from studio import connections
from studio.api import create_app
from studio.config import Settings


def test_login_replacement_preserves_previous_credentials_and_refresh(tmp_path, monkeypatch):
    account = []
    def handle(request):
        if request.url.path == "/v1/users/login":
            assert request.method == "POST"
            if json.loads(request.content)["password"] != "private-value":
                return httpx.Response(401)
            return httpx.Response(200, headers={"Set-Cookie": "session=mock; Path=/"})
        if "session=mock" not in request.headers.get("Cookie", ""):
            return httpx.Response(401)
        if request.url.path == "/v1/me":
            return httpx.Response(200, json={"permissions": ["upload.submit","account.manage","file.view","template.edit"]})
        assert request.url.path == "/v1/users"
        return httpx.Response(200, json=account)

    monkeypatch.setenv("SONGCUT_BILIUP_URL", "http://test.invalid")
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(tmp_path))
    monkeypatch.setenv("SONGCUT_CODEX", "missing-program")
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    real = connections.Biliup
    monkeypatch.setattr(connections, "Biliup", lambda login: real(login=login, transport=httpx.MockTransport(handle)))
    cfg = Settings(tmp_path, tmp_path/"data", tmp_path/"src", tmp_path/"model")
    with TestClient(create_app(cfg)) as client:
        client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
        path = "/api/connections/biliup"
        body = {"username": "studio", "password": "private-value"}
        malformed = client.put(path, json={"password": body["password"]})
        assert malformed.status_code == 422 and "private-value" not in malformed.text
        result = client.put(path, json=body)
        assert result.status_code == 200 and "private-value" not in result.text
        assert result.json()["biliup"]["connected"]
        assert not client.get("/api/publishing").json()["ready"]
        file = cfg.data/"biliup-login.json"
        if os.name == "posix":
            assert file.stat().st_mode & 0o777 == 0o600
        bad = client.put(path, json={**body, "password":"incorrect"})
        assert bad.status_code == 422 and json.loads(file.read_text()) == body
        account.append({"id": 3, "platform": "bilibili-cookies", "value": "secret"})
        assert client.get("/api/connections").json()["biliup"]["connected"]
        assert client.get("/api/publishing").json()["accounts"] == [{"id":"3", "name":"账号 #3"}]
        assert client.post("/api/connections/codex/start").status_code == 422


@pytest.mark.skipif(os.name != "posix", reason="uses shell test double")
def test_local_device_flow_and_cancel_clear_the_code(tmp_path, monkeypatch):
    exe = tmp_path/"mock"
    exe.write_text("""#!/bin/sh
[ -z "$SONGCUT_SERVER_PASSWORD" ] || exit 9
[ "$2" = --device-auth ] || exit 1
echo 'https://auth.openai.com/codex/device'
echo 'ABCD-EFGH'
exec sleep 20
""")
    exe.chmod(0o700)
    monkeypatch.setenv("SONGCUT_SERVER_PASSWORD", "should-not-be-inherited")
    monkeypatch.setenv("SONGCUT_CODEX", str(exe))
    monkeypatch.delenv("SONGCUT_BILIUP_URL", raising=False)
    port = connections.Connections(tmp_path)
    try:
        assert port.start()["codex"]["pending"]
        for _ in range(100):
            if port.view()["codex"]["code"]:
                break
            time.sleep(.02)
        assert port.view()["codex"]["code"] == "ABCD-EFGH"
        assert port.view()["codex"]["url"] == "https://auth.openai.com/codex/device"
        state = port.cancel()["codex"]
        assert not state["pending"] and not state["code"] and not state["url"]
    finally:
        port.close()
