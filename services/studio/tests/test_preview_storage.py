"""Preview identity and publication of completed export jobs only."""
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from studio.adapters.media import FFmpegMedia
from studio.api import create_app
from studio.config import Settings
from studio.domain import Clip, Project


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    monkeypatch.delenv("SONGCUT_RECORDINGS", raising=False)
    settings = Settings(tmp_path, tmp_path / "data", tmp_path / "engine", tmp_path / "voice.pt")
    source = tmp_path / "source.flv"
    source.write_bytes(b"original")
    app = create_app(settings)
    app.state.studio.store.create(Project(
        id="p", name="recording", source_file=str(source), source_name=source.name, duration_ms=62000,
        clips=[Clip(id="song", title="歌名", start_ms=12000, end_ms=35000)]))
    with TestClient(app) as session:
        session.headers["x-studio-token"] = session.get("/api/session").json()["token"]
        yield session


def finish(client, endpoint="/preview", body=None, *, expected="succeeded"):
    response = client.post("/api/projects/p" + endpoint, json=body)
    assert response.status_code == 202, response.text
    studio = client.app.state.studio
    studio.runner.pool.submit(lambda: None).result(timeout=5)
    job = studio.store.get_job(response.json()["id"])
    assert job.status == expected, job.message
    return job


def test_verified_preview_reuses_same_job_across_edits_and_can_force_reencode(client, monkeypatch):
    studio = client.app.state.studio

    def write(source, target, **opts):
        target.write_bytes(b"encoded" if opts.get("force_transcode") else b"preview")
    preview = Mock(side_effect=write)
    monkeypatch.setattr(studio.media, "preview", preview)
    old = finish(client)
    project = studio.store.get("p")
    previous = Path(project.preview_file)
    project.clips[0].title = "人工更改"
    saved = studio.store.save(project, project.revision)
    assert finish(client).id == old.id
    preview.assert_called_once()
    assert studio.store.get("p") == saved
    assert finish(client, "/preview?force=true").id != old.id
    assert client.get("/api/projects/p/media").content == b"encoded"
    assert previous.read_bytes() == b"preview"
    assert studio.store.get("p").clips[0].title == "人工更改"
    preview.side_effect = RuntimeError("forced rebuild failed")
    finish(client, "/preview?force=true", expected="failed")
    assert client.get("/api/projects/p/media").content == b"encoded"
    Path(project.source_file).unlink()
    assert client.get("/api/projects/p/media").status_code == 404
    finish(client, expected="failed")
    assert previous.read_bytes() == b"preview"


@pytest.mark.parametrize("damage", ["missing", "truncated", "source_changed"])
def test_invalidated_preview_falls_back_and_can_be_rebuilt(client, monkeypatch, damage):
    studio = client.app.state.studio

    def write(source, target, **opts):
        target.write_bytes(b"preview")
    monkeypatch.setattr(studio.media, "preview", write)
    original = finish(client)
    project = studio.store.get("p")
    path, source = Path(project.preview_file), Path(project.source_file)
    if damage == "missing":
        path.unlink()
    elif damage == "truncated":
        path.write_bytes(b"x")
    else:
        source.write_bytes(b"new recording")
    assert client.get("/api/projects/p/media").content == source.read_bytes()
    assert finish(client).id != original.id
    assert client.get("/api/projects/p/media").content == b"preview"


def test_source_changed_during_preview_does_not_attach_partial_result(client, monkeypatch):
    studio = client.app.state.studio

    def change_source(source, target, **opts):
        target.write_bytes(b"temporary")
        source.write_bytes(b"changed mid-render")
    monkeypatch.setattr(studio.media, "preview", change_source)
    failed = finish(client, expected="failed")
    assert studio.store.get("p").preview_file is None
    assert not (studio.data / "jobs" / failed.id / "preview.mp4").exists()


@pytest.mark.parametrize("batch", [False, True])
def test_failed_export_discards_only_this_new_staging_area(client, monkeypatch, batch):
    studio = client.app.state.studio
    jobs = studio.data / "jobs"
    jobs.mkdir(exist_ok=True)
    previous = jobs / "previous.mp4"
    previous.write_bytes(b"prior work")

    def fail(project, clip, output, *args, **kwargs):
        output.mkdir(parents=True, exist_ok=True)
        (output / "partial.mp4").write_bytes(b"unfinished")
        (output / "sidecar.ass").write_text("lyrics")
        raise RuntimeError("encoding failed")
    monkeypatch.setattr(studio.media, "render_selection" if batch else "render", fail)
    body = {"revision": 0, "clip_ids": ["song"], "mode": "separate", "settings": {}} if batch else None
    failed = finish(client, "/export" if batch else "/clips/song/export", body, expected="failed")
    assert failed.message == "encoding failed"
    assert list(jobs.iterdir()) == [previous]
    assert previous.read_bytes() == b"prior work"


def test_force_preview_bypasses_stream_copy(tmp_path, monkeypatch):
    media = FFmpegMedia()
    streams = [{"codec_type": "audio", "codec_name": "aac", "profile": "LC", "index": 1},
               {"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p", "index": 0}]
    monkeypatch.setattr(media, "_probe_data", lambda source: {"streams": streams})
    command = Mock()
    monkeypatch.setattr(media, "_run_preview", command)
    media.preview(tmp_path / "input.flv", tmp_path / "out.mp4", duration_ms=1000, force_transcode=True)
    assert "libx264" in command.call_args.args[0] and "copy" not in command.call_args.args[0]
