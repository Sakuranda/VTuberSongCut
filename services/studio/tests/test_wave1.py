import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import httpx
import pytest

from studio import scene_filter, song_lyrics
from studio.adapters.autoslicer import AutoSlicerDetector
from studio.api import create_app
from studio.characters import CharacterProfile
from studio.config import Settings
from studio.domain import Clip, Project
from studio.jobs import JobRunner
from studio.service import Studio
from studio.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    root.mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(root))
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    monkeypatch.delenv("SONGCUT_BILIUP_URL", raising=False)
    settings = Settings(tmp_path, tmp_path / "data", tmp_path / "engine", tmp_path / "weights")
    app = create_app(settings)
    monkeypatch.setattr(app.state.recordings, "start", lambda: None)
    with TestClient(app) as session:
        session.headers["x-studio-token"] = session.get("/api/session").json()["token"]
        yield session


def test_job_release_on_final_write_and_enqueue_failures(tmp_path, monkeypatch):
    store = Store(tmp_path / "store.db")
    runner = JobRunner(store)
    original = store.save_job

    def fail_final(job):
        if job.status == "succeeded":
            raise sqlite3.OperationalError("busy")
        original(job)

    try:
        monkeypatch.setattr(store, "save_job", fail_final)
        with pytest.raises(sqlite3.OperationalError):
            runner.submit("show", "detect", lambda _: [], wait=True)
        assert not runner.active and not runner._jobs
        monkeypatch.setattr(store, "save_job", original)
        assert runner.submit("show", "detect", lambda _: [], wait=True).status == "succeeded"
        monkeypatch.setattr(runner.pool, "submit", Mock(side_effect=RuntimeError("closed")))
        with pytest.raises(RuntimeError, match="closed"):
            runner.submit("show", "detect", lambda _: [])
        assert not runner.active and not runner._jobs
        assert store.jobs()[0].status == "failed"
    finally:
        runner.close()


def test_model_listing_does_not_wait_for_cold_probe_or_seed(client, monkeypatch):
    models = client.app.state.models
    models.config.checkpoint.write_bytes(b"model")
    entered, release, seeded = Event(), Event(), Event()
    calls = []

    def probe(checkpoint=None):
        calls.append(checkpoint)
        entered.set()
        assert release.wait(3)
        return {"devices": [], "architecture": "crnn", "classes": 1}

    original_seed = models.seed

    def seed():
        original_seed()
        seeded.set()

    monkeypatch.setattr(models, "probe", probe)
    monkeypatch.setattr(models, "seed", seed)
    try:
        assert client.get("/api/models").json()["engine_probing"]
        assert entered.wait(1)
        assert client.get("/api/models?refresh=1").json()["engine_probing"]
        assert calls == [None]
    finally:
        release.set()
    assert seeded.wait(2)
    result = client.get("/api/models").json()
    assert result["engine_ready"] and result["models"]
    assert len(calls) == 2


@pytest.mark.parametrize("field", ["source_file", "detector_model_id", "replace", "title"])
def test_desktop_detection_input_identity(tmp_path, field):
    store = Store(tmp_path / "test.db")
    source = tmp_path / "input.mp4"
    source.write_bytes(b"initial")
    project = Project(name="test", source_name=source.name, source_file=str(source), duration_ms=5000,
                      clips=[Clip(start_ms=0, end_ms=1000)])
    store.create(project)

    def detect(*args):
        latest = store.get(project.id)
        if field == "title":
            latest.clips[0].title = "human edit"
        elif field == "replace":
            source.write_bytes(b"different")
        else:
            setattr(latest, field, "other")
        store.save(latest, latest.revision)
        return [Clip(start_ms=2000, end_ms=4000)]

    runner = JobRunner(store)
    studio = Studio(tmp_path, store, runner, SimpleNamespace(detect=detect), None)
    job = studio.detect(project.id, use_scene_filter=False)
    runner.close()
    clips = store.get(project.id).clips
    if field == "title":
        assert job.status == "succeeded" and len(clips) == 2 and clips[0].title == "human edit"
    else:
        assert job.status == "failed" and len(clips) == 1


def test_zero_copy_training_reference_and_removal(client, monkeypatch):
    monkeypatch.setenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY", "0")
    library = client.app.state.recordings
    source = library.root / "94000.flv"
    source.write_bytes(b"synthetic raw")
    os.utime(source, (1, 1))
    before = source.stat()
    library.scan()
    ident = library.listing()["items"][0]["id"]
    library.store.create(Project(id=ident, source_name=source.name, source_file=str(source), name="show",
                                 duration_ms=9000, clips=[Clip(start_ms=500, end_ms=4500)]))
    url = "/api/training/datasets"
    dataset = client.post(url, json=dict(name="set", target_name="singer", character_id="94000")).json()
    samples = f"{url}/{dataset['id']}/samples"
    route = samples + "/from-recording"
    body = dict(recording_id=ident, revision=0, import_project_clips=True, split="validation")
    assert client.post(route, json={**body, "path": str(source)}).status_code == 422
    assert client.post(route, json={**body, "recording_id": str(source)}).status_code == 404
    saved = client.post(route, json=body).json()
    assert saved["character_id"] == "94000" and saved["revision"] == 1
    assert client.post(route, json=body).status_code == 409
    sample, = saved["samples"]
    assert sample["source_kind"] == "recording_reference" and sample["recording_id"] == ident
    assert sample["path"] == str(source) and not sample["reviewed"] and sample["split"] == "validation"
    assert sample["regions"] == [dict(start_ms=500, end_ms=4500, label="target")]
    route = samples + "/" + sample["id"]
    blocked = client.post(route + "/preview")
    assert blocked.status_code == 422 and blocked.json()["detail"] == "原始录播禁止生成整场预览副本"
    assert not client.request("DELETE", route, json={"revision": 1}).json()["samples"]
    assert not list(library.config.data.rglob("*.flv")) and not list(library.config.data.rglob("*.mp4"))
    assert source.stat().st_ino == before.st_ino and source.read_bytes() == b"synthetic raw"


def test_backfill_api_and_offline_tools(client, tmp_path):
    store = client.app.state.studio.store
    registry = client.app.state.characters
    for name in ("ssb", "ii7"):
        registry.save(CharacterProfile(id=name, name=name, prefix=name))
    for ident, name in (("match", "ssb-1"), ("conflict", "ii7-2"), ("unknown", "other")):
        store.create(Project(id=ident, name=name, source_name=name + ".flv", source_file="unused", duration_ms=10))
    with store.connect() as db:
        for ident, project, status, character in [("a", "match", "review", None), ("b", "match", "submitted", None),
                                                   ("c", "conflict", "review", "ssb"), ("d", "conflict", "failed", None)]:
            data = dict(id=ident, clip_id=ident, project_id=project, status=status, title="unchanged",
                        character_id=character, _video="untouched", revision=2)
            db.execute("INSERT INTO drafts VALUES (?,?,?,?)", (ident, project, ident, json.dumps(data)))
    url = "/api/characters/backfill-"
    items = client.post(url + "preview").json()["items"]
    assert {row["project_id"]: row["status"] for row in items} == {
        "match": "matched", "conflict": "conflict", "unknown": "unknown"}
    scripts = Path(__file__).resolve().parents[3] / "scripts"

    def run(name, *args):
        return subprocess.run([sys.executable, str(scripts / (name + ".py")), "--db", str(store.path), *args],
                              timeout=5, capture_output=True, text=True)

    audit = json.loads(run("audit_studio_data").stdout)
    assert audit["unassigned_count"] == 3 and len(audit["orphan_drafts"]) == 4
    script = "backfill_draft_characters"
    assert json.loads(run(script).stdout)["dry_run"]
    assert run(script, "--apply").returncode != 0 and not store.get("match").character_id
    backup = tmp_path / "backup.sqlite3"
    result = run(script, "--apply", "--backup", str(backup))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["drafts"] == 1
    assert run(script, "--apply", "--backup", str(backup)).returncode != 0
    with sqlite3.connect(backup) as database:
        assert not json.loads(database.execute("SELECT data FROM projects WHERE id='match'").fetchone()[0])["character_id"]
    assert store.get("match").character_id == "ssb" and not store.get("conflict").character_id
    with store.connect() as db:
        rows = {key: json.loads(raw) for key, raw in db.execute("SELECT id,data FROM drafts")}
    assert rows["a"]["character_id"] == "ssb" and not rows["b"]["character_id"] and not rows["d"]["character_id"]
    assert all(row["title"] == "unchanged" and row["revision"] == 2 and row["_video"] == "untouched" for row in rows.values())
    assignment = dict(project_id="unknown", character_id="ii7")
    assert client.post(url + "apply", json={"assignments": [assignment, assignment]}).status_code == 422
    assert not store.get("unknown").character_id
    assert client.post(url + "apply", json={"assignments": [assignment]}).json()["projects"] == 1
    assert store.get("unknown").character_id == "ii7"


def test_netease_wrong_artist_cannot_fall_back_to_first_song():
    response = httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"),
                              json={"result": {"songs": [{"id": 1, "name": "Same", "artists": [{"name": "Other"}]}]}})
    client = Mock()
    client.post.return_value = response
    assert song_lyrics._fetch_netease_lrc(client, "Same", "Singer") == ""
    client.get.assert_not_called()


def test_audio_veto_does_not_require_visual_template(monkeypatch):
    monkeypatch.delenv("SONGCUT_SCENE_MODEL", raising=False)
    clips = [Clip(start_ms=0, end_ms=40000), Clip(start_ms=50000, end_ms=90000)]
    monkeypatch.setattr(scene_filter, "_quiet_playback", lambda source, clip: clip.start_ms == 0)
    assert scene_filter.filter_clips(Path("test"), clips) == clips[1:]


def test_refinement_without_custom_postprocessing(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_REFINE_BOUNDARIES", "1")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/infer.py").touch()
    checkpoint = tmp_path / "voice.pt"
    checkpoint.touch()
    (tmp_path / "input.segments.json").write_text('{"segments": []}')
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", run)
    AutoSlicerDetector(tmp_path, checkpoint).detect(Path("input.mp4"), tmp_path, 1000)
    assert run.call_count == 2 and "--resegment" in run.call_args.args[0]
