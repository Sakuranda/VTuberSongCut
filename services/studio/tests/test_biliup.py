import json
from pathlib import Path
import time
from types import SimpleNamespace

import httpx
import pytest

from studio.biliup import Biliup, BiliupSubmissionUnknown


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    root.mkdir()
    raw = root
    root = tmp_path / "staging"
    root.mkdir()
    data = tmp_path / "studio"
    video, cover = data / "exports/歌.mp4", data / "publishing/封面.png"
    video.parent.mkdir(parents=True)
    cover.parent.mkdir()
    monkeypatch.setenv("SONGCUT_DATA", str(data))
    monkeypatch.setenv("SONGCUT_PUBLISH_STAGING", str(root))
    video.write_bytes(b"reviewed video")
    cover.write_bytes(b"reviewed cover")
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(raw))
    monkeypatch.setenv("SONGCUT_BILIUP_URL", "http://biliup.invalid:19159/")
    monkeypatch.setenv("SONGCUT_BILIUP_USERNAME", "web-user")
    monkeypatch.setenv("SONGCUT_BILIUP_PASSWORD", "web-password")
    monkeypatch.delenv("SONGCUT_BILIUP_COOKIE_FILE", raising=False)
    monkeypatch.delenv("SONGCUT_BILIUP_WORKDIR", raising=False)
    site = SimpleNamespace(
        root=root, requests=[], overrides={}, permissions=["upload.submit", "file.view", "template.edit", "account.manage"],
        rows=[dict(platform="bilibili-cookies", id=7, name="secret-path", value="secret-path")],
        options=dict(video=video, cover=cover, title="声入人心 100%", description="50% off", tags=["翻唱", "歌回"],
                     tid=31, scheduled_at=int(time.time()) + 86400, account="7", source="https://live.example/one"),
    )

    def handle(request):
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        site.requests.append((request.method, path))
        if path in site.overrides:
            return site.overrides[path](request)
        if path == "/v1/users/login":
            assert request.method == "POST" and body == dict(username="web-user", password="web-password")
            return httpx.Response(200, headers={"Set-Cookie": "session=ok; Path=/"})
        if request.headers.get("Cookie") != "session=ok":
            return httpx.Response(401)
        if path == "/v1/me":
            return httpx.Response(200, json={"username": "web-user", "permissions": site.permissions})
        if path == "/v1/users":
            return httpx.Response(200, json=site.rows)
        if path == "/v1/users/7":
            return httpx.Response(200, json={"code": 0, "data": {"name": "secret-account"}})
        if path == "/v1/videos":
            return httpx.Response(200, json=[{"name": p.name} for p in root.glob("*.mp4")])
        if path == "/v1/upload/streamers":
            assert request.method == "POST"
            site.template = body
            return httpx.Response(200, json={**body, "id": 12, "user_cookie": "secret-path"})
        if path == "/v1/uploads":
            assert request.method == "POST"
            site.upload = body
            return httpx.Response(200, json={"task_id": "queue-5", "unused": "secret"})
        pytest.fail(f"Unexpected request {path}")

    site.transport = httpx.MockTransport(handle)
    site.api = Biliup(transport=site.transport)
    yield site
    site.api.close()


def test_source_replaced_during_login_is_not_copied(site):
    raw = site.api.root / "raw.mp4"
    raw.write_bytes(b"raw")

    def swap(request):
        video = site.options["video"]
        video.unlink()
        video.symlink_to(raw)
        return httpx.Response(200, json={"data": {"name": "account"}})

    site.overrides["/v1/users/7"] = swap
    with pytest.raises(ValueError):
        site.api.submit(**site.options)
    assert not list(site.root.iterdir())
    assert raw.read_bytes() == b"raw"


def test_single_mount_requires_opt_in_and_never_replaces_files(site, monkeypatch):
    monkeypatch.delenv("SONGCUT_PUBLISH_STAGING")
    monkeypatch.delenv("SONGCUT_BILIUP_CREATE_ONLY", raising=False)
    api = Biliup(transport=site.transport)
    raw = api.root / "original.mp4"
    raw.write_bytes(b"raw")
    before = raw.stat()
    site.overrides["/v1/videos"] = lambda _: httpx.Response(
        200, json=[{"name": p.name} for p in api.root.glob("*.mp4")])
    try:
        with pytest.raises(ValueError, match="SONGCUT_PUBLISH_STAGING"):
            api.submit(**site.options)
        monkeypatch.setenv("SONGCUT_BILIUP_CREATE_ONLY", "1")
        with pytest.raises(ValueError):
            api.submit(**{**site.options, "video": raw})
        assert not site.requests and list(api.root.iterdir()) == [raw]
        assert api.submit(**site.options)["status"] == "queued"
        movie = api.root / site.upload["files"][0]
        assert movie.read_bytes() == b"reviewed video"
        assert (api.root / Path(site.template["cover_path"]).name).read_bytes() == b"reviewed cover"
        monkeypatch.setattr("studio.biliup.uuid4", lambda: SimpleNamespace(hex="collision"))
        collision = api.root / "songcut-publish-collision.mp4"
        collision.write_bytes(b"existing")
        with pytest.raises(RuntimeError):
            api.submit(**site.options)
        assert collision.read_bytes() == b"existing"
        assert site.requests.count(("POST", "/v1/uploads")) == 1
        assert raw.stat().st_ino == before.st_ino and raw.read_bytes() == b"raw"
        api.staging = api.root
        with pytest.raises(ValueError, match="重叠"):
            api.submit(**site.options)
    finally:
        api.close()


def test_status_reuses_web_session_and_does_not_expose_credentials(site):
    for _ in range(2):
        result = site.api.status()
        assert result["ready"] and result["accounts"] == [{"id": "7", "name": "账号 #7"}]
        assert "secret" not in str(result) and "web-" not in str(result)
    assert [path for method, path in site.requests if method == "POST"] == ["/v1/users/login"]
    assert not list(site.root.iterdir())


def test_legacy_review_video_and_named_backup_are_scoped(site, monkeypatch, tmp_path):
    from studio.media_ownership import publish_source
    from studio.publishing import render_reason

    ident = "a" * 32
    data = site.api.data
    folder = data / "publishing" / ident
    folder.mkdir()
    video, cover = folder / "video.mp4", folder / "cover.jpg"
    video.write_bytes(b"review")
    cover.write_bytes(b"cover")
    draft = {"id": ident, "_video": str(video)}
    assert render_reason(draft, None, None, data) == ""
    assert render_reason(dict(draft, id="b" * 32), None, None, data) == "unmanaged_video"
    with pytest.raises(ValueError):
        site.api.submit(**{**site.options, "video": video})
    named, backup = data / "named", tmp_path / "backup" / "named"
    for parent in (named, backup):
        parent.mkdir(parents=True)
        (parent / "review.mp4").hardlink_to(video)
    monkeypatch.delenv("SONGCUT_NAMED_BACKUP", raising=False)
    with pytest.raises(ValueError, match="硬链接"):
        publish_source(data, video, draft_id=ident)
    monkeypatch.setenv("SONGCUT_NAMED_BACKUP", str(named))
    with pytest.raises(ValueError, match="硬链接"):
        publish_source(data, video, draft_id=ident)
    monkeypatch.setenv("SONGCUT_NAMED_BACKUP", str(backup))
    with pytest.raises(ValueError):
        publish_source(data, backup / "review.mp4", draft_id=ident)
    assert site.api.submit(**{**site.options, "video": video, "cover": cover})["status"] == "queued"
    assert (site.root / site.upload["files"][0]).read_bytes() == b"review"
    assert (backup / "review.mp4").stat().st_nlink == 3
    (site.api.root / "unexpected.mp4").hardlink_to(video)
    with pytest.raises(ValueError, match="硬链接"):
        publish_source(data, video, draft_id=ident)


def test_named_backup_cannot_authorize_raw_aliases(site, monkeypatch):
    from studio.media_ownership import publish_source

    folder = site.api.root / "named"
    folder.mkdir()
    video = site.options["video"]
    (folder / "raw.mp4").hardlink_to(video)
    monkeypatch.setenv("SONGCUT_NAMED_BACKUP", str(folder))
    with pytest.raises(ValueError, match="重叠"):
        publish_source(site.api.data, video)


@pytest.mark.parametrize("kind", ["raw", "symlink", "hardlink", "cover", "staging", "outside"])
def test_submission_never_stages_unmanaged_media(site, kind, tmp_path):
    from studio.song_titles import link_video

    raw = site.api.root / "original.mp4"
    raw.write_bytes(b"original")
    video = site.options["video"]
    if kind == "raw":
        site.options["video"] = raw
    elif kind in {"symlink", "hardlink"}:
        video.unlink()
        (video.symlink_to if kind == "symlink" else video.hardlink_to)(raw)
    elif kind == "cover":
        cover = site.options["cover"]
        cover.unlink()
        cover.symlink_to(raw)
    elif kind == "staging":
        site.api.staging = tmp_path / "alias"
        site.api.staging.symlink_to(site.api.root, target_is_directory=True)
    else:
        site.options["video"] = tmp_path / "outside.mp4"
        site.options["video"].write_bytes(b"other")
    before = raw.stat()
    with pytest.raises(ValueError):
        site.api.submit(**site.options)
    if kind not in {"cover", "staging"}:
        try:
            assert link_video(site.api.data, {"_video": str(site.options["video"]), "title": "test"}) is None
        except ValueError:
            pass
        assert not (site.api.data / "named").exists()
    assert not site.requests and not list(site.root.iterdir())
    assert raw.read_bytes() == b"original" and raw.stat().st_nlink == before.st_nlink
    assert list(site.api.root.iterdir()) == [raw]


def test_login_with_cookie_file(site, tmp_path, monkeypatch):
    session = tmp_path / "session"
    session.write_text("session=ok\n")
    monkeypatch.setenv("SONGCUT_BILIUP_COOKIE_FILE", str(session))
    api = Biliup(transport=site.transport)
    try:
        assert api.status()["ready"]
        session.write_text("session=expired")
        assert not api.status()["ready"]
        assert all(method == "GET" for method, _ in site.requests)
    finally:
        api.close()


def test_status_handles_disabled_insufficient_permissions_and_unregistered(site):
    site.rows.clear()
    assert "添加" in site.api.status()["message"]
    site.permissions.remove("account.manage")
    assert "权限" in site.api.status()["message"]
    site.api.url = ""
    assert not site.api.status()["ready"]


def test_bad_login_is_not_retried_or_reflected(site):
    site.overrides["/v1/users/login"] = lambda request: httpx.Response(401, text="secret")
    status = site.api.status()
    assert not status["ready"] and not status["accounts"] and "secret" not in str(status)
    assert site.requests == [("GET", "/v1/me"), ("POST", "/v1/users/login")]
    site.api.url = "http://user:secret@biliup.invalid"
    status = site.api.status()
    assert not status["ready"] and "secret" not in str(status) and len(site.requests) == 2


def test_reviewed_submission_is_queued_with_exact_media_and_absolute_time(site):
    result = site.api.submit(**site.options)
    assert result["status"] == "queued" and result["task_id"] == "queue-5" and result["template_id"] == 12
    assert "secret" not in json.dumps(result) and "web-" not in str(result)
    name = site.template["template_name"]
    assert name.startswith("songcut-publish-")
    assert site.template == dict(
        template_name=name, user_cookie="account:7", uploader="biliup-rs", copyright=2,
        copyright_source="https://live.example/one", tid=31, tags=["翻唱", "歌回"],
        title="声入人心 100%%", description="50%% off", dtime=site.options["scheduled_at"],
        cover_path=f"/opt/{name}.png",
    )
    assert site.upload == {"files": [name + ".mp4"], "template_id": 12}
    site.options["video"].write_bytes(b"next edit")
    site.options["cover"].unlink()
    assert (site.root / (name + ".mp4")).read_bytes() == b"reviewed video"
    assert (site.root / (name + ".png")).read_bytes() == b"reviewed cover"


def test_original_immediate_and_custom_container_mount(site, monkeypatch):
    monkeypatch.setenv("SONGCUT_BILIUP_WORKDIR", "/data/recordings")
    api = Biliup(transport=site.transport)
    try:
        site.options.update(scheduled_at=None, copyright=1)
        api.submit(**site.options)
        assert site.template["dtime"] is None and site.template["copyright_source"] == ""
        assert Path(site.template["cover_path"]).parent == Path("/data/recordings")
    finally:
        api.close()


@pytest.mark.parametrize("edit", [
    dict(title=""), dict(title="{title}"), dict(title="字" * 81), dict(source=""), dict(tags=[]),
    dict(scheduled_at=60), dict(account="account:other"), dict(tid=0),
])
def test_invalid_metadata_does_not_enqueue_or_stage(site, edit):
    with pytest.raises(ValueError):
        site.api.submit(**{**site.options, **edit})
    assert not list(site.root.iterdir())
    assert ("POST", "/v1/upload/streamers") not in site.requests
    assert ("POST", "/v1/uploads") not in site.requests


@pytest.mark.parametrize("path,response", [
    ("/v1/users/7", httpx.Response(200, json={"code": -101, "message": "secret"})),
    ("/v1/videos", httpx.Response(200, json=[])),
    ("/v1/upload/streamers", httpx.Response(200, json={"id": 5, "cover_path": None})),
    ("/v1/upload/streamers", httpx.Response(400, text="secret")),
    ("/v1/uploads", httpx.Response(403, text="secret")),
])
def test_known_rejection_cleans_only_staged_files(site, path, response):
    previous = site.root / "songcut-publish-previous.mp4"
    previous.write_bytes(b"previous")
    site.overrides[path] = lambda request: response
    with pytest.raises(RuntimeError) as exc:
        site.api.submit(**site.options)
    assert not isinstance(exc.value, BiliupSubmissionUnknown)
    assert "secret" not in str(exc.value)
    assert list(site.root.iterdir()) == [previous]
    assert site.options["video"].exists() and site.options["cover"].exists()
    if path != "/v1/uploads":
        assert ("POST", "/v1/uploads") not in site.requests


@pytest.mark.parametrize("response", [None, httpx.Response(503), httpx.Response(200, json={}), httpx.Response(200)])
def test_unknown_queue_result_keeps_files_and_never_retries(site, response):
    def failure(request):
        if response is None:
            raise httpx.ReadTimeout("secret")
        return response

    site.overrides["/v1/uploads"] = failure
    with pytest.raises(BiliupSubmissionUnknown, match="核对") as exc:
        site.api.submit(**site.options)
    assert "secret" not in str(exc.value)
    assert site.requests.count(("POST", "/v1/uploads")) == 1
    assert sorted(p.suffix for p in site.root.iterdir()) == [".mp4", ".png"]


def test_guard_retention_read_only_unless_opted_in(site, tmp_path, monkeypatch):
    site.root = site.api.root
    import sqlite3

    data_dir = site.root / "data"
    data_dir.mkdir()
    db_file = data_dir / "data.sqlite3"
    con = sqlite3.connect(db_file)
    with con:
        con.execute("""CREATE TABLE livestreamers (
            id INTEGER PRIMARY KEY, url TEXT, remark TEXT, filename_prefix TEXT, postprocessor TEXT
        )""")
        con.execute("""CREATE TABLE stream_sessions (
            id INTEGER PRIMARY KEY, name TEXT, started_at INTEGER, ended_at INTEGER, retain_until INTEGER
        )""")
        con.execute("""CREATE TABLE segments (
            id INTEGER PRIMARY KEY, session_id INTEGER, path TEXT, state TEXT, delete_after INTEGER
        )""")
        con.execute("INSERT INTO livestreamers VALUES (1, 'https://live.bilibili.com/3797243', 'ii7', NULL, '[]')")
        con.execute("INSERT INTO livestreamers VALUES (3, 'https://live.bilibili.com/27798210', 'ssb', NULL, NULL)")
        con.execute("INSERT INTO stream_sessions VALUES (40, 'ssb', 1798208698334, NULL, NULL)")
        con.execute("INSERT INTO segments VALUES (199, 40, 'ssb2026-12-25T22_24_58.flv', 'finished', NULL)")
    con.close()

    live_flv = site.root / "ssb2026-12-25T22_24_58.flv"
    live_flv.write_bytes(b"ssb-live-segment-data")

    streamer_state = {"status": "Working", "upload_status": "Pending", "postprocessor": None}
    put_payloads = []

    def handle_streamers(request):
        if request.method == "GET":
            return httpx.Response(200, json=[
                {"id": 1, "url": "https://live.bilibili.com/3797243", "remark": "ii7", "postprocessor": [],
                 "status": "Idle", "upload_status": "Idle"},
                {"id": 3, "url": "https://live.bilibili.com/27798210", "remark": "ssb",
                 "postprocessor": streamer_state["postprocessor"],
                 "status": streamer_state["status"], "upload_status": streamer_state["upload_status"]},
            ])
        assert request.method == "PUT"
        body = json.loads(request.content)
        put_payloads.append(body)
        streamer_state["postprocessor"] = body["postprocessor"]
        return httpx.Response(200, json=body)

    site.overrides["/v1/streamers"] = handle_streamers
    state_file = tmp_path / "biliup-retention-guard.json"

    before = db_file.read_bytes()
    assert {item["code"] for item in site.api.guard_retention(state_file)["warnings"]} == {"rm", "retention"}
    assert db_file.read_bytes() == before and not state_file.exists()
    assert not (site.root / ".songcut-protect").exists()
    monkeypatch.setenv("SONGCUT_BILIUP_LEGACY_MUTATE_GUARD", "1")
    state_file = site.options["video"].parent / "state.json"
    first = site.api.guard_retention(state_file)
    assert first["pending_worker_reload"] == [3]
    assert first["fixed_db"] == [3]
    assert first["reloaded"] == []
    assert put_payloads == []
    assert live_flv.stat().st_nlink == 1

    con = sqlite3.connect(db_file)
    pp = con.execute("SELECT postprocessor FROM livestreamers WHERE id=3").fetchone()[0]
    retain_until = con.execute("SELECT retain_until FROM stream_sessions WHERE id=40").fetchone()[0]
    assert pp == "[]"
    assert retain_until == 4102444800000
    # Simulate old in-memory worker finishing stream and marking segment pending_delete (or unlinking)
    with con:
        con.execute("UPDATE segments SET state='pending_delete', delete_after=1798212000000 WHERE id=199")
    con.close()
    streamer_state.update(status="Idle", upload_status="Idle", postprocessor=[])
    second = site.api.guard_retention(state_file)
    assert second["pending_worker_reload"] == []
    assert second["reloaded"] == [3]
    assert len(put_payloads) == 1 and put_payloads[0]["id"] == 3 and put_payloads[0]["postprocessor"] == []
    assert live_flv.is_file() and live_flv.read_bytes() == b"ssb-live-segment-data"
    assert not (site.root / ".songcut-protect").exists()

    con = sqlite3.connect(db_file)
    seg_state, del_after = con.execute("SELECT state, delete_after FROM segments WHERE id=199").fetchone()
    con.close()
    assert seg_state == "finished" and del_after is None

