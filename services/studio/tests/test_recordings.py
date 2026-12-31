import os
from pathlib import Path
import shutil
import subprocess
from threading import Lock
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from studio.adapters.autoslicer import AutoSlicerDetector
from studio.adapters.media import FFmpegMedia
from studio.config import Settings
from studio.domain import Clip
from studio.jobs import JobRunner
from studio.media_ownership import (
    auto_preview_allowed, is_raw_recording, preview_allowed, private_asset, publish_source, writable_root,
)
from studio.recordings import Recordings
from studio.service import Studio, preview_path
from studio.store import ConflictError, Store


@pytest.fixture
def setup(tmp_path, monkeypatch):
    folder = tmp_path / "recordings"
    folder.mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(folder))
    monkeypatch.setenv("SONGCUT_AUTO_MODEL_ID", "voice")
    monkeypatch.setenv("SONGCUT_MIN_AUTO_BYTES", "0")
    cfg = Settings(tmp_path, tmp_path / "data", tmp_path / "engine", tmp_path / "voice.pt")
    store = Store(cfg.data / "studio.sqlite3")
    media = SimpleNamespace(ffmpeg="ffmpeg", probe=lambda p: (90000, True), source_fps=lambda p: 30)
    lib = SimpleNamespace(resolve=lambda name: (SimpleNamespace(metadata={}), cfg.checkpoint))
    training = SimpleNamespace(jobs=lambda: [])
    runner = JobRunner(store)
    studio = Studio(cfg.data, store, runner, None, media)
    args = cfg, store, lib, media, studio, training, Lock(), None
    try:
        yield Recordings(*args), args
    finally:
        runner.close()


def put(path, data=b"clip"):
    path.write_bytes(data)
    os.utime(path, (1000, 1000))
    return path


def test_recording_diagnostics_and_archive(setup, monkeypatch):
    service, args = setup
    monkeypatch.delenv("SONGCUT_MIN_AUTO_BYTES")
    monkeypatch.delenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", raising=False)
    service = Recordings(*args)
    clock = 2000
    monkeypatch.setattr("studio.recordings.time", SimpleNamespace(time=lambda: clock))
    service.scan()
    tiny = put(service.root / "ii7-tiny.flv")
    put(service.root / "ii7-valid.mp4", b"a" * (4 * 1024 * 1024))
    put(service.root / "ssb.flv")
    put(service.root / "zero.flv", b"")
    future = put(service.root / "future.flv")
    os.utime(future, (4000, 4000))
    service.scan()
    clock += service.stable
    service.scan()
    rows = {row["name"]: row for row in service.listing()["items"]}
    assert rows["zero.flv"]["reason_code"] == "zero_byte"
    assert rows["future.flv"]["reason_code"] == "future_mtime"
    assert rows["ssb.flv"]["status"] == "ready" and rows["ssb.flv"]["reason_code"] == "settled"
    assert rows["ii7-valid.mp4"]["status"] == "queued"
    item = rows[tiny.name]
    assert item["status"] == "empty" and item["reason_code"] == "tiny_fragment"
    assert item["message"] == "片段过短（疑似断流碎片），已跳过自动检测"
    ident = item["id"]
    assert service.open(ident).source_file == str(tiny)
    assert not service.store.jobs()
    app = FastAPI()
    app.include_router(service.router)
    with TestClient(app) as client:
        url = f"/api/recordings/{ident}/archive"
        assert client.post(url, json={"archived": True}).json()["archived"]
        service.scan()
        assert ident not in {row["id"] for row in service.listing()["items"]}
        assert service._item(ident)["archived"]
        assert not client.post(url, json={"archived": False}).json()["archived"]
    assert tiny.read_bytes() == b"clip" and tiny.stat().st_nlink == 1


@pytest.mark.parametrize("policy", [None, "", "0", "1"])
def test_raw_recording_preview_policy(setup, monkeypatch, policy):
    service, _ = setup
    if policy is None:
        monkeypatch.delenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", raising=False)
    else:
        monkeypatch.setenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", policy)
    source = put(service.root / "ii7-show.flv")
    before = source.stat()
    service.scan()
    ident = service.listing()["items"][0]["id"]
    studio = service.studio

    def encode(path, target, **kwargs):
        assert path == source
        target.write_bytes(b"playable")

    monkeypatch.setattr(studio.media, "preview", encode, raising=False)
    assert service.open(ident).source_file == str(source)
    if policy == "1":
        job, = service.store.jobs()
    else:
        assert not service.store.jobs()
        if policy == "0":
            for force in (False, True):
                with pytest.raises(ValueError, match="原始录播禁止生成整场预览副本"):
                    studio.preview(ident, force=force)
            assert not service.store.jobs()
        else:
            job = studio.preview(ident)
    if policy != "0":
        studio.runner.close()
        assert service.store.get_job(job.id).status == "succeeded"
        target = studio.data / "jobs" / job.id / "preview.mp4"
        assert preview_path(service.store.get(ident), verified=True) == target
        assert target.read_bytes() == b"playable"
        assert studio.preview(ident).id == job.id
    assert list(service.root.iterdir()) == [source]
    after = source.stat()
    assert (after.st_ino, after.st_mtime_ns, after.st_ctime_ns) == (before.st_ino, before.st_mtime_ns, before.st_ctime_ns)
    assert after.st_nlink == 1 and source.read_bytes() == b"clip"


@pytest.mark.parametrize("change", ["growing", "reassigned", "clip_edit"])
def test_raw_preview_attaches_to_latest_edit_only_if_source_is_stable(setup, monkeypatch, change):
    service, _ = setup
    monkeypatch.delenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", raising=False)
    put(service.root / "ii7-show.flv")
    service.scan()
    project = service.open(service.listing()["items"][0]["id"])

    def encode(source, target, **kwargs):
        target.write_bytes(b"preview")
        if change == "growing":
            source.write_bytes(b"new data from recorder")
        else:
            if change == "reassigned":
                project.source_file = str(put(service.root / "different.flv"))
            else:
                project.clips.append(Clip(start_ms=200, end_ms=4000, title="手动标注"))
            service.store.save(project, project.revision)

    monkeypatch.setattr(service.media, "preview", encode, raising=False)
    job = service.studio.preview(project.id)
    service.studio.runner.close()
    latest = service.store.get(project.id)
    if change == "clip_edit":
        assert job.status == "succeeded" and latest.revision == 2
        assert latest.clips == project.clips and preview_path(latest, verified=True)
        assert service.store.save(latest, latest.revision).revision == 3
    else:
        assert job.status == "failed" and "原始录播已变化" in job.message
        assert not latest.preview_file
        assert not (service.studio.data / "jobs" / job.id / "preview.mp4").exists()


def test_raw_preview_refuses_redirected_output(setup, monkeypatch):
    service, _ = setup
    monkeypatch.delenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", raising=False)
    source = put(service.root / "ii7-show.flv")
    service.scan()
    ident = service.listing()["items"][0]["id"]
    service.open(ident)
    (service.studio.data / "jobs").symlink_to(service.root, target_is_directory=True)
    job = service.studio.preview(ident)
    service.studio.runner.close()
    assert job.status == "failed" and "符号链接" in job.message
    assert list(service.root.iterdir()) == [source] and source.read_bytes() == b"clip"


@pytest.mark.parametrize("policy", ["0", "1"])
def test_preview_override_never_grants_raw_write_or_publish_access(setup, monkeypatch, policy):
    service, _ = setup
    monkeypatch.setenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", policy)
    raw = put(service.root / "recording.mp4")
    data = service.studio.data
    upload = put(data / "upload.flv")
    assert preview_allowed(upload) and auto_preview_allowed(upload)
    assert is_raw_recording(raw)
    with pytest.raises(ValueError):
        writable_root(service.root / "jobs")
    with pytest.raises(ValueError):
        private_asset(raw)
    with pytest.raises(ValueError):
        publish_source(data, raw)


@pytest.mark.parametrize("change", ["source_file", "detector_model_id", "name"])
def test_recording_rejects_only_stale_detection_inputs(setup, monkeypatch, change):
    service, _ = setup
    put(service.root / "ii7.mp4")
    service.scan()
    ident = service.listing()["items"][0]["id"]
    service.open(ident)

    def detect(*args):
        current = service.store.get(ident)
        setattr(current, change, "changed")
        service.store.save(current, current.revision)
        return [Clip(start_ms=1, end_ms=2000)]

    monkeypatch.setattr(AutoSlicerDetector, "detect", detect)
    monkeypatch.setattr(service, "_export", lambda *args: None)
    if change == "name":
        service._run(ident, "job")
        assert service.store.get(ident).clips and service.store.get(ident).name == "changed"
    else:
        with pytest.raises(ConflictError):
            service._run(ident, "job")
        assert not service.store.get(ident).clips


def test_unconfigured_service_does_not_scan_or_start(setup, monkeypatch):
    _, args = setup
    monkeypatch.delenv("SONGCUT_RECORDINGS")
    service = Recordings(*args)
    service.start()
    assert not service.thread.is_alive()
    assert not service.listing()["enabled"] and not service.listing()["auto"]
    with pytest.raises(KeyError):
        service.open("any")
    service.close()


def test_baseline_and_growth_with_restart(setup, monkeypatch):
    service, args = setup
    put(service.root / "songcut-publish-ready.mp4")
    put(service.root / "ii7-1.flv.part")
    put(service.root / "ii7-0.flv")
    (service.root / "outside.mp4").symlink_to(put(service.root.parent / "outside.mp4"))
    (service.root / "clips").mkdir()
    put(service.root / "clips" / "other.mp4")
    t = 2000
    monkeypatch.setattr("studio.recordings.time", SimpleNamespace(time=lambda: t))
    service.scan()
    assert sorted((r["name"], r["status"]) for r in service.listing()["items"]) == [
        ("clips/other.mp4", "ready"), ("ii7-0.flv", "ready")]
    path = put(service.root / "ii7-1.flv")
    put(service.root / "someone.mp4")
    service.scan()
    first = next(i for i in service.listing()["items"] if i["name"] == path.name)
    assert first["status"] == "recording"
    with pytest.raises(ConflictError):
        service.open(first["id"])
    t += 80
    put(path, b"still writing")
    service.scan()
    service = Recordings(*args)
    t += 20
    service.scan()
    states = {r["name"]: r["status"] for r in service.listing()["items"]}
    assert states["ii7-1.flv"] == "recording" and states["someone.mp4"] == "ready"
    t += 71
    service.scan()
    assert [r["name"] for r in service.listing()["items"] if r["status"] == "queued"] == [path.name]
    path.unlink()
    service.scan()
    assert path.name not in [r["name"] for r in service.listing()["items"]]


def test_http_open_and_queue_are_idempotent(setup):
    service, _ = setup
    path = put(service.root / "ii7.mp4")
    service.scan()
    app = FastAPI()
    app.include_router(service.router)
    with TestClient(app) as client:
        row, = client.get("/api/recordings").json()["items"]
        prefix = "/api/recordings/" + row["id"]
        project = client.post(prefix + "/open").json()
        assert client.post(prefix + "/open").json() == project
        assert project["source_file"] == str(path) and project["detector_model_id"] == "voice"
        assert client.post(prefix + "/process").json()["status"] == "queued"
        assert client.post(prefix + "/process").json()["status"] == "queued"
    assert len(service.store.projects()) == 1
    put(path, b"new content")
    with pytest.raises(ConflictError):
        service.open(row["id"])


def test_detect_and_resume_failed_draft_without_overwriting_edits(setup, monkeypatch):
    service, args = setup
    put(service.root / "ii7.mp4")
    service.scan()
    row, = service.listing()["items"]
    ident = row["id"]
    project = service.open(ident)
    manual = Clip(start_ms=0, end_ms=2500, title="手动")
    project.clips = [manual]
    service.store.save(project, 0)
    seen = []
    def detect(*args):
        seen.append("detect")
        return [Clip(start_ms=i, end_ms=i+1000, detection="autoslicer") for i in [2000, 4000, 6000, 8000]]
    def broken(project, clip, output):
        seen.append(clip.start_ms)
        if clip.start_ms == 6000:
            raise RuntimeError("模拟草稿失败")
    monkeypatch.setattr(AutoSlicerDetector, "detect", detect)
    monkeypatch.setattr(Recordings, "_export", lambda self, project, clip: Path(clip.id))
    service.filter_clips = lambda path, clips: clips[:-1]
    service.on_export = broken
    service.process(ident)
    with pytest.raises(RuntimeError, match="草稿失败"):
        service._run(ident, "job")
    assert seen == ["detect", 4000, 6000]
    assert service._item(ident)["status"] == "failed"
    assert service.store.get(ident).clips[0] == manual
    assert service.process(ident)["status"] == "queued"
    service._status(ident, "exporting", "模拟重启")
    reboot = Recordings(*args)
    reboot.scan()
    assert reboot._item(ident)["status"] == "queued"
    reboot.on_export = lambda p, c, f: seen.append(c.start_ms)
    reboot._run(ident, "restart")
    assert seen == ["detect", 4000, 6000, 6000]
    assert reboot.process(ident)["status"] == "review"
    assert reboot._item(ident)["clips"] == 3


def test_filtered_empty_and_processing_interlock(setup, monkeypatch):
    service, _ = setup
    put(service.root / "ii7.mp4")
    service.scan()
    ident = service.listing()["items"][0]["id"]
    service.process(ident)
    service.training.jobs = lambda: [{"status": "running"}]
    service._dispatch()
    assert not service.store.jobs()
    service.training.jobs = lambda: []
    service.filter_clips = lambda path, clips: []
    monkeypatch.setattr(AutoSlicerDetector, "detect", lambda *_: [Clip(start_ms=0, end_ms=1000)])
    service._dispatch()
    service.studio.runner.close()
    job, = service.store.jobs()
    assert job.status == "succeeded"
    assert service._item(ident)["status"] == "empty"
    assert not (service.config.data / "exports").exists()


def test_delete_during_export_does_not_publish_or_resurrect_clip(setup, monkeypatch):
    service, _ = setup
    put(service.root / "ii7.mp4")
    service.scan()
    ident = service.listing()["items"][0]["id"]
    monkeypatch.setattr(AutoSlicerDetector, "detect", lambda *_: [Clip(start_ms=0, end_ms=1000)])
    def delete_clip(project, clip):
        project.clips.remove(clip)
        service.store.save(project, project.revision)
        return Path("ignored")
    monkeypatch.setattr(service, "_export", delete_clip)
    service.on_export = lambda *_: pytest.fail("Should not publish a deleted clip")
    service._run(ident, "test")
    assert service.store.get(ident).clips == []
    assert service._item(ident)["clips"] == 0


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="requires media tools")
def test_mp4_copy_real_video_and_unsupported_codec_fallback(setup, monkeypatch):
    service, _ = setup
    media = service.media = FFmpegMedia()
    monkeypatch.setattr(media, "ffmpeg", shutil.which("ffmpeg"))
    for codec in ["libx264", "mpeg4"]:
        path = service.root / f"ii7-{codec}.mp4"
        subprocess.run([media.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=size=160x120:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=500", "-t", "3", "-c:v", codec, "-c:a", "aac",
                        str(path)], check=True)
        os.utime(path, (1000, 1000))
        duration, _ = media.probe(path)
        project = SimpleNamespace(id=codec, has_video=True, duration_ms=duration, source_name=path.name,
                                  source_file=str(path), source_fps=30)
        clip = Clip(start_ms=711, end_ms=2391)
        output = service._export(project, clip)
        assert output == service.config.data / "exports" / codec / (clip.id + ".mp4")
        probe = media._probe_data(output)
        assert [s["codec_name"] for s in probe["streams"]] == ["h264", "aac"]
        assert abs(float(probe["format"]["duration"]) - 1.68) < .15


def test_review_counts_follow_manual_edits_and_allow_redetection_when_empty(setup, monkeypatch):
    service, _ = setup
    put(service.root / "ii7-demo.mp4")
    service.scan()
    row, = service.listing()["items"]
    project = service.open(row["id"])
    service._status(project.id, "review", "共 1 段，请复核")
    with service.store.connect() as db:
        db.execute("UPDATE recordings SET plan='[]' WHERE id=?", (project.id,))
    project.clips.append(Clip(start_ms=0, end_ms=2000))
    project = service.store.save(project, project.revision)
    assert service._item(project.id)["clips"] == 1
    project.clips.clear()
    service.store.save(project, project.revision)
    assert service._item(project.id)["status"] == "ready"
    assert service.process(project.id)["status"] == "queued"
    detected = []
    def detect(self, source, output, duration_ms):
        detected.append(source.name)
        return []
    monkeypatch.setattr(AutoSlicerDetector, "detect", detect)
    service._dispatch()
    service.studio.runner.close()
    assert detected == ["ii7-demo.mp4"]
    assert service._item(project.id)["status"] == "empty"


def test_start_of_recording_does_not_seek_past_first_flv_keyframe(tmp_path, monkeypatch):
    source = put(tmp_path / "live.flv")
    media = FFmpegMedia()
    calls = []
    monkeypatch.setattr(media, "run", lambda args: calls.append(args))
    monkeypatch.setattr(media, "_probe_data", lambda _: {"streams": [
        {"codec_name": "h264", "duration": "5.0"}, {"codec_name": "aac", "duration": "5.0"}]})
    media.review_video(SimpleNamespace(source_file=str(source)), Clip(start_ms=0, end_ms=5000), tmp_path)
    assert calls[0][:2] == ["-i", str(source)] and "-ss" not in calls[0]


def test_subtitle_sidecar_does_not_replace_review_mp4(tmp_path, monkeypatch):
    media = FFmpegMedia()
    clip = Clip(start_ms=0, end_ms=12000)
    clip.subtitle.enabled = True
    movie = tmp_path / "video.mp4"
    monkeypatch.setattr(media, "render_selection", lambda *a, **kw: [tmp_path / "lyrics.ass", movie])
    assert media.review_video(SimpleNamespace(source_file="song.flv"), clip, tmp_path) == movie
