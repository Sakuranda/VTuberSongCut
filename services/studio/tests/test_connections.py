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
    (tmp_path / "recordings").mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(tmp_path / "recordings"))
    monkeypatch.setenv("SONGCUT_CODEX", "missing-program")
    monkeypatch.setenv("SONGCUT_ANTIGRAVITY", "missing-agy-program")
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    real = connections.Biliup
    monkeypatch.setattr(connections, "Biliup", lambda **kwargs: real(**kwargs, transport=httpx.MockTransport(handle)))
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
        monkeypatch.setenv("SONGCUT_BILIUP_GATEWAY_PORT", "19158")
        monkeypatch.setenv("SONGCUT_BILIUP_MANAGE_URL", "https://manage.example/")
        assert client.get("/api/connections").json()["biliup"]["manage_url"] == "https://manage.example/"
        monkeypatch.delenv("SONGCUT_BILIUP_MANAGE_URL")
        assert client.get("/api/connections").json()["biliup"]["manage_url"] == "http://testserver:19158/"
        monkeypatch.setenv("SONGCUT_BILIUP_GATEWAY_PORT", "0")
        assert client.get("/api/connections").json()["biliup"]["manage_url"] == ""
        assert client.get("/api/publishing").json()["accounts"] == [{"id":"3", "name":"账号 #3"}]
        assert client.post("/api/connections/codex/start").status_code == 422
        assert client.post("/api/connections/antigravity/start").status_code == 422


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


@pytest.mark.skipif(os.name != "posix", reason="uses shell test double")
def test_antigravity_no_browser_oauth_submit_cancel_and_logout(tmp_path, monkeypatch):
    marker = tmp_path / "agy-authed"
    exe = tmp_path / "mock-agy"
    exe.write_text(f"""#!/bin/sh
[ -z "$SONGCUT_SERVER_PASSWORD" ] || exit 9
[ "$AGY_CLI_DISABLE_AUTO_UPDATE" = "true" ] || exit 8
if [ "$1" = "login" ] && [ "$2" = "--status" ]; then
    [ -f "{marker}" ] && exit 0 || exit 1
fi
if [ "$1" = "logout" ]; then
    rm -f "{marker}"
    exit 0
fi
if [ "$1" = "login" ] && [ "$2" = "--no-browser" ]; then
    echo "Open this URL in a browser to sign in with Google:"
    echo "  https://accounts.google.com/o/oauth2/auth?client_id=test&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback"
    echo "Paste the authorization code (or full callback URL) and press Enter:"
    IFS= read -r code
    if [ "$code" = "valid-oauth-code-123" ]; then
        touch "{marker}"
        exit 0
    fi
    exit 1
fi
exit 2
""")
    exe.chmod(0o700)
    monkeypatch.setenv("SONGCUT_SERVER_PASSWORD", "should-not-be-inherited")
    monkeypatch.setenv("SONGCUT_CODEX", "missing-codex")
    monkeypatch.setenv("SONGCUT_ANTIGRAVITY", str(exe))
    monkeypatch.delenv("SONGCUT_BILIUP_URL", raising=False)
    (tmp_path / "recordings").mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(tmp_path / "recordings"))
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    cfg = Settings(tmp_path, tmp_path / "data", tmp_path / "src", tmp_path / "model")
    with TestClient(create_app(cfg)) as client:
        client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
        initial = client.get("/api/connections").json()["antigravity"]
        assert initial["installed"] and not initial["connected"] and not initial["pending"]

        started = client.post("/api/connections/antigravity/start").json()["antigravity"]
        assert started["pending"]
        assert started["url"].startswith("https://accounts.google.com/o/oauth2/auth?")

        cancelled = client.post("/api/connections/antigravity/cancel").json()["antigravity"]
        assert not cancelled["pending"] and cancelled["url"] == ""

        # Reject invalid authorization code without leaking the secret value in error output.
        client.post("/api/connections/antigravity/start")
        bad = client.post("/api/connections/antigravity/submit", json={"code": "wrong-secret-code"})
        assert bad.status_code == 422 and "wrong-secret-code" not in bad.text

        # Complete valid OAuth flow and verify logout clears connection state.
        restarted = client.post("/api/connections/antigravity/start").json()["antigravity"]
        assert restarted["pending"]
        done = client.post("/api/connections/antigravity/submit", json={"code": "valid-oauth-code-123"})
        assert done.status_code == 200 and "valid-oauth-code-123" not in done.text
        assert done.json()["antigravity"]["connected"] and not done.json()["antigravity"]["pending"]
        assert client.get("/api/publishing").json()["antigravity"] is True

        logged_out = client.post("/api/connections/antigravity/logout").json()["antigravity"]
        assert not logged_out["connected"]


@pytest.mark.skipif(os.name != "posix", reason="uses shell test double")
def test_ai_proxy_persists_masks_secret_and_passes_only_to_ai_clis(tmp_path, monkeypatch):
    proxy_seen = tmp_path / "proxy.txt"
    exe = tmp_path / "mock-agy-proxy"
    exe.write_text(f"""#!/bin/sh
if [ "$1" = "login" ] && [ "$2" = "--status" ]; then
    printf '%s' "$HTTPS_PROXY" > "{proxy_seen}"
    [ "$HTTPS_PROXY" = "http://user:topsecret@192.168.31.133:7890" ] && exit 0 || exit 1
fi
exit 1
""")
    exe.chmod(0o700)
    monkeypatch.setenv("SONGCUT_CODEX", "missing-codex")
    monkeypatch.setenv("SONGCUT_ANTIGRAVITY", str(exe))
    (tmp_path / "recordings").mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(tmp_path / "recordings"))
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    cfg = Settings(tmp_path, tmp_path / "data", tmp_path / "src", tmp_path / "model")
    with TestClient(create_app(cfg)) as client:
        client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
        assert client.put("/api/connections/proxy", json={"proxy": "not-a-valid-proxy"}).status_code == 422
        res = client.put("/api/connections/proxy", json={"proxy": "http://user:topsecret@192.168.31.133:7890"})
        assert res.status_code == 200
        assert "topsecret" not in res.text
        assert res.json()["proxy"] == "http://user:***@192.168.31.133:7890"
        assert res.json()["antigravity"]["connected"] is True
        assert proxy_seen.read_text() == "http://user:topsecret@192.168.31.133:7890"
        cleared = client.put("/api/connections/proxy", json={"proxy": ""})
        assert cleared.status_code == 200 and cleared.json()["proxy"] == ""
