import json
import sys
from types import SimpleNamespace

import pytest

from studio import model_probe

np = pytest.importorskip("numpy")


def track(start, end):
    return dict(start=start+3, end=end-3, cut_start=start, cut_end=end)


def test_joint_decode_respects_short_rest_and_preserves_vocal_cores(monkeypatch):
    calls = []
    levels = np.tile([-23., -42.], (740, 1))
    levels[220:233] = [-57., -87.]  # brief musical rest within a fading vocal
    levels[500:550] = [-29., -83.]  # accompaniment stops while the host talks
    levels[650:672, 1] = -61.  # the next intro has a soft edge

    def decode(source, start, duration):
        calls.append((source, start, duration))
        return levels

    monkeypatch.setattr(model_probe, "stereo_levels", decode)
    left, right = track(0, 40), track(114, 180)
    probs = np.full(1800, .45)
    probs[400:550] = .32
    probs[550:900] = .10
    model_probe.refine_boundaries([left, right], "recording", probs, 10, 180)
    assert calls == [("recording", 40, 74)]
    assert left["cut_end"] == pytest.approx(90, abs=.2)
    assert right["cut_start"] == pytest.approx(95, abs=.2)
    assert left["end"] == 37 and right["start"] == 117


def test_long_intro_chooses_local_dip_after_early_talking(monkeypatch):
    levels = np.tile([-29., -43.], (860, 1))
    levels[:70] = [-45., -90.]
    levels[270:290] = [-47., -54.]
    probs = np.full(1500, .44)
    probs[:340] = .1
    monkeypatch.setattr(model_probe, "stereo_levels", lambda *_: levels)
    song = track(86, 150)
    model_probe.refine_boundaries([song], "recording", probs, 10, 150)
    assert song["cut_start"] == pytest.approx(28, abs=1)


@pytest.mark.parametrize("mid,side,expected", [(-24, -41, 83), (-35, -49, 60), (-26, -30, 60), (-20, -110, 60)])
def test_continuous_backing_needs_centred_voice_and_sustained_scores(monkeypatch, mid, side, expected):
    calls = []

    def decode(source, start, duration):
        calls.append((start, duration))
        return np.tile([mid, side], (round(duration * 10), 1))

    monkeypatch.setattr(model_probe, "stereo_levels", decode)
    song = track(0, 60)
    probs = np.full(800, .1)
    probs[:166] = .45
    model_probe.refine_boundaries([song], "recording", probs, 2, 400)
    assert song["cut_end"] == pytest.approx(expected, abs=.5)
    assert calls == [(60, 92)]


def test_weak_or_adjacent_edges_never_decode_and_failed_decode_keeps_cuts(monkeypatch):
    songs = [track(0, 80), track(80, 160), track(162, 220)]
    before = [s.copy() for s in songs]
    monkeypatch.setattr(model_probe, "stereo_levels", lambda *_: pytest.fail("unexpected seek"))
    model_probe.refine_boundaries(songs, "recording", np.zeros(720), 2, 360)
    assert songs == before
    monkeypatch.setattr(model_probe, "stereo_levels", lambda *_: np.empty((0, 2)))
    model_probe.refine_boundaries(songs, "recording", np.ones(720), 2, 360)
    assert songs == before


def test_replay_is_opt_in_and_preserves_model_probabilities(tmp_path, monkeypatch):
    fake = SimpleNamespace(
        PostProcessConfig=lambda **options: SimpleNamespace(frame_rate=2),
        probs_to_segments=lambda *args, **kwargs: [track(0, 60)],
    )
    monkeypatch.setitem(sys.modules, "postprocess", fake)
    source = tmp_path / "input.flv"
    source.touch()
    prefix = str(tmp_path / "input")
    result = tmp_path / "input.segments.json"
    result.write_text(json.dumps(dict(input=str(source), duration_s=120)))
    probs = np.full(240, .48)
    np.save(prefix + ".probs.npy", probs)
    monkeypatch.delenv("SONGCUT_REFINE_BOUNDARIES", raising=False)
    monkeypatch.setattr(model_probe, "stereo_levels", lambda *_: pytest.fail("unexpected seek"))
    model_probe.resegment(prefix, {})
    assert json.loads(result.read_text())["segments"] == [track(0, 60)]
    monkeypatch.setenv("SONGCUT_REFINE_BOUNDARIES", "1")
    levels = np.tile([-25., -39.], (600, 1))
    levels[180:] = [-22., -90.]
    monkeypatch.setattr(model_probe, "stereo_levels", lambda *_: levels)
    for _ in range(2):
        model_probe.resegment(prefix, {})
        segment, = json.loads(result.read_text())["segments"]
        assert segment["cut_end"] == pytest.approx(78, abs=.2)
    np.testing.assert_array_equal(np.load(prefix + ".probs.npy"), probs)
