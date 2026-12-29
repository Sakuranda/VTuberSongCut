import json

import pytest
from fastapi.testclient import TestClient

from studio.api import create_app
from studio.config import Settings
from studio.domain import Clip, Job, Project
from studio.suggestions import _cues, review_suggestions

np = pytest.importorskip("numpy")


def test_export_recovery_finds_completed_analysis_and_distinguishes_manual_deletions(tmp_path, monkeypatch):
    from studio.suggestions import filter_detection

    project = Project(name="session", source_name="test.flv", source_file="test.flv", duration_ms=180000)
    recovery = Job(project_id=project.id, kind="detect", status="succeeded", model_id="other")
    inference = Job(project_id=project.id, kind="detect", status="failed")
    folder = tmp_path / inference.id
    folder.mkdir()
    (folder / "detection-complete").touch()
    (tmp_path / recovery.id).mkdir()
    (tmp_path / recovery.id / "test.segments.json").write_text("{}")
    clips = [Clip(start_ms=0, end_ms=40000), Clip(start_ms=40000, end_ms=80000)]
    segments = [dict(cut_start=0, cut_end=40), dict(cut_start=40, cut_end=80)]
    (folder / "test.segments.json").write_text(json.dumps({"input": "test.flv", "segments": segments}))
    np.save(folder / "test.probs.npy", np.full(560, .9))
    filter_detection("test.flv", clips, folder, lambda source, items: items[:1])
    monkeypatch.setattr("studio.suggestions.filter_clips", lambda source, items: [])
    args = project, [recovery, inference], tmp_path
    items = review_suggestions(*args)["items"]
    assert len(items) == 1 and items[0]["start_ms"] == 40000 and items[0]["reason_code"] == "scene_filtered"
    project.clips = clips[1:]
    items = review_suggestions(*args, use_scene_filter=False)["items"]
    assert len(items) == 1 and items[0]["start_ms"] >= 80000


def test_excludes_overlapping_edits_and_does_not_leak_scores_across_them():
    p = np.zeros(1000)
    p[:300] = .85
    p[500:520] = 1.
    p[700:] = .60
    p[798:850] = .9
    cues = _cues(p, 299500, [(55000, 104000), (0, 90000)])
    assert len(cues) == 1
    json.dumps(cues)
    _, start, end, listen = cues[0]
    assert 220000 < start <= listen <= end - 10000 and end <= 299500


def test_auditions_are_bounded_and_ranked_before_display_in_time_order():
    p = np.zeros(2100)
    for i in range(10):
        p[200*i:200*i+100] = .50 + .04*i
    cues = _cues(p, len(p) * 320, [])
    assert len(cues) == 5
    assert cues[0][1] > 300000
    assert [x[1] for x in cues] == sorted(x[1] for x in cues)


def test_review_only_reads_detection_and_respects_scene_veto(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    monkeypatch.delenv("SONGCUT_RECORDINGS", raising=False)
    settings = Settings(tmp_path, tmp_path / "data", tmp_path / "upstream", tmp_path / "missing.pt")
    with TestClient(create_app(settings)) as client:
        client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
        store = client.app.state.studio.store
        project = Project(source_name="show.mp4", source_file="show.mp4", name="show",
                          duration_ms=320000, detector_model_id="model",
                          clips=[Clip(start_ms=140000, end_ms=160000)])
        store.create(project)
        url = f"/api/projects/{project.id}/suggestions"
        assert "检测记录" in client.post(url).json()["message"]
        job = Job(kind="detect", project_id=project.id, model_id="model", status="succeeded")
        folder = settings.data / "jobs" / job.id
        folder.mkdir(parents=True)
        store.save_job(job)
        (folder / "show.segments.json").write_text(json.dumps({
            "input": "show.mp4", "segments": [{"cut_start": 0, "cut_end": 64}]}))
        path = folder / "show.probs.npy"
        assert "缺失" in client.post(url).json()["message"]
        np.save(path, np.array([float("nan")]))
        assert "损坏" in client.post(url).json()["message"]
        np.save(path, np.full(1000, .6))
        monkeypatch.setattr("studio.suggestions.filter_clips", lambda source, clips: clips[:1])
        items = client.post(url).json()["items"]
        assert len(items) == 1
        cue = items[0]
        assert 64000 <= cue["start_ms"] <= cue["listen_ms"] < cue["end_ms"] <= 140000
        assert store.get(project.id) == project
        assert store.jobs() == [job]
        project.detector_model_id = "other"
        assert not review_suggestions(project, [job], settings.data / "jobs")["items"]
