"""Export plans, immutable selection snapshots and real FFmpeg output."""
from pathlib import Path
import os
import shutil
import subprocess
from threading import Event
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from studio.adapters.media import FFmpegMedia, export_stem
from studio.api import create_app
from studio.config import Settings
from studio.domain import Clip, Project, ExportSettings, ExportSelection, LyricCue, SubtitleStyle


def test_template_names_are_safe_distinct_and_non_recursive():
    clip = Clip(start_ms=3_723_567, end_ms=3_725_000, title="光/影", performer="主播 {title}", original_artist="原唱")
    used = set()
    name = export_stem("{index} {title} {performer} {artist} {source} {start}", clip, "歌回.12.mp4", 3, used)
    assert name == "03 光_影 主播 {title} 原唱 歌回.12 01-02-03"
    separator = "｜" if os.name == "nt" else "|"
    assert export_stem("歌名 | 歌词（26.11.23）", clip, "", 1, used) == f"歌名 {separator} 歌词（26.11.23）"
    assert export_stem(" ../A\\B:*?<> ", clip, "", 1, used) == "_A_B_"
    assert export_stem(" _a_b_ ", clip, "", 2, used) == "_a_b_ (2)"
    assert export_stem(" _a_b_ ", clip, "", 3, used) == "_a_b_ (3)"
    assert export_stem("  ..  ", clip, "", 4, used) == "clip"
    assert export_stem("CON", clip, "", 5, used) == "_CON"
    assert export_stem("歌" * 100, clip, "", 6, used) == "歌" * 66
    missing = Clip(start_ms=0, end_ms=2000, title=" ")
    assert export_stem("{title} {performer} {artist} {source}", missing, "", 1, used) == "未命名歌曲 未填写主播 未填写原唱 录播"


def test_legacy_defaults_and_invalid_container():
    settings = ExportSettings.model_validate({"video": True, "audio": True})
    assert settings.filename_template == "clip"
    assert settings.video_format == "mp4"
    with pytest.raises(ValidationError):
        ExportSettings(video_format="webm")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    settings = Settings(root=tmp_path, data=tmp_path / "data", upstream=tmp_path / "upstream", checkpoint=tmp_path / "missing.pt")
    with TestClient(create_app(settings)) as client:
        client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
        yield client


def sample_project(source: Path):
    clips = [Clip(start_ms=3150, end_ms=4605, title="后半场"), Clip(start_ms=500, end_ms=1955, title="上半场")]
    return Project(name="录播", source_name=source.name, source_file=str(source), duration_ms=5000, source_fps=25, clips=clips)


def test_selection_api_rejects_invalid_requests_and_freezes_the_requested_revision(client, tmp_path, monkeypatch):
    studio = client.app.state.studio
    project = sample_project(tmp_path / "recording.mp4")
    studio.store.create(project)
    url = f"/api/projects/{project.id}/export"
    body = {"revision": 0, "mode": "merge", "clip_ids": [c.id for c in project.clips],
            "settings": {"video_format": "mkv", "filename_template": "{title}"}}
    for invalid in ({"clip_ids": []}, {"clip_ids": [project.clips[0].id] * 2}, {"mode": "other"},
                    {"settings": {"video": False, "audio": False}}):
        assert client.post(url, json={**body, **invalid}).status_code == 422
    assert client.post(url, json={**body, "revision": 1}).status_code == 409
    assert client.post(url, json={**body, "clip_ids": ["not-here"]}).status_code == 404

    ready, release = Event(), Event()

    def render(snapshot, clips, output, settings, *, merge, on_progress):
        on_progress(.35)
        ready.set()
        assert release.wait(5)
        assert merge and snapshot.revision == 0
        assert [clip.title for clip in clips] == ["上半场", "后半场"]
        assert settings.video_format == "mkv" and settings.filename_template == "{title}"
        output.mkdir(parents=True)
        file = output / "上半场.mkv"
        file.write_bytes(b"fixture")
        return [file]

    monkeypatch.setattr(studio.media, "render_selection", render)
    try:
        response = client.post(url, json=body)
        assert response.status_code == 202 and ready.wait(5)
        ident = response.json()["id"]
        assert studio.store.get_job(ident).progress == .35
        project.clips[1].title = "导出后的新标题"
        studio.store.save(project, 0)
    finally:
        release.set()
        studio.runner.close()
    job = studio.store.get_job(ident)
    assert job.status == "succeeded" and job.progress == 1
    assert job.input_revision == 0
    assert job.artifacts == ["上半场.mkv", "project.snapshot.json", "export.json"]
    base = f"/api/artifacts/{ident}/"
    plan = client.get(base + "export.json").json()
    assert plan["clip_ids"] == body["clip_ids"][::-1] and plan["settings"]["video_format"] == "mkv"
    snapshot = client.get(base + "project.snapshot.json").json()
    assert snapshot["clips"][1]["title"] == "上半场"
    assert snapshot["clips"][1]["export_settings"]["video_format"] == "mp4"
    download = client.get(base + quote("上半场.mkv"))
    assert download.content == b"fixture" and quote("上半场.mkv") in download.headers["content-disposition"]


@pytest.mark.parametrize("result,expected", [
    ([], "未检测到"),
    ([Clip(start_ms=550, end_ms=1000)], "重叠"),
    ([Clip(start_ms=550, end_ms=1000), Clip(start_ms=2000, end_ms=3000)], "新增 1 个"),
])
def test_detection_reports_actual_additions(client, tmp_path, result, expected):
    studio = client.app.state.studio
    project = sample_project(tmp_path / "recording.mp4")
    studio.store.create(project)

    class Detector:
        def detect(self, *args):
            return result

    job = studio.detect(project.id, Detector())
    studio.runner.close()
    persisted = studio.store.get_job(job.id)
    assert persisted.status == "succeeded" and expected in persisted.message


@pytest.fixture
def media():
    media = FFmpegMedia()
    if not shutil.which(media.ffprobe) or not shutil.which(media.ffmpeg):
        pytest.skip("FFmpeg and FFprobe are required")
    return media


def test_merge_keeps_source_order_subtitles_and_audio_timing(client, media, tmp_path):
    if not media.capabilities()["subtitle_burn"]:
        pytest.skip("FFmpeg needs the ASS filter")
    source = tmp_path / "two colors.mp4"
    media.run(["-f", "lavfi", "-i", "color=red:size=320x180:rate=25:duration=2.4",
               "-f", "lavfi", "-i", "color=blue:size=320x180:rate=25:duration=2.6",
               "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=5",
               "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-map", "2:a",
               "-c:v", "libx264", "-c:a", "aac", str(source)])
    project = sample_project(source)
    for clip in project.clips:
        clip.subtitle = SubtitleStyle(enabled=True)
        clip.lyrics = [LyricCue(start_ms=clip.start_ms + 500, end_ms=clip.end_ms, text=clip.title)]
    studio = client.app.state.studio
    studio.store.create(project)
    settings = ExportSettings(video_format="mov", filename_template="{index} {title}", fps=30)
    plan = ExportSelection(revision=0, clip_ids=[c.id for c in project.clips], mode="merge", settings=settings)
    job = studio.export_selection(project.id, plan)
    studio.runner.close()
    job = studio.store.get_job(job.id)
    assert job.status == "succeeded", job.message
    output = studio.data / "jobs" / job.id
    video = output / "01 上半场.mov"
    assert abs(media.probe(video)[0] - 2910) < 50 and media.source_fps(video) == 30
    assert abs(media.probe(output / "01 上半场.mp3")[0] - 2910) < 40
    for index, title in enumerate(["上半场", "后半场"], 1):
        subtitle = (output / f"lyrics-{index:02}.ass").read_text(encoding="utf-8")
        assert title in subtitle and "0:00:00.50,0:00:01.45" in subtitle

    def pixel(seconds):
        return subprocess.check_output([media.ffmpeg, "-loglevel", "error", "-ss", str(seconds), "-i", str(video),
                                        "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])

    assert pixel(.25)[0] > 200 and pixel(1.75)[2] > 200


def test_separate_video_and_merged_audio_only(media, tmp_path):
    source = tmp_path / "recording.mp4"
    media.run(["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-f", "lavfi", "-i",
               "sine=frequency=440:sample_rate=44100", "-t", "5", "-c:v", "libx264", "-c:a", "aac", str(source)])
    project = sample_project(source)
    settings = ExportSettings(video_format="mkv", filename_template="同名", audio=False)
    events = []
    files = media.render_selection(project, project.clips, tmp_path / "separate", settings, merge=False,
                                   on_progress=events.append)
    assert [p.name for p in files] == ["同名.mkv", "同名 (2).mkv"]
    assert all(abs(media.probe(path)[0] - 1455) < 80 for path in files)
    assert events == sorted(events) and .5 < events[-1] < 1

    audio_source = tmp_path / "recording.flac"
    media.run(["-i", str(source), "-vn", "-c:a", "flac", str(audio_source)])
    project.source_file, project.has_video = str(audio_source), False
    with pytest.raises(ValueError, match="MP3"):
        media.render_selection(project, project.clips, tmp_path / "sound", settings, merge=True)
    files = media.render_selection(project, project.clips, tmp_path / "sound", ExportSettings(video=False), merge=True)
    assert [p.name for p in files] == ["clip.mp3"]
    assert abs(media.probe(files[0])[0] - 2910) < 40
