import json
from pathlib import Path
import shutil
import pytest
from fastapi.testclient import TestClient
from studio.api import create_app
from studio.config import Settings
from studio.store import Store
from studio.model_library import ModelLibrary, checksum
from studio.model_probe import validate_postprocess


@pytest.fixture
def setup(tmp_path, monkeypatch):
    config = Settings(root=tmp_path, data=tmp_path / "data", upstream=tmp_path / "upstream", checkpoint=tmp_path / "absent.pt")
    (config.upstream / "src").mkdir(parents=True)
    (config.upstream / "src/infer.py").write_text("", encoding="utf-8")
    def probe(self, checkpoint=None):
        if checkpoint and checkpoint.read_bytes() == b"invalid":
            raise ValueError("模型校验失败")
        result = {"architecture": "crnn", "classes": 1, "devices": [{"id": "auto", "available": True, "label": "自动"},
                  {"id": "cpu", "available": True, "label": "CPU"}], "automatic_device": "cpu"}
        if checkpoint and checkpoint.read_bytes() == b"model two":
            result["songcut_postprocess"] = {"merge_gap_s": 12, "max_gap_s": 12}
        return result
    monkeypatch.setattr(ModelLibrary, "probe", probe)
    return config


def test_model_registry_copies_deduplicates_and_survives_restart(setup, tmp_path):
    store = Store(setup.data / "db")
    library = ModelLibrary(setup, store)
    source = tmp_path / "my-singer.pt"
    source.write_bytes(b"test validated checkpoint")
    model = library.register_file(source, "我的主播")
    duplicate = library.register_file(source, "重复导入")
    assert duplicate.id == model.id
    source.unlink()
    reopened = ModelLibrary(setup, Store(store.path))
    info, owned = reopened.resolve(model.id)
    assert info.name == "我的主播" and owned.is_file()
    assert len(reopened.list()) == 1


def test_changed_model_is_rejected_even_if_size_is_unchanged(setup, tmp_path):
    library = ModelLibrary(setup, Store(setup.data / "db"))
    source = tmp_path / "model.pt"
    source.write_bytes(b"original")
    info = library.register_file(source, "模型")
    _, path = library.resolve(info.id)
    path.write_bytes(b"modified")
    with pytest.raises(ValueError, match="校验记录"):
        library.resolve(info.id)


def test_invalid_model_never_registers_and_staging_is_cleaned(setup, tmp_path):
    library = ModelLibrary(setup, Store(setup.data / "db"))
    source = tmp_path / "model.pt"
    source.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        library.register_file(source, "无效模型")
    assert library.list() == []
    assert list(library.folder.iterdir()) == []


def test_selection_is_explicit_and_project_scoped(setup, monkeypatch):
    from studio.adapters.media import FFmpegMedia
    from studio.adapters.autoslicer import AutoSlicerDetector
    monkeypatch.setattr(FFmpegMedia, "probe", lambda *args: (60_000, True))
    monkeypatch.setattr(FFmpegMedia, "source_fps", lambda *args: 25)
    calls = []
    monkeypatch.setattr(AutoSlicerDetector, "detect", lambda self, *args: calls.append(self) or [])
    app = create_app(setup)
    with TestClient(app) as client:
        auth = {"X-Studio-Token": client.get("/api/session").json()["token"]}
        model = client.post("/api/models/upload", headers=auth, files={"file": ("我的主播.pt", b"model one")}, data={"name": "主播甲"}).json()
        second = client.post("/api/models/upload", headers=auth, files={"file": ("other.pth", b"model two")}, data={"name": "主播乙"}).json()
        project = client.post("/api/projects/upload", headers=auth, files={"file": ("vod.mp4", b"fake")}).json()
        url = '/api/projects/' + project['id']
        assert client.post(url + '/detect', headers=auth).status_code == 422
        body = {"revision": 0, "clips": [], "detector_model_id": second['id'], "detector_device": "cpu"}
        assert client.put(url, headers=auth, json=body).status_code == 200
        assert client.get(url).json()['detector_model_id'] == second['id']
        response = client.post(url + '/detect', headers=auth)
        assert response.status_code == 202
        job = response.json()
        assert job['model_id'] == second['id'] and job['model_name'] == '主播乙'
        assert job['model_sha256'] == second['sha256'] and job['device'] == 'cpu'
        assert client.get('/api/models/' + model['id'] + '/download').content == b'model one'
    assert len(calls) == 1 and calls[0].checkpoint.name == second['sha256'] + '.pt'
    assert model["metadata"] == {}
    assert calls[0].postprocess == second["metadata"]["songcut_postprocess"] == {"merge_gap_s": 12, "max_gap_s": 12}


@pytest.mark.parametrize("profile", [
    None, [], {"frame_rate": 4}, {"on_threshold": 1.1}, {"off_threshold": .75},
    {"median_s": float("nan")}, {"min_song_s": float("inf")}, {"merge_gap_s": -1},
    {"pad_after_s": "5"}, {"max_gap_s": True}, {"pad_before_s": 100000},
    {"split_long_s": 0}, {"split_long_s": 119}, {"split_long_s": 1801},
])
def test_invalid_cut_profile_is_rejected(profile):
    with pytest.raises(ValueError, match="切歌"):
        validate_postprocess(profile)


def test_long_song_profile_splits_only_at_sustained_music_transitions(monkeypatch):
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy.ndimage")
    from studio import model_probe

    levels = np.tile([-26., -37.], (6000, 1))
    # The first dip is near the start and a drop in the voice alone isn't enough.
    levels[250:260] = [-60, -90]
    levels[990:1000, 0] = -58
    levels[1995:2005] = [-60, -90]
    levels[3995:4005] = [-60, -90]
    segment = dict(start=20, end=620, cut_start=15, cut_end=625)
    monkeypatch.setattr(model_probe, "stereo_levels", lambda *args: levels)
    parts = list(model_probe.split_medleys([segment], "input", 350, 36))
    assert [p["start"] for p in parts] == pytest.approx([20, 220, 420], abs=1)
    assert parts[0]["cut_start"] == 15 and parts[-1]["cut_end"] == 625
    assert all(a["cut_end"] == b["cut_start"] for a, b in zip(parts, parts[1:]))
    assert model_probe.pause_splits(levels, 350, 310) == []
    assert model_probe.pause_splits(levels[:3000], 350, 36) == []
    levels[:, 1] = -120
    assert model_probe.pause_splits(levels, 350, 36) == []
    levels[:] = [-24, -34]
    assert model_probe.pause_splits(levels, 350, 36) == []


def test_resegment_uses_upstream_and_shares_overlapping_padding(setup, tmp_path):
    from studio.adapters.autoslicer import AutoSlicerDetector
    pytest.importorskip("numpy")
    pytest.importorskip("scipy.ndimage")
    upstream = Path(__file__).resolve().parents[3] / "upstream/AutoSlicer-v2/src/postprocess.py"
    if not upstream.is_file():
        pytest.skip("original AutoSlicer is not installed")
    shutil.copyfile(upstream, setup.upstream / "src/postprocess.py")
    (setup.upstream / "src/infer.py").write_text("""
import json, sys
import numpy as np
from pathlib import Path
from postprocess import probs_to_segments
out = Path(sys.argv[sys.argv.index('--out-dir') + 1])
probs = np.r_[np.ones(200), np.zeros(25), np.ones(200)]
np.save(out / 'vod.probs.npy', probs)
data = dict(duration_s=136, segments=probs_to_segments(probs, total_duration_s=136))
(out / 'vod.segments.json').write_text(json.dumps(data))
""", encoding="utf-8")
    setup.checkpoint.write_bytes(b"stub")
    detector = AutoSlicerDetector(setup.upstream, setup.checkpoint)
    source, output = tmp_path / "vod.wav", tmp_path / "output"
    assert len(detector.detect(source, output, 136000)) == 1
    detector.postprocess = {"merge_gap_s": 6, "max_gap_s": 6}
    left, right = detector.detect(source, output, 136000)
    assert left.start_ms == 0 and right.end_ms == 136000
    assert left.end_ms == right.start_ms == 68000
    data = json.loads((output / "vod.segments.json").read_text(encoding="utf-8"))
    assert data["songcut_postprocess"] == detector.postprocess
    assert data["segments"][1]["cut_start"] == 68


def test_training_http_rejects_duplicates_stale_annotation_and_unreviewed_start(setup, monkeypatch):
    from studio.adapters.media import FFmpegMedia
    monkeypatch.setattr(FFmpegMedia, "probe", lambda *args: (60_000, True))
    app = create_app(setup)
    with TestClient(app) as client:
        auth = {"X-Studio-Token": client.get('/api/session').json()['token']}
        dataset = client.post('/api/training/datasets', headers=auth, json={"name": "第一版", "target_name": "小歌"}).json()
        url = '/api/training/datasets/' + dataset['id']
        upload = client.post(url + '/samples', headers=auth, data={"revision": 0}, files={"file": ("sample.mp4", b"unique")})
        assert upload.status_code == 201
        updated = upload.json()
        duplicate = client.post(url + '/samples', headers=auth, data={"revision": updated['revision']}, files={"file": ("renamed.mp4", b"unique")})
        assert duplicate.status_code == 422
        sample = updated['samples'][0]
        data = {"revision": 0, "reviewed": True, "split": "train", "regions": [{"start_ms": 0, "end_ms": 5000, "label": "target"}]}
        assert client.put(url + '/samples/' + sample['id'], headers=auth, json=data).status_code == 409
        assert client.post(url + '/train', headers=auth, json={"revision": updated['revision'], "settings": {}}).status_code == 422
        assert app.state.training.jobs() == []
