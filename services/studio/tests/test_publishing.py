"""HTTP review workflow with real SQLite, job workers and mock upload / cover services."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, RLock
import os
from time import time
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import APIRouter
from fastapi.testclient import TestClient
import pytest

from studio import publishing
from studio.api import create_app
from studio.biliup import BiliupSubmissionUnknown
from studio.config import Settings
from studio.domain import Clip, Project


QUEUE = "/api/publishing"
PREPARE = "/api/projects/show/clips/song/prepare"
RECEIPT = {"message": "已排队", "task_id": "upload-1"}
METADATA = {"title": "人工复核的标题", "tags": ["跟唱", "翻唱"], "tid": 31,
            "account": "7", "description": "复核后的简介", "cover_prompt": "灯光",
            "scheduled_at": int(time()) + 10800, "copyright": 2, "source": "https://live.bilibili.com/1"}


def snapshot(ffmpeg, video, dest, duration):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"frame-" + video.read_bytes())


def artwork(exe, frame, dest, prompt, title):
    dest.write_bytes(b"art-" + frame.read_bytes())
    return "画面中标注的歌名"


def render(project, clips, folder, settings, *, merge, on_progress):
    assert settings.video and settings.video_format == "mp4" and settings.video_codec == "h264"
    assert not settings.audio and not merge
    on_progress(.5)
    target = folder / "output.mp4"
    target.write_bytes(str(clips[0].start_ms).encode())
    return [target]


@pytest.fixture
def local(tmp_path, monkeypatch):
    folder = tmp_path / "recordings"
    folder.mkdir()
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(folder))
    monkeypatch.setenv("SONGCUT_SOURCE_URL", METADATA["source"])
    cfg = Settings(tmp_path, tmp_path / "data", tmp_path / "engine", tmp_path / "model")
    status = {"ready": True, "codex": False, "message": "", "accounts": [{"id": "7", "name": "测试账号"}]}
    submit = Mock(return_value=RECEIPT)
    connections = SimpleNamespace(status=lambda: status, exe="mock-codex", router=APIRouter(),
                                  lock=RLock(), close=lambda: None, bili=SimpleNamespace(submit=submit))
    monkeypatch.setattr(publishing, "Connections", lambda data, staging=None: connections)
    snap, generate = Mock(side_effect=snapshot), Mock(side_effect=artwork)
    monkeypatch.setattr(publishing.cover, "snapshot", snap)
    monkeypatch.setattr(publishing.cover, "generate", generate)
    clip = Clip(id="song", start_ms=62000, end_ms=142000, title="演唱片段 01", performer="主播")
    project = Project(id="show", name="录播", source_name="ii7-20261005-233212.flv", source_file="show.flv",
                      duration_ms=300000, clips=[clip])
    video = cfg.data / "exports/song.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"export")

    @contextmanager
    def open_app():
        app = create_app(cfg)
        service = app.state.publishing
        monkeypatch.setattr(service.media, "render_selection", render)
        with TestClient(app) as client:
            client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
            yield client

    return SimpleNamespace(open=open_app, status=status, submit=submit, snapshot=snap, generate=generate,
                           project=project, video=video)


def draft(client):
    reply = client.get(QUEUE)
    assert reply.status_code == 200, reply.text
    item, = reply.json()["items"]
    return item


def export(client, local):
    client.app.state.studio.store.create(local.project)
    client.app.state.recordings.on_export(local.project, local.project.clips[0], local.video)
    return draft(client)


def endpoint(item):
    return f"{QUEUE}/{item['id']}"


def test_human_review_and_session_workflow(local):
    with local.open() as client:
        item = export(client, local)
        assert item["review_decision"] == "pending" and not item["machine_busy"]
        base = QUEUE + "/drafts"
        route = f"{base}/{item['id']}/decision"
        body = {"revision": item["revision"], "decision": "approved"}
        approved = client.patch(route, json=body).json()
        assert client.patch(route, json=body).status_code == 409
        assert approved["review_decision"] == "approved"
        edited = client.put(endpoint(item), json={**METADATA, "revision": approved["revision"]}).json()
        assert edited["review_decision"] == "approved" and not edited["in_progress"]
        selected = {"draft_ids": [item["id"], item["id"], "missing"]}
        batch = client.post(base + "/batch-decision", json={**selected, "decision": "needs_trim"}).json()
        assert len(batch["items"]) == len(batch["errors"]) == 1
        frames = client.post(base + "/batch-use-frame-cover", json=selected).json()
        assert frames["items"][0]["review_decision"] == "needs_trim"
        assert not frames["items"][0]["machine_busy"]
        session = client.get(QUEUE + "/sessions/show").json()
        assert session["summary"]["needs_trim"] == session["summary"]["total"] == 1
        assert not session["clips"][0]["needs_render"] and not session["drafts"][0]["render_reason"]
        assert "remaining_s" in client.get(QUEUE).json()["song_cooldown"]
        local.submit.assert_not_called()


@pytest.mark.parametrize("action,status", [("confirm_submitted", "submitted"), ("reopen_review", "review")])
def test_uncertain_requires_explicit_resolution_without_resubmission(local, action, status):
    with local.open() as client:
        item = export(client, local)
        local.submit.side_effect = BiliupSubmissionUnknown("unknown")
        result = act(client, item, confirmed=True).json()
        route = f"{QUEUE}/drafts/{item['id']}/resolve-uncertain"
        body = {"revision": result["revision"], "action": action}
        assert client.post(route, json=body).json()["status"] == status
        assert client.post(route, json=body).status_code == 409
        local.submit.assert_called_once()


def test_batch_render_claims_one_and_continues_after_failure(local, monkeypatch):
    local.project.clips.append(Clip(id="second", title="Second", start_ms=155000, end_ms=200000))
    with local.open() as client:
        service = client.app.state.publishing
        service.store.create(local.project)
        render_clip = service.media.review_video

        def fail_first(project, clip, *args, **kwargs):
            if clip.id == "song":
                assert [draft["clip_id"] for draft in service.session("show")["drafts"]] == ["song"]
                raise RuntimeError("first failed")
            return render_clip(project, clip, *args, **kwargs)

        monkeypatch.setattr(service.media, "review_video", fail_first)
        response = client.post("/api/projects/show/sync", json={"revision": 0}).json()
        assert response["synced"] == response["failed"] == 1 and response["skipped"] == 0
        assert response["errors"][0]["clip_id"] == "song"
        assert {row["status"] for row in response["items"]} == {"failed", "review"}
        assert not any(row["machine_busy"] for row in response["items"])


def test_retry_selection_does_not_cross_character_boundaries(local, monkeypatch):
    monkeypatch.setenv("SONGCUT_SONG_MAX_RETRIES", "0")
    with local.open() as client:
        item = export(client, local)
        service = client.app.state.publishing
        monkeypatch.setattr(service.songs, "submit", Mock())
        url = QUEUE + "/retry-songs"
        with service.store.connect() as db:
            row = service._read(db, item["id"])
            row["song"] = {"status": "error", "message": "限流"}
            row["character_id"] = "ssb"
            service._write(db, row, "review", "")
        assert client.post(url, json={"character_id": "__unassigned__"}).json()["queued"] == 0
        assert client.post(url, json={"draft_ids": []}).json()["queued"] == 0
        with service.store.connect() as db:
            row["character_id"] = None
            service._write(db, row, "review", "")
        body = {"draft_ids": [item["id"]], "character_id": "__unassigned__"}
        assert client.post(url, json=body).json()["queued"] == 1
        service.songs.submit.assert_called_once()


def act(client, item, operation="submit", **body):
    return client.post(f"{endpoint(item)}/{operation}", json={"revision": item["revision"], **body})


def save_clips(client, revision, clips):
    reply = client.put("/api/projects/show", json={"revision": revision, "clips": clips})
    assert reply.status_code == 200, reply.text
    return reply.json()["revision"]


def test_auto_export_applies_defaults_once_and_only_explicit_confirmation_queues(local):
    with local.open() as c:
        assert c.put(QUEUE + "/settings", json={"title_template": "{unknown}"}).status_code == 422
        template = "{date} {performer} {title} {start} {source}"
        settings = {**METADATA, "title_template": template, "auto_cover": False}
        del settings["title"], settings["scheduled_at"]
        assert c.put(QUEUE + "/settings", json=settings).json() == settings
        local.status["codex"] = True
        d = export(c, local)
        assert d["title"] == "2026-10-05 主播 演唱片段 01 00:01:02 ii7-20261005-233212"
        assert d["status"] == "review" and d["has_cover"] and d["has_video"]
        assert not any(key.startswith("_") for key in d)
        assert c.get(endpoint(d) + "/cover").content == b"frame-export"
        assert c.get(endpoint(d) + "/video").content == b"export"
        assert c.get(endpoint(d) + "/secret").status_code == 404
        c.app.state.recordings.on_export(local.project, local.project.clips[0], local.video)
        assert draft(c) == d
        assert local.snapshot.call_count == 1 and local.snapshot.call_args.args[-1] == 80000
        local.generate.assert_not_called()
        for body in ({}, {"confirmed": False}, {"confirmed": 1}, {"confirmed": "true"}):
            assert act(c, d, **body).status_code == 422
        edit = {**METADATA, "revision": d["revision"]}
        saved = c.put(endpoint(d), json=edit).json()
        assert saved["revision"] > d["revision"]
        assert c.put(endpoint(d), json=edit).status_code == 409
        assert act(c, d, confirmed=True).status_code == 409
        local.submit.assert_not_called()
        result = act(c, saved, confirmed=True).json()
        assert result["status"] == "submitted" and RECEIPT["task_id"] in result["message"]
        assert local.submit.call_args.args[0] == local.video
        assert local.submit.call_args.args[1].read_bytes() == b"frame-export"
        assert local.submit.call_args.kwargs == {k: v for k, v in METADATA.items() if k != "cover_prompt"}
        assert act(c, result, confirmed=True).status_code == 409
        assert c.post(PREPARE, json={"revision": 0}).status_code == 409
        save_clips(c, 0, [])
        assert draft(c)["status"] == "submitted"
        local.submit.assert_called_once()


def test_trim_invalidates_previous_render_and_reprepare_keeps_custom_title(local):
    with local.open() as c:
        d = export(c, local)
        saved = c.put(endpoint(d), json={**METADATA, "revision": d["revision"]}).json()
        edited = local.project.clips[0].model_dump()
        edited["start_ms"] = 60500
        revision = save_clips(c, 0, [edited])
        assert draft(c)["project_revision"] != revision
        assert act(c, saved, confirmed=True).status_code == 409
        assert c.post(PREPARE, json={"revision": 0}).status_code == 409
        local.status["codex"] = True
        job = c.post(PREPARE, json={"revision": revision}).json()
        assert job["status"] == "preparing" and job["id"] == d["id"]
        service = c.app.state.publishing
        service.runner.pool.submit(lambda: None).result(timeout=5)
        service.covers.submit(lambda: None).result(timeout=5)
        fresh = draft(c)
        assert fresh["status"] == "review" and fresh["start_ms"] == 60500
        assert fresh["project_revision"] == revision
        assert {k: fresh[k] for k in METADATA} == METADATA
        assert c.get(endpoint(d) + "/video").content == b"60500"
        assert c.get(endpoint(d) + "/cover").content == b"art-frame-60500"
        assert local.generate.call_args.args[-2:] == ("灯光", METADATA["title"])
        assert act(c, saved, confirmed=True).status_code == 409
        local.submit.assert_not_called()


def test_remove_hides_draft_and_undo_restores_it_without_another_export(local):
    with local.open() as c:
        d = export(c, local)
        rev = save_clips(c, 0, [])
        assert c.get(QUEUE).json()["items"] == []
        assert act(c, d, confirmed=True).status_code == 409
        assert c.post(PREPARE, json={"revision": rev}).status_code == 422
        rev = save_clips(c, rev, [local.project.clips[0].model_dump()])
        restored = draft(c)
        assert restored["id"] == d["id"] and restored["project_revision"] == rev
        assert restored["has_video"] and restored["has_cover"]
        local.snapshot.assert_called_once()
        local.submit.assert_not_called()


def test_cover_generation_song_name_and_fallback_to_snapshot(local):
    with local.open() as c:
        d = export(c, local)
        assert act(c, d, "cover").status_code == 422
        local.status["codex"] = True
        assert act(c, d, "cover").json()["status"] == "covering"
        service = c.app.state.publishing
        service.covers.submit(lambda: None).result(timeout=5)
        art = draft(c)
        assert "画面中标注的歌名" in art["title"]
        assert c.get(endpoint(d) + "/cover").content == b"art-frame-export"
        assert act(c, d, "frame").status_code == 409
        frame = act(c, art, "frame").json()
        assert frame["status"] == "review"
        local.generate.side_effect = RuntimeError("fake internal error")
        assert act(c, frame, "cover").json()["status"] == "covering"
        service.covers.submit(lambda: None).result(timeout=5)
        fallback = draft(c)
        assert fallback["status"] == "review" and "fake internal error" not in fallback["message"]
        assert c.get(endpoint(d) + "/cover").content == b"frame-export"
        local.submit.assert_not_called()


def test_snapshot_failure_keeps_video_for_manual_retry(local):
    with local.open() as c:
        local.snapshot.side_effect = RuntimeError("snapshot failure")
        d = export(c, local)
        assert d["status"] == "failed" and not d["has_cover"] and d["has_video"]
        assert act(c, d, confirmed=True).status_code == 409
        local.snapshot.side_effect = snapshot
        recovered = act(c, d, "frame").json()
        assert recovered["status"] == "review" and recovered["has_cover"]
        local.submit.assert_not_called()


@pytest.mark.parametrize("failure", [BiliupSubmissionUnknown("未知回执"), ConnectionError("lost")])
def test_unknown_result_never_requeues_even_after_restart(local, failure):
    with local.open() as c:
        d = export(c, local)
        local.submit.side_effect = failure
        result = act(c, d, confirmed=True).json()
        assert result["status"] == "uncertain"
        assert act(c, result, confirmed=True).status_code == 409
    with local.open() as restarted:
        saved = draft(restarted)
        assert saved["status"] == "uncertain"
        assert act(restarted, saved, confirmed=True).status_code == 409
        restarted.app.state.recordings.on_export(local.project, local.project.clips[0], local.video)
        assert draft(restarted) == saved
        local.submit.assert_called_once()


@pytest.mark.parametrize(("interrupted", "recovery"), [
    ("preparing", "failed"), ("covering", "failed"), ("submitting", "uncertain"),
])
def test_restart_recovers_inflight_work_without_automatic_submission(local, interrupted, recovery):
    with local.open() as c:
        d = export(c, local)
        with c.app.state.studio.store.connect() as db:
            db.execute("UPDATE drafts SET data=json_set(data, '$.status', ?) WHERE id=?", (interrupted, d["id"]))
            if interrupted == "covering":
                db.execute("UPDATE drafts SET data=json_set(data, '$._identifying', 1, '$._identify_token', 'old')")
    with local.open() as restarted:
        saved = draft(restarted)
        assert saved["status"] == recovery and saved["revision"] > d["revision"]
        assert not {"_identifying", "_identify_token"} & stored_draft(restarted, saved).keys()
        assert act(restarted, saved, confirmed=True).status_code == 409
        local.submit.assert_not_called()


def test_concurrent_approvals_cannot_duplicate_the_upload(local):
    entered, release = Event(), Event()

    def delayed_submit(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return RECEIPT

    local.submit.side_effect = delayed_submit
    with local.open() as c, ThreadPoolExecutor(max_workers=1) as pool:
        d = export(c, local)
        first = pool.submit(act, c, d, confirmed=True)
        try:
            assert entered.wait(5)
            assert act(c, d, confirmed=True).status_code == 409
            assert c.put(endpoint(d), json={**METADATA, "revision": d["revision"]}).status_code == 409
        finally:
            release.set()
        assert first.result(timeout=5).json()["status"] == "submitted"
        local.submit.assert_called_once()

def test_known_preflight_failure_requires_a_new_approval(local):
    local.submit.side_effect = [ValueError("请重新选择账号"), RECEIPT]
    with local.open() as c:
        d = export(c, local)
        rejected = act(c, d, confirmed=True).json()
        assert rejected["status"] == "review" and "选择账号" in rejected["message"]
        assert rejected["revision"] > d["revision"]
        assert act(c, d, confirmed=True).status_code == 409
        updated = c.put(endpoint(d), json={**METADATA, "revision": rejected["revision"]}).json()
        local.submit.assert_called_once()
        assert act(c, updated, confirmed=True).json()["status"] == "submitted"
        assert local.submit.call_count == 2


def test_cover_generation_cannot_change_an_explicit_song_title(local):
    local.project.clips[0].title = "人工标注的歌名"
    local.status["codex"] = True
    with local.open() as c:
        export(c, local)
        c.app.state.publishing.covers.submit(lambda: None).result(timeout=5)
        d = draft(c)
        assert d["status"] == "review"
        assert "人工标注的歌名" in d["title"] and "画面中标注的歌名" not in d["title"]
        local.generate.assert_called_once()
        local.submit.assert_not_called()


def test_busy_project_does_not_clear_a_reviewed_export(local):
    with local.open() as c:
        d = export(c, local)
        release = Event()
        c.app.state.publishing.runner.submit("show", "preview", lambda _: release.wait(5) and [])
        try:
            assert c.post(PREPARE, json={"revision": 0}).status_code == 409
            assert draft(c) == d
            assert c.get(endpoint(d) + "/video").content == b"export"
        finally:
            release.set()


def test_offline_name_updates_metadata_keeps_cut_and_download(local, monkeypatch):
    from urllib.parse import unquote
    from studio.song_titles import TITLE_FORMAT
    with local.open() as c:
        assert c.put(QUEUE + "/settings", json={"title_template": TITLE_FORMAT}).is_success
        d = export(c, local)
        endpoint_song = endpoint(d) + "/song"
        assert c.put(endpoint_song, json={"revision": d["revision"], "title": " "}).status_code == 422
        changed = c.put(endpoint_song, json={"revision": d["revision"], "title": "纸飞机",
                        "artist": "原唱", "lyric": "风吹着纸飞机"}).json()
        assert changed["title"] == "【主播】纸飞机 | 风吹着纸飞机（26.10.05）"
        assert changed["song"]["status"] == "manual"
        separator = "｜" if os.name == "nt" else "|"
        assert changed["filename"] == f"【主播】纸飞机 {separator} 风吹着纸飞机（26.10.05）.mp4"
        video = c.get(endpoint(d) + "/video")
        assert changed["filename"] in unquote(video.headers["content-disposition"])
        assert video.content == b"export"
        portable = c.get(endpoint(d) + "/video?portable=true")
        assert "纸飞机 ｜ 风吹着纸飞机（26.10.05）.mp4" in unquote(portable.headers["content-disposition"])
        assert portable.content == video.content and draft(c)["filename"] == changed["filename"]
        p = c.get("/api/projects/show").json()
        assert p["clips"][0]["title"] == "纸飞机" and p["clips"][0]["original_artist"] == "原唱"
        assert p["clips"][0]["start_ms"] == 62000 and p["revision"] == changed["project_revision"]
        assert c.put(endpoint_song, json={"revision": d["revision"], "title": "覆盖"}).status_code == 409
        monkeypatch.setattr(publishing.song_search.song_identification, "identify",
                            lambda *a: {"title": "新歌", "status": "matched"})
        monkeypatch.setattr(publishing.song_lyrics, "find_lyric", lambda *a: ("", ""))
        act(c, changed, "identify")
        c.app.state.publishing.songs.submit(lambda: None).result(timeout=3)
        assert draft(c)["title"] == changed["title"]
        assert draft(c)["song"]["title"] == "纸飞机"
        local.submit.assert_not_called()


def test_auto_song_rejects_duplicate_recognition_and_stale_render(local, monkeypatch):
    from studio.song_titles import TITLE_FORMAT
    entered, finish = Event(), Event()
    def recognize(*args):
        entered.set()
        assert finish.wait(3)
        return {"status": "matched", "title": "Song", "lyric": "未启用", "lyric_source": "provider"}
    monkeypatch.setattr(publishing.song_search.song_identification, "identify", recognize)
    with local.open() as c:
        assert c.put(QUEUE + "/settings", json={"title_template": TITLE_FORMAT, "auto_identify": True,
                                                "include_lyrics": False}).is_success
        d = export(c, local)
        assert entered.wait(2)
        try:
            assert d["song"]["status"] == "recognizing"
            assert act(c, d, "identify").status_code == 409
            clip = local.project.clips[0].model_dump()
            clip["start_ms"] += 1000
            save_clips(c, 0, [clip])
            trimmed = draft(c)
            assert trimmed["needs_render"] and trimmed["start_ms"] == 63000
            assert act(c, trimmed, confirmed=True).status_code == 409
        finally:
            finish.set()
        c.app.state.publishing.songs.submit(lambda: None).result(timeout=3)
        assert draft(c)["song"]["status"] == "error"
        assert c.get("/api/projects/show").json()["clips"][0]["start_ms"] == 63000
        assert act(c, draft(c), confirmed=True).status_code == 409
        assert c.post(PREPARE, json={"revision": 1}).is_success
        svc = c.app.state.publishing
        svc.runner.pool.submit(lambda: None).result(timeout=3)
        svc.songs.submit(lambda: None).result(timeout=3)
        d = draft(c)
        assert d["title"] == "【主播】Song（26.10.05）" and not d["song"]["lyric"]
        local.submit.assert_not_called()


@contextmanager
def recognizing(client, local, monkeypatch, *, auto=True):
    """Hold the real song executor inside its first lookup until the test releases it."""
    started, release = Event(), Event()
    service = client.app.state.publishing

    def recognize(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return {"status": "matched", "title": "后台结果", "artist": "歌手"}

    lookup = Mock(side_effect=recognize)
    monkeypatch.setattr(publishing.song_search, "identify", lookup)
    settings = {"auto_identify": auto, "include_lyrics": False, "auto_cover": True}
    assert client.put(QUEUE + "/settings", json=settings).is_success
    try:
        item = export(client, local)
        if not auto:
            item = act(client, item, "identify").json()
        assert started.wait(5)
        assert item["status"] == "review" and item["song"]["status"] == "recognizing"
        assert item["song"]["message"] == "正在后台识曲，可随时手动填写或剪辑"
        assert not item["machine_busy"] and not item["in_progress"]
        assert "_identify_token" not in item
        yield item
    finally:
        release.set()
        service.songs.submit(lambda: None).result(timeout=5)


def stored_draft(client, item):
    service = client.app.state.publishing
    with service.store.connect() as db:
        return service._read(db, item["id"])


@pytest.mark.parametrize("manual", ["song", "title", "cutter", "trim_then_song"])
def test_manual_edits_invalidate_running_recognition(local, monkeypatch, manual):
    monkeypatch.setenv("SONGCUT_NAMED_EXPORTS", "1")
    with local.open() as client:
        service = client.app.state.publishing
        with recognizing(client, local, monkeypatch) as item:
            local.status["codex"] = True
            service._schedule_retry(item["id"], 120)
            if manual == "title":
                saved = client.put(endpoint(item), json={**METADATA, "revision": item["revision"]}).json()
                assert saved["title"] == METADATA["title"]
            else:
                if manual in {"cutter", "trim_then_song"}:
                    clip = local.project.clips[0].model_dump()
                    clip["start_ms"] += 500
                    if manual == "cutter":
                        clip.update(title="手填", original_artist="原唱")
                    save_clips(client, 0, [clip])
                    item = draft(client)
                    assert item["start_ms"] == 62500 and item["needs_render"]
                if manual == "cutter":
                    saved = item
                else:
                    saved = client.put(endpoint(item) + "/song", json={
                        "revision": item["revision"], "title": "手填", "artist": "原唱", "lyric": "手填歌词",
                    }).json()
                assert saved["song"]["status"] == "manual" and "手填" in saved["title"]
                assert saved["clip_title"] == "手填" and saved["song"]["artist"] == "原唱"
                assert service.store.get("show").clips[0].title == "手填"
                if manual in {"cutter", "trim_then_song"}:
                    assert saved["needs_render"] and act(client, saved, confirmed=True).status_code == 409
                    assert not (service.folder.parent / "named").exists()
            assert item["id"] not in service._retry_schedule
            assert not {"_identifying", "_identify_token"} & stored_draft(client, item).keys()
        assert draft(client) == saved
        local.generate.assert_not_called()
        local.submit.assert_not_called()


@pytest.mark.parametrize("action", ["frame", "cover", "cover-approve"])
def test_recognition_merges_latest_edits_decisions_and_cover(local, monkeypatch, action):
    with local.open() as client:
        service = client.app.state.publishing
        with recognizing(client, local, monkeypatch) as item:
            token = stored_draft(client, item)["_identify_token"]
            summary = client.get(QUEUE + "/sessions/show").json()["summary"]
            assert summary["busy"] == 0 and summary["pending"] == 1
            assert client.get(endpoint(item) + "/video").content == b"export"
            metadata = {**METADATA, "title": item["title"], "revision": item["revision"]}
            edited = client.put(endpoint(item), json=metadata).json()
            assert client.put(endpoint(item), json=metadata).status_code == 409
            decision = client.patch(f"{QUEUE}/drafts/{item['id']}/decision", json={
                "decision": "needs_trim", "revision": edited["revision"],
            }).json()
            assert decision["review_decision"] == "needs_trim"
            batch = client.post(QUEUE + "/drafts/batch-decision", json={
                "decision": "approved", "draft_ids": [item["id"]],
            }).json()
            assert not batch["errors"]
            deferred = act(client, batch["items"][0], "defer").json()
            local.status["codex"] = True
            assert act(client, deferred, action).is_success
            service.covers.submit(lambda: None).result(timeout=5)
            latest = draft(client)
            assert latest["song"]["status"] == "recognizing" and latest["status"] == "review"
            assert stored_draft(client, latest)["_identify_token"] == token
            assert act(client, latest, "identify").status_code == 409
        service.covers.submit(lambda: None).result(timeout=5)
        final = draft(client)
        assert final["revision"] == latest["revision"] + 1
        assert final["song"]["status"] == "matched" and "后台结果" in final["title"]
        assert final["review_decision"] == "approved"
        assert all(final[k] == v for k, v in METADATA.items() if k != "title")
        assert final["cover_review_required"] == (action == "cover")
        assert final["message"] == latest["message"]
        assert local.generate.call_count == int(action == "cover")
        assert not {"_identifying", "_identify_token"} & stored_draft(client, final).keys()


def test_recognition_finishing_inside_exclusive_cover_cannot_leave_a_phantom_job(local, monkeypatch):
    started, release_cover = Event(), Event()

    def delayed_art(*args):
        started.set()
        assert release_cover.wait(10)
        return artwork(*args)

    local.generate.side_effect = delayed_art
    with local.open() as client:
        service = client.app.state.publishing
        try:
            with recognizing(client, local, monkeypatch) as item:
                local.status["codex"] = True
                covering = act(client, item, "cover").json()
                assert started.wait(5) and covering["machine_busy"]
                assert act(client, covering, "defer").status_code == 409
            assert draft(client) == covering
        finally:
            release_cover.set()
        service.covers.submit(lambda: None).result(timeout=5)
        final = draft(client)
        assert final["status"] == "review" and final["song"]["status"] == "pending"
        assert final["cover_review_required"] and not service._any_identifying()
        assert service.store.get("show").revision == 0


@pytest.mark.parametrize("batch", [False, True])
def test_trim_replaces_inflight_token_and_only_new_render_can_name_song(local, monkeypatch, batch):
    with local.open() as client:
        service = client.app.state.publishing
        with recognizing(client, local, monkeypatch) as item:
            token = stored_draft(client, item)["_identify_token"]
            clip = local.project.clips[0].model_dump()
            clip["start_ms"] = 60000
            revision = save_clips(client, 0, [clip])
            assert draft(client)["render_reason"] == "clip_changed"
            if batch:
                assert client.post("/api/projects/show/sync", json={"revision": revision}).json()["synced"] == 1
            else:
                assert client.post(PREPARE, json={"revision": revision}).json()["status"] == "preparing"
            service.runner.pool.submit(lambda: None).result(timeout=5)
            fresh = stored_draft(client, item)
            assert fresh["_identifying"] and fresh["_identify_token"] != token
            assert fresh["_clip"]["start_ms"] == 60000
            monkeypatch.setattr(publishing.song_search, "identify", lambda *a, **kw: {
                "status": "matched", "title": "新成片",
            })
        saved = draft(client)
        assert saved["song"]["title"] == "新成片" and not saved["needs_render"]
        assert service.store.get("show").revision == revision + 1
        assert client.get(endpoint(item) + "/video").content == b"60000"


def test_submission_invalidates_recognition_even_when_receipt_is_pending(local, monkeypatch):
    started, release = Event(), Event()

    def delayed_submit(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return RECEIPT

    local.submit.side_effect = delayed_submit
    with local.open() as client, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with recognizing(client, local, monkeypatch, auto=False) as item:
                future = pool.submit(act, client, item, confirmed=True)
                assert started.wait(5)
                pending = draft(client)
                assert pending["status"] == "submitting" and pending["machine_busy"]
                assert not {"_identifying", "_identify_token"} & stored_draft(client, item).keys()
            assert draft(client) == pending
        finally:
            release.set()
        assert future.result(timeout=5).json()["status"] == "submitted"
        assert draft(client)["title"] == item["title"]
        local.submit.assert_called_once()


def test_backfill_during_recognition_retains_character_and_custom_title(local, monkeypatch):
    from studio.characters import CharacterProfile

    with local.open() as client:
        service = client.app.state.publishing
        with recognizing(client, local, monkeypatch, auto=False) as item:
            service.characters.save(CharacterProfile(id="new", name="人物", prefix="other", include_lyrics=False))
            response = client.post("/api/characters/backfill-apply", json={
                "assignments": [{"project_id": "show", "character_id": "new"}],
            })
            assert response.json() == {"projects": 1, "drafts": 1}
            assert draft(client)["song"]["status"] == "recognizing"
        assert draft(client)["character_id"] == "new" and draft(client)["song"]["title"] == "后台结果"
        edited = client.put(endpoint(item), json={**METADATA, "revision": draft(client)["revision"]}).json()
        monkeypatch.setattr(publishing.song_search, "identify", lambda *a, **kw: {
            "status": "matched", "title": "新结果", "lyric": "短句",
        })
        assert act(client, edited, "identify").is_success
        service.songs.submit(lambda: None).result(timeout=5)
        assert draft(client)["title"] == METADATA["title"]
        assert draft(client)["song"]["title"] == "新结果"


def test_cancelled_queue_entry_skips_decoding_and_stale_render_cannot_erase_song(local, monkeypatch):
    recognize = Mock()
    monkeypatch.setattr(publishing.song_search, "identify", recognize)
    with local.open() as client:
        service = client.app.state.publishing
        item = export(client, local)
        original = service.store.get("show")
        release = Event()
        service.songs.submit(release.wait, 5)
        try:
            running = act(client, item, "identify").json()
            saved = client.put(endpoint(item) + "/song", json={
                "revision": running["revision"], "title": "未命名歌曲",
            }).json()
            assert saved["song"]["status"] == "manual"
            with pytest.raises(publishing.ConflictError):
                service._begin(original, original.clips[0])
            assert draft(client) == saved
        finally:
            release.set()
        assert client.put(QUEUE + "/settings", json={"auto_identify": True}).is_success
        assert client.post(PREPARE, json={"revision": saved["project_revision"]}).is_success
        service.runner.pool.submit(lambda: None).result(timeout=5)
        service.songs.submit(lambda: None).result(timeout=5)
        assert draft(client)["song"]["status"] == "manual"
        assert not service._any_identifying()
        recognize.assert_not_called()


def test_manual_title_cancels_pending_retry_even_after_selection_and_restart(local, monkeypatch):
    monkeypatch.setenv("SONGCUT_SONG_MAX_RETRIES", "3")
    monkeypatch.setenv("SONGCUT_SONG_RETRY_BASE_SECONDS", "300")
    identify = Mock(return_value={"status": "error", "message": "请求失败"})
    monkeypatch.setattr(publishing.song_search, "identify", identify)
    with local.open() as client:
        service = client.app.state.publishing
        item = export(client, local)
        assert act(client, item, "identify").is_success
        service.songs.submit(lambda: None).result(timeout=5)
        due_at = service._retry_schedule[item["id"]]
        saved = client.put(endpoint(item), json={**METADATA, "revision": draft(client)["revision"]}).json()
        assert not service._try_dispatch_retry(item["id"], due_at=due_at)
        assert draft(client) == saved
    with local.open() as client:
        assert item["id"] not in client.app.state.publishing._retry_schedule
        assert draft(client)["title"] == METADATA["title"]
    identify.assert_called_once()


@pytest.mark.parametrize("automatic", [True, False])
def test_retry_tokens_survive_review_edits_and_are_invalidated_by_manual_song(local, monkeypatch, automatic):
    monkeypatch.setenv("SONGCUT_SONG_MAX_RETRIES", "3")
    monkeypatch.setenv("SONGCUT_SONG_RETRY_BASE_SECONDS", "300")
    identify = Mock(return_value={"status": "error", "message": "请求失败"})
    find_lyric = Mock()
    monkeypatch.setattr(publishing.song_search, "identify", identify)
    monkeypatch.setattr(publishing.song_lyrics, "find_lyric", find_lyric)
    with local.open() as client:
        service = client.app.state.publishing
        item = export(client, local)
        assert act(client, item, "identify").is_success
        service.songs.submit(lambda: None).result(timeout=5)
        retry_entered, release = Event(), Event()

        def retry(*args, **kwargs):
            retry_entered.set()
            assert release.wait(5)
            return {"status": "matched", "title": "旧的结果"}

        identify.side_effect = retry
        ident = item["id"]
        try:
            if automatic:
                assert service._try_dispatch_retry(ident)
            else:
                assert client.post(QUEUE + "/retry-songs", json={"draft_ids": [ident]}).json()["queued"] == 1
            assert retry_entered.wait(5)
            token = stored_draft(client, item)["_identify_token"]
            changed = act(client, draft(client), "defer").json()
            assert changed["song"]["status"] == "recognizing"
            assert token and token == stored_draft(client, item)["_identify_token"]
            saved = client.put(endpoint(item) + "/song", json={
                "revision": changed["revision"], "title": "人工选择",
            }).json()
        finally:
            release.set()
        service.songs.submit(lambda: None).result(timeout=5)
        assert draft(client) == saved and saved["song"]["status"] == "manual"
        assert ident not in service._retry_schedule and not service._any_identifying()
        find_lyric.assert_not_called()


def test_automatic_cover_still_runs_when_user_has_not_chosen_one(local, monkeypatch):
    with local.open() as client:
        with recognizing(client, local, monkeypatch):
            local.status["codex"] = True
        client.app.state.publishing.covers.submit(lambda: None).result(timeout=5)
        local.generate.assert_called_once()
        assert "后台结果" in local.generate.call_args.args[-1]
        assert draft(client)["cover_review_required"]


def test_explicit_frame_choice_survives_another_render_and_recognition(local, monkeypatch):
    with local.open() as client:
        service = client.app.state.publishing
        item = export(client, local)
        assert act(client, item, "frame").is_success
        local.status["codex"] = True
        monkeypatch.setattr(publishing.song_search, "identify", lambda *a, **kw: {
            "status": "matched", "title": "新成片",
        })
        assert client.put(QUEUE + "/settings", json={
            "auto_identify": True, "auto_cover": True, "include_lyrics": False,
        }).is_success
        revision = save_clips(client, 0, [{**local.project.clips[0].model_dump(), "start_ms": 60000}])
        assert client.post(PREPARE, json={"revision": revision}).is_success
        service.runner.pool.submit(lambda: None).result(timeout=5)
        service.songs.submit(lambda: None).result(timeout=5)
        assert draft(client)["song"]["title"] == "新成片"
        assert client.get(endpoint(item) + "/cover").content == b"frame-60000"
        local.generate.assert_not_called()


def test_manual_song_during_final_lyric_lookup_wins_at_commit(local, monkeypatch):
    entered, release = Event(), Event()

    def lyrics(*args):
        entered.set()
        assert release.wait(5)
        return "过期建议", "测试"

    monkeypatch.setattr(publishing.song_search, "identify", lambda *a, **kw: {
        "status": "matched", "title": "识别结果",
    })
    monkeypatch.setattr(publishing.song_lyrics, "find_lyric", lyrics)
    with local.open() as client:
        item = act(client, export(client, local), "identify").json()
        try:
            assert entered.wait(5)
            manual = client.put(endpoint(item) + "/song", json={
                "revision": item["revision"], "title": "手动标注", "lyric": "手填内容",
            }).json()
            assert manual["song"]["status"] == "manual"
        finally:
            release.set()
        client.app.state.publishing.songs.submit(lambda: None).result(timeout=5)
        assert draft(client) == manual
        assert client.app.state.studio.store.get("show").clips[0].title == "手动标注"


def test_close_releases_whisper_worker(local, monkeypatch):
    shutdown = Mock()
    monkeypatch.setattr(publishing.song_search, "shutdown_worker", shutdown)
    with local.open():
        shutdown.assert_not_called()
    shutdown.assert_called_once()


def test_ambiguous_song_keeps_title_and_never_guesses(local, monkeypatch):
    with local.open() as c:
        d = export(c, local)
        user = c.put(endpoint(d), json={**METADATA, "revision": d["revision"]}).json()
        monkeypatch.setattr(publishing.song_search.song_identification, "identify", lambda *a: dict(
            status="uncertain", candidates=[dict(title="候选", provider="Shazam")]))
        assert act(c, user, "identify").is_success
        c.app.state.publishing.songs.submit(lambda: None).result(timeout=3)
        item = draft(c)
        assert item["song"]["candidates"][0]["title"] == "候选"
        assert item["title"] == user["title"] and item["project_revision"] == 0


def test_only_date_tokens_get_chinese_parentheses(local):
    from studio.song_titles import render_title, TITLE_FORMAT
    project = local.project
    clip = project.clips[0]
    with local.open() as c:
        assert c.get(QUEUE).json()["settings"]["title_template"] == TITLE_FORMAT
    template = "【ii7】{title}{lyric}({short_date})"
    assert render_title(template, project, clip, "Song (Live)", "   ") == "【ii7】Song (Live)（26.10.05）"
    assert render_title("({date}) {title}", project, clip, "A/B") == "（2026-10-05） A/B"
    assert render_title(template, project, clip, "歌", "词" * 80) == "【ii7】歌（26.10.05）"


def test_named_files_never_replace_older_versions(tmp_path):
    from studio.song_titles import link_video, filename
    (tmp_path / "exports").mkdir()
    d = {"title": "【ii7】a/b | 歌词（26.11.23）", "_video": str(tmp_path/"exports/first.mp4")}
    (tmp_path/"exports/first.mp4").write_bytes(b"one")
    (tmp_path/"exports/next.mp4").write_bytes(b"two")
    first = link_video(tmp_path, d)
    assert link_video(tmp_path, d) == first
    separator = "｜" if os.name == "nt" else "|"
    assert first.name == f"【ii7】a／b {separator} 歌词（26.11.23）.mp4"
    d["_video"] = str(tmp_path/"exports/next.mp4")
    second = link_video(tmp_path, d)
    assert second != first and second.read_bytes() == b"two" and first.read_bytes() == b"one"
    assert len(filename("歌"*120+"(26.12.12)").encode()) <= 255
    assert filename("歌"*120+"(26.12.12)").endswith("(26.12.12).mp4")
    long = filename("歌"*120+"（26.12.12）")
    assert long.endswith("（26.12.12）.mp4") and len(long.encode()) <= 230 + len(".mp4")


def test_batch_naming_is_revision_pinned_and_atomic(local, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    from apply_song_catalog import apply_catalog
    with local.open() as c:
        d = export(c, local)
        row = dict(id=d["id"], revision=d["revision"], old_title=d["title"], clip_id="song",
                   project_id="show", source_name=local.project.source_name, fallback="未识别 01",
                   song=dict(status="matched", title="短歌"))
        template = "【ii7】{title}{lyric}({short_date})"
        with c.app.state.studio.store.connect() as db:
            result = apply_catalog(db, [row], template)
            assert result[0]["title"] == "【ii7】短歌（26.10.05）"
            assert draft(c) == d
            db.execute("UPDATE drafts SET data=json_set(data,'$._identifying',1)")
            db.commit()
            with pytest.raises(publishing.ConflictError):
                apply_catalog(db, [row], template, commit=True)
            db.execute("UPDATE drafts SET data=json_remove(data,'$._identifying')")
            db.commit()
            with pytest.raises(KeyError):
                apply_catalog(db, [row, dict(row, id="missing")], template, commit=True)
            assert draft(c) == d
            apply_catalog(db, [row], template, commit=True)
            assert draft(c)["title"] == result[0]["title"]
            with pytest.raises(publishing.ConflictError):
                apply_catalog(db, [row], template, commit=True)


def test_transient_song_failure_automatically_retries_and_recovers(local, monkeypatch):
    from time import sleep
    from studio.song_titles import TITLE_FORMAT

    monkeypatch.setenv("SONGCUT_SONG_MAX_RETRIES", "3")
    monkeypatch.setenv("SONGCUT_SONG_RETRY_BASE_SECONDS", "0.05")
    monkeypatch.setattr(publishing.song_lyrics, "find_lyric", lambda *a: ("", ""))
    attempts = []

    def flaky_identify(*args, **kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            return {"status": "error", "message": "识曲服务限流，请稍后重试"}
        return {"status": "matched", "title": "自动恢复之歌", "artist": "原唱"}

    monkeypatch.setattr(publishing.song_search, "identify", flaky_identify)
    with local.open() as c:
        assert c.put(QUEUE + "/settings", json={"title_template": TITLE_FORMAT, "auto_identify": True}).is_success
        export(c, local)
        deadline = time() + 4.0
        while time() < deadline:
            current = draft(c)
            if current.get("song", {}).get("status") == "matched":
                break
            sleep(0.05)
        final = draft(c)
        assert final["song"]["status"] == "matched"
        assert final["song"]["title"] == "自动恢复之歌"
        assert final["title"] == "【主播】自动恢复之歌（26.10.05）"
        assert len(attempts) >= 3
        local.submit.assert_not_called()


def test_batch_retry_endpoint_queues_failed_and_degraded_drafts_only(local, monkeypatch):
    from time import sleep
    from studio.song_titles import TITLE_FORMAT

    monkeypatch.setenv("SONGCUT_SONG_MAX_RETRIES", "0")
    monkeypatch.setattr(publishing.song_lyrics, "find_lyric", lambda *a: ("", ""))
    responses = iter([
        {"status": "uncertain", "message": "本地听写有相似歌词，请核对候选。连接识曲服务失败，请检查网络后重试",
         "candidates": [{"title": "候选歌", "artist": "", "provider": "Whisper", "evidence": "弱"}]},
        {"status": "matched", "title": "批量重试成功", "artist": "歌手"},
    ])
    monkeypatch.setattr(publishing.song_search, "identify", lambda *a, **kw: next(responses))
    with local.open() as c:
        assert c.put(QUEUE + "/settings", json={"title_template": TITLE_FORMAT, "auto_identify": True}).is_success
        export(c, local)
        c.app.state.publishing.songs.submit(lambda: None).result(timeout=3)
        degraded = draft(c)
        assert degraded["song"]["status"] == "uncertain"
        res = c.post(QUEUE + "/identify-retry")
        assert res.status_code == 200 and res.json()["queued"] == 1
        deadline = time() + 3.0
        while time() < deadline:
            if draft(c).get("song", {}).get("status") == "matched":
                break
            sleep(0.05)
        assert draft(c)["song"]["title"] == "批量重试成功"
        assert c.post(QUEUE + "/identify-retry").json()["queued"] == 0


def test_antigravity_cover_generation_selection_and_auto_failover(local):
    calls = []

    def dual_generate(exe, frame, dest, prompt, title, *, provider="codex"):
        calls.append((provider, exe))
        if provider == "codex" and len(calls) == 1:
            raise RuntimeError("codex quota exceeded")
        dest.write_bytes(f"{provider}-".encode() + frame.read_bytes())
        return "双引擎歌名"

    local.generate.side_effect = dual_generate
    local.status["codex"] = False
    local.status["antigravity"] = True
    with local.open() as c:
        service = c.app.state.publishing
        service.connections.antigravity_exe = "mock-agy"

        # 1. Explicit codex request fails cleanly when only Antigravity is logged in.
        assert c.put(QUEUE + "/settings", json={"auto_cover": False, "cover_provider": "antigravity"}).json()["cover_provider"] == "antigravity"
        d = export(c, local)
        assert act(c, d, "cover", provider="codex").status_code == 422

        # 2. Explicit Antigravity request generates cover via Antigravity.
        covering = act(c, d, "cover", provider="antigravity")
        assert covering.status_code == 200 and covering.json()["status"] == "covering"
        service.covers.submit(lambda: None).result(timeout=5)
        art = draft(c)
        assert art["status"] == "review" and "Antigravity" in art["message"]
        assert c.get(endpoint(d) + "/cover").content == b"antigravity-frame-export"
        assert calls == [("antigravity", "mock-agy")]

        # 3. Auto mode fails over from Codex to Antigravity when both are online and Codex errors.
        calls.clear()
        local.status["codex"] = True
        assert c.put(QUEUE + "/settings", json={"auto_cover": True, "cover_provider": "auto"}).json()["cover_provider"] == "auto"
        assert act(c, art, "cover").json()["status"] == "covering"
        service.covers.submit(lambda: None).result(timeout=5)
        recovered = draft(c)
        assert recovered["status"] == "review" and "Antigravity" in recovered["message"]
        assert calls == [("codex", "mock-codex"), ("antigravity", "mock-agy")]
        local.submit.assert_not_called()


def test_editor_song_rename_and_cut_sync_update_library_cleanly(local):
    from studio.song_titles import TITLE_FORMAT

    with local.open() as c:
        assert c.put(QUEUE + "/settings", json={"title_template": TITLE_FORMAT, "auto_cover": False}).is_success
        d = export(c, local)
        assert d["title"] == "【主播】演唱片段 01（26.10.05）"

        # 1. Renaming only the song title/artist in the editor syncs immediately without invalidating the MP4.
        renamed_clip = local.project.clips[0].model_dump()
        renamed_clip["title"] = "做你的猫"
        renamed_clip["original_artist"] = "满舒克"
        rev1 = save_clips(c, 0, [renamed_clip])
        synced = draft(c)
        assert synced["title"] == "【主播】做你的猫（26.10.05）"
        assert synced["clip_title"] == "做你的猫"
        assert synced["song"]["status"] == "manual"
        assert synced["song"]["title"] == "做你的猫"
        assert synced["song"]["artist"] == "满舒克"
        assert synced["project_revision"] == rev1
        # No video re-cut required when only song metadata changed.
        assert c.post("/api/projects/show/sync", json={"revision": rev1}).json()["queued"] == 0

        # 2. Adjusting timestamps and adding a second clip queues only changed/new clips on sync.
        trimmed_clip = {**renamed_clip, "start_ms": 60000, "end_ms": 145000}
        added_clip = Clip(id="song-2", start_ms=160000, end_ms=210000, title="布灵布灵", performer="主播").model_dump()
        rev2 = save_clips(c, rev1, [trimmed_clip, added_clip])
        # Before video re-cut finishes, trimmed clip keeps its old render revision to block stale submission.
        items_before = {item["clip_id"]: item for item in c.get(QUEUE).json()["items"]}
        assert items_before["song"]["project_revision"] != rev2

        batch = c.post("/api/projects/show/sync", json={"revision": rev2})
        assert batch.status_code == 200 and batch.json()["queued"] == 2
        c.app.state.publishing.runner.pool.submit(lambda: None).result(timeout=5)

        items_after = {item["clip_id"]: item for item in c.get(QUEUE).json()["items"]}
        assert items_after["song"]["status"] == "review"
        assert items_after["song"]["start_ms"] == 60000 and items_after["song"]["end_ms"] == 145000
        assert items_after["song"]["project_revision"] == rev2
        assert items_after["song"]["title"] == "【主播】做你的猫（26.10.05）"
        assert c.get(endpoint(items_after["song"]) + "/video").content == b"60000"

        assert items_after["song-2"]["status"] == "review"
        assert items_after["song-2"]["title"] == "【主播】布灵布灵（26.10.05）"
        assert items_after["song-2"]["song"]["title"] == "布灵布灵"
        assert items_after["song-2"]["project_revision"] == rev2
        assert c.get(endpoint(items_after["song-2"]) + "/video").content == b"160000"

        # Running sync again is a no-op once all clips match their rendered MP4s.
        assert c.post("/api/projects/show/sync", json={"revision": rev2}).json()["queued"] == 0
        local.submit.assert_not_called()


def test_default_copyright_is_self_made_and_ai_cover_requires_human_approval_with_feedback_loop(
    local, monkeypatch
):
    feedbacks = []

    def generate_with_feedback(
        exe, frame, dest, prompt, title, *, provider="codex", feedback="", previous_cover=None
    ):
        feedbacks.append((provider, feedback, previous_cover is not None and previous_cover.is_file()))
        dest.write_bytes(f"v{len(feedbacks)}-".encode() + frame.read_bytes())
        return ""

    local.generate.side_effect = generate_with_feedback
    local.status["antigravity"] = True
    with local.open() as c:
        service = c.app.state.publishing
        service.connections.antigravity_exe = "mock-agy"
        # 1. Default copyright is 1 (自制) with empty source so no live-room URL is prepended by Bilibili.
        defaults = c.get(QUEUE).json()["settings"]
        assert defaults["copyright"] == 1 and defaults["source"] == ""

        d = export(c, local)
        service.covers.submit(lambda: None).result(timeout=5)
        generated = draft(c)
        assert generated["copyright"] == 1 and generated["source"] == ""
        assert generated["cover_review_required"] is True

        # 2. Cannot submit while AI cover has not been reviewed/approved by the user.
        ready_meta = {**METADATA, "copyright": 1, "source": "", "revision": generated["revision"]}
        saved = c.put(endpoint(d), json=ready_meta).json()
        blocked = act(c, saved, confirmed=True)
        assert blocked.status_code == 422 or ("确认" in blocked.json().get("message", ""))
        local.submit.assert_not_called()

        # 3. User submits revision feedback -> passes previous cover + feedback to Antigravity.
        latest = draft(c)
        regen = act(c, latest, "cover", provider="antigravity", feedback="歌名居中放大，暖色背景")
        assert regen.status_code == 200 and regen.json()["status"] == "covering"
        service.covers.submit(lambda: None).result(timeout=5)
        revised = draft(c)
        assert revised["cover_review_required"] is True
        assert revised["cover_feedback"] == "歌名居中放大，暖色背景"
        assert feedbacks[-1] == ("antigravity", "歌名居中放大，暖色背景", True)
        assert c.get(endpoint(d) + "/cover").content == b"v2-frame-export"

        # 4. Approving the cover unlocks Bilibili submission with empty copyright_source.
        approved = act(c, revised, "cover-approve").json()
        assert approved["cover_review_required"] is False
        submitted = act(c, approved, confirmed=True).json()
        assert submitted["status"] == "submitted"
        assert local.submit.call_args.kwargs["copyright"] == 1
        assert local.submit.call_args.kwargs["source"] == ""

    # 5. Also verify video subtitle LRC fetch, roundtrip formatting, and subtitle save invalidation.
    monkeypatch.setattr(
        "studio.song_lyrics.fetch_synced_lrc",
        lambda title, artist="": ("[00:05.00]第一句测试歌词\n[00:10.50]第二句测试歌词\n[00:16.00]第三句测试歌词", "LRCLIB"),
    )
    with local.open() as c:
        c.app.state.studio.store.create(local.project.model_copy(update={"id": "subproj"}))
        fetched = c.post("/api/projects/subproj/clips/song/lyrics/fetch", json={"title": "做你的猫"})
        assert fetched.status_code == 200 and fetched.json()["source"] == "LRCLIB"
        updated_proj = c.put(
            "/api/projects/subproj/clips/song/subtitles",
            json={
                "revision": 0,
                "lrc": fetched.json()["lrc"],
                "offset_ms": 1000,
                "enabled": True,
                "layout": "double",
            },
        )
        assert updated_proj.status_code == 200
        lrc_back = c.get("/api/projects/subproj/clips/song/lyrics/lrc").json()
        assert lrc_back["lines"] == 3 and lrc_back["subtitle"]["enabled"] is True
        assert "[00:06.00]第一句测试歌词" in lrc_back["lrc"]
        assert lrc_back["global_subtitle"]["position"] == "bottom_center"

        # 6. Global subtitle style update flags already-rendered subtitle drafts as subtitle_stale,
        # blocks submission until re-rendered, and preserves an approved AI cover on subtitle-only re-render!
        from time import sleep

        def wait_draft_review(client, target_id):
            for _ in range(50):
                found = next(i for i in client.get("/api/publishing").json()["items"] if i["id"] == target_id)
                if found["status"] == "review":
                    return found
                sleep(0.05)
            raise AssertionError(f"Draft {target_id} did not settle to review")

        service = c.app.state.publishing
        service.connections.antigravity_exe = "mock-agy"
        token = c.get("/api/session").json()["token"]
        headers = {"X-Studio-Token": token}
        # Turn off auto_cover for initial prepare so we control when AI cover is generated
        base_settings = c.get("/api/publishing").json()["settings"]
        base_settings["auto_cover"] = False
        assert c.put("/api/publishing/settings", json=base_settings, headers=headers).status_code == 200

        prep = c.post("/api/projects/subproj/clips/song/prepare", json={"revision": updated_proj.json()["revision"]}, headers=headers)
        assert prep.status_code == 200
        d_sub = wait_draft_review(c, prep.json()["id"])
        assert d_sub["subtitle_enabled"] is True and d_sub["subtitle_stale"] is False

        # Generate & approve an AI cover on d_sub
        cov_started = act(c, d_sub, "cover", provider="antigravity")
        assert cov_started.status_code == 200
        service.covers.submit(lambda: None).result(timeout=5)
        d_cov = wait_draft_review(c, d_sub["id"])
        ai_cover_bytes = c.get(endpoint(d_cov) + "/cover").content
        d_cov = act(c, d_cov, "cover-approve").json()
        assert d_cov["cover_review_required"] is False

        # Now update global subtitle style via publish settings -> draft becomes subtitle_stale!
        cur_settings = c.get("/api/publishing").json()["settings"]
        cur_settings["subtitle_defaults"] = {
            **cur_settings["subtitle_defaults"],
            "position": "bottom_left",
            "font_size": 68,
            "margin_bottom": 96,
        }
        assert c.put("/api/publishing/settings", json=cur_settings, headers=headers).status_code == 200
        stale_item = next(i for i in c.get("/api/publishing").json()["items"] if i["id"] == d_cov["id"])
        assert stale_item["subtitle_stale"] is True

        blocked_stale = act(c, stale_item, confirmed=True)
        assert blocked_stale.status_code == 422 and "全局字幕样式已更新" in blocked_stale.json()["detail"]

        # Re-rendering MP4 applies new global style, clears subtitle_stale, AND preserves the approved AI cover!
        proj_now = c.get("/api/projects/subproj").json()
        rerender = c.post("/api/projects/subproj/clips/song/prepare", json={"revision": proj_now["revision"]}, headers=headers)
        assert rerender.status_code == 200
        d_fresh = wait_draft_review(c, d_cov["id"])
        assert d_fresh["subtitle_stale"] is False
        assert d_fresh["cover_review_required"] is False
        assert c.get(endpoint(d_fresh) + "/cover").content == ai_cover_bytes

        # 7. Global cover pre-prompt (cover-preset) persists and forwards into cover.generate!
        seen_pre = []
        def capture_pre_prompt(
            exe, frame, dest, prompt, title, *, provider="codex", pre_prompt="", character_image=None, feedback="", previous_cover=None
        ):
            seen_pre.append((provider, pre_prompt, character_image is not None))
            dest.write_bytes(b"preset-" + frame.read_bytes())
            return ""

        local.generate.side_effect = capture_pre_prompt
        preset_res = c.put(
            "/api/publishing/cover-preset",
            json={"cover_pre_prompt": "  主人物设定：浅金长发齐刘海，琥珀瞳色二次元少女  "},
            headers=headers,
        )
        assert preset_res.status_code == 200
        assert preset_res.json()["cover_pre_prompt"] == "主人物设定：浅金长发齐刘海，琥珀瞳色二次元少女"
        assert c.get("/api/publishing").json()["settings"]["cover_pre_prompt"] == "主人物设定：浅金长发齐刘海，琥珀瞳色二次元少女"

        cov_preset = act(c, d_fresh, "cover", provider="antigravity")
        assert cov_preset.status_code == 200
        service.covers.submit(lambda: None).result(timeout=5)
        after_cov = wait_draft_review(c, d_fresh["id"])
        assert seen_pre[-1] == ("antigravity", "主人物设定：浅金长发齐刘海，琥珀瞳色二次元少女", False)
        assert not after_cov["in_progress"] and not after_cov["machine_busy"]
        deferred = act(c, after_cov, "defer").json()
        assert deferred["in_progress"] is False
