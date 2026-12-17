"""A directly bound, opt-in private listener can serve the UI without a Basic challenge."""
import pytest
from fastapi.testclient import TestClient

from studio.api import create_app
from studio.config import Settings
from studio.domain import Project
from studio.server_config import ServerConfig


@pytest.fixture
def lan(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_SERVER", "1")
    monkeypatch.setenv("SONGCUT_TRUSTED_LAN", "1")
    monkeypatch.setenv("SONGCUT_HOST", "100.64.76.93")
    monkeypatch.setenv("SONGCUT_PORT", "8877")
    for key in ("SONGCUT_PUBLIC_ORIGIN", "SONGCUT_SERVER_USERNAME", "SONGCUT_SERVER_PASSWORD",
                "SONGCUT_RECORDINGS"):
        monkeypatch.delenv(key, raising=False)
    web = tmp_path / "apps/web/dist"
    web.mkdir(parents=True)
    (web / "index.html").write_text("<title>SongCut</title>", encoding="utf-8")
    return Settings(tmp_path, tmp_path / "data", tmp_path / "upstream", tmp_path / "missing.pt")


@pytest.mark.parametrize(("host", "authority"), [
    ("100.64.76.93", "100.64.76.93"), ("10.0.0.6", "10.0.0.6"),
    ("172.31.1.2", "172.31.1.2"), ("192.168.21.8", "192.168.21.8"),
    ("fd7a:115c:a1e0::1", "[fd7a:115c:a1e0::1]"),
])
def test_private_listener_serves_ui_api_and_video_without_credentials(lan, tmp_path, monkeypatch, host, authority):
    monkeypatch.setenv("SONGCUT_HOST", host)
    config = ServerConfig.load()
    origin = f"http://{authority}:8877"
    assert config.host == host and config.port == 8877 and config.allowed_origins == {origin}
    assert config.enabled and config.trusted_lan and not config.username and not config.password
    source = tmp_path / "movie.mp4"
    source.write_bytes(b"0123456789")
    app = create_app(lan)
    app.state.studio.store.create(Project(id="r", name="clip", source_name=source.name,
                                          source_file=str(source), duration_ms=1000))
    with TestClient(app, base_url=origin) as client:
        page = client.get("/")
        assert page.status_code == 200 and "www-authenticate" not in page.headers
        assert client.get("/api/projects").json()[0]["id"] == "r"
        media = client.get("/api/projects/r/media", headers={"Range": "bytes=2-5"})
        assert media.status_code == 206 and media.content == b"2345"
        session = client.get("/api/session", headers={"Origin": origin})
        assert session.status_code == 200 and session.headers["cache-control"] == "no-store"
        assert client.get("/api/session", headers={"Host": "other.example"}).status_code == 400
        assert client.get("/api/session", headers={"Origin": "https://other.example"}).status_code == 403
        body = {"name": "测试", "target_name": "主播"}
        headers = {"Origin": origin}
        assert client.post("/api/training/datasets", headers=headers, json=body).status_code == 403
        headers["x-studio-token"] = session.json()["token"]
        assert client.post("/api/training/datasets", headers=headers, json=body).status_code == 201
        headers["Origin"] = "https://other.example"
        assert client.post("/api/training/datasets", headers=headers, json=body).status_code == 403


def test_lan_does_not_bypass_manual_publishing_confirmation(lan, monkeypatch, tmp_path):
    folder = tmp_path / "recordings"
    folder.mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(folder))
    monkeypatch.setenv("SONGCUT_PUBLIC_ORIGIN", "http://100.64.76.93:8877/")
    monkeypatch.setenv("SONGCUT_SERVER_USERNAME", "unused")
    monkeypatch.setenv("SONGCUT_SERVER_PASSWORD", "ignored")
    assert ServerConfig.load().password == ""
    with TestClient(create_app(lan), base_url="http://100.64.76.93:8877") as client:
        session = client.get("/api/session").json()
        route = "/api/publishing/missing/submit"
        assert client.post(route, json={"revision": 1, "confirmed": True}).status_code == 403
        client.headers["x-studio-token"] = session["token"]
        assert client.post(route, json={"revision": 1}).status_code == 422
        response = client.post(route, json={"revision": 1, "confirmed": False})
        assert response.status_code == 422 and "人工确认" in response.json()["detail"]


@pytest.mark.parametrize("host", [None, "", "0.0.0.0", "::", "*", "100.63.255.255", "100.128.0.1",
                                 "172.32.0.1", "example.org", "192.168.0.0/24", "8.8.8.8",
                                 "2001:db8::1", "::ffff:0.0.0.0", "localhost", "127.0.0.1"])
def test_lan_requires_one_explicit_private_address(lan, monkeypatch, host):
    if host is None:
        monkeypatch.delenv("SONGCUT_HOST")
    else:
        monkeypatch.setenv("SONGCUT_HOST", host)
    with pytest.raises(ValueError, match="SONGCUT_HOST"):
        ServerConfig.load()


@pytest.mark.parametrize("origin", ["http://100.64.76.93:8765", "http://192.168.2.1:8877",
                                    "http://example.org:8877", "*", "http://100.64.76.93:8877/path"])
def test_lan_origin_must_match_the_listener(lan, monkeypatch, origin):
    monkeypatch.setenv("SONGCUT_PUBLIC_ORIGIN", origin)
    with pytest.raises(ValueError, match="SONGCUT_PUBLIC_ORIGIN"):
        ServerConfig.load()


def test_explicit_lan_mode_does_not_change_desktop_or_basic_defaults(lan, monkeypatch):
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    with pytest.raises(ValueError, match="Non-loopback"):
        ServerConfig.load()
    monkeypatch.setenv("SONGCUT_HOST", "127.0.0.1")
    assert ServerConfig.load() == ServerConfig(port=8877)
    monkeypatch.setenv("SONGCUT_SERVER", "1")
    monkeypatch.setenv("SONGCUT_HOST", "100.64.76.93")
    for flag in ("0", "yes", "true"):
        monkeypatch.setenv("SONGCUT_TRUSTED_LAN", flag)
        with pytest.raises(ValueError, match="SONGCUT_SERVER_USERNAME"):
            ServerConfig.load()


def test_multiple_explicit_private_listeners_serve_both_lan_and_tailscale(lan, monkeypatch):
    monkeypatch.setenv("SONGCUT_HOST", "100.64.76.93, 192.168.31.41")
    cfg = ServerConfig.load()
    assert cfg.listen_hosts == ("100.64.76.93", "192.168.31.41")
    assert cfg.allowed_origins == {"http://100.64.76.93:8877", "http://192.168.31.41:8877"}
    app = create_app(lan)
    for origin in ("http://100.64.76.93:8877", "http://192.168.31.41:8877"):
        with TestClient(app, base_url=origin) as client:
            res = client.get("/api/session", headers={"Origin": origin})
            assert res.status_code == 200
            assert client.get("/api/session", headers={"Origin": "http://192.168.31.99:8877"}).status_code == 403
    monkeypatch.setenv("SONGCUT_HOST", "100.64.76.93,0.0.0.0")
    with pytest.raises(ValueError, match="SONGCUT_HOST"):
        ServerConfig.load()
