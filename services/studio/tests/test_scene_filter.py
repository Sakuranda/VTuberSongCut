from pathlib import Path
import shutil
import subprocess

import pytest

from studio import scene_filter
from studio.domain import Clip


def test_scene_check_is_opt_in(tmp_path, monkeypatch):
    clips = [Clip(start_ms=0, end_ms=2000)]
    monkeypatch.delenv("SONGCUT_SCENE_MODEL", raising=False)
    monkeypatch.setattr(scene_filter, "_frame", lambda *_: pytest.fail("unexpected decode"))
    source = tmp_path / "a.flv"
    assert scene_filter.filter_clips(source, clips) == clips
    path = tmp_path / "scene.npz"
    monkeypatch.setenv("SONGCUT_SCENE_MODEL", str(path))
    assert scene_filter.filter_clips(source, clips) == clips
    path.write_bytes(b"corrupt")
    assert scene_filter.filter_clips(source, clips) == clips


@pytest.fixture
def samples(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    # Synthetic templates only. The private broadcaster samples stay out of Git.
    frame = np.random.default_rng(1).integers(0, 256, (198, 352), dtype=np.uint8)
    path = tmp_path / "scene.npz"
    np.savez(path, avatar=frame[146:181, 272:302], map=frame[13:39, 322:348],
             bar=frame[163:175, 137:214], score=frame[35:52, 119:180], roster=frame[130:184, 245:281])
    monkeypatch.setenv("SONGCUT_SCENE_MODEL", str(path))
    blank = np.zeros_like(frame)
    avatar = blank.copy()
    avatar[146:181, 272:302] = frame[146:181, 272:302]
    game = avatar.copy()
    game[13:39, 322:348] = frame[13:39, 322:348]
    match = blank.copy()
    match[35:52, 119:180] = frame[35:52, 119:180]
    match[130:184, 245:281] = frame[130:184, 245:281]
    return blank, avatar, game, match


def test_votes_retain_covers_and_require_game_interface(samples, monkeypatch):
    blank, avatar, game, match = samples
    clips = [Clip(start_ms=i, end_ms=i+1000) for i in range(0, 5000, 1000)]
    frames = iter([blank]*5 + [avatar]*5 + [game, avatar, avatar, blank, blank]
                  + [match]*3 + [blank]*2 + [game]*2 + [blank]*3)
    times = []

    def sample(ffmpeg, source, timestamp):
        times.append(timestamp)
        return next(frames)

    monkeypatch.setattr(scene_filter, "_frame", sample)
    assert scene_filter.filter_clips(Path("a.flv"), clips) == [clips[0], clips[1], clips[4]]
    assert times == list(range(100, 5000, 200))


def test_decode_failure_keeps_clip_and_checks_next(samples, monkeypatch):
    _, _, game, _ = samples
    clips = [Clip(start_ms=i, end_ms=i+1000) for i in (0, 1000)]

    def sample(ffmpeg, source, timestamp):
        if timestamp == 900:
            raise subprocess.TimeoutExpired("ffmpeg", 20)
        return game

    monkeypatch.setattr(scene_filter, "_frame", sample)
    assert scene_filter.filter_clips(Path("a.flv"), clips) == [clips[0]]


def test_cutscene_needs_persistent_avatar_and_gameplay_before_and_after(samples, monkeypatch):
    blank, avatar, game, _ = samples
    clip = Clip(start_ms=180000, end_ms=300000)
    frames = {60000: game, 120000: blank, 360000: game, 420000: blank}
    monkeypatch.setattr(scene_filter, "_frame", lambda f, p, t: frames.get(t, avatar))
    assert not scene_filter.filter_clips(Path("cutscene.flv"), [clip])
    frames[360000] = blank
    assert scene_filter.filter_clips(Path("cover.flv"), [clip]) == [clip]
    frames.update({360000: game, 192000: blank, 216000: blank})
    assert scene_filter.filter_clips(Path("cover.flv"), [clip]) == [clip]


def test_hidden_game_overlay_recovers_between_minute_marks(samples, monkeypatch):
    _, avatar, game, _ = samples
    clip = Clip(start_ms=180000, end_ms=240000)
    monkeypatch.setattr(scene_filter, "_frame", lambda f, p, t: game if t in (90000, 330000) else avatar)
    assert scene_filter.filter_clips(Path("game.flv"), [clip]) == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_real_ffmpeg_frame(tmp_path):
    pytest.importorskip("numpy")
    source = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=160x120:color=white",
                    "-t", "1", "-c:v", "mpeg4", str(source)], check=True)
    frame = scene_filter._frame("ffmpeg", source, 250)
    assert frame.shape == (198, 352) and frame.mean() > 240


def test_quiet_playback_requires_calibration_and_stereo_evidence(monkeypatch):
    np = pytest.importorskip("numpy")
    levels = np.tile([-34., -44.], (600, 1))
    monkeypatch.setattr("studio.model_probe.stereo_levels", lambda *_: levels)
    clip = Clip(start_ms=10000, end_ms=70000)
    monkeypatch.delenv("SONGCUT_QUIET_PLAYBACK_DBFS", raising=False)
    assert not scene_filter._quiet_playback(Path("clip.flv"), clip)
    monkeypatch.setenv("SONGCUT_QUIET_PLAYBACK_DBFS", "-26")
    assert scene_filter._quiet_playback(Path("clip.flv"), clip)
    levels[:15, 0] = -19
    assert not scene_filter._quiet_playback(Path("clip.flv"), clip)
    levels[:, 0] = -34
    levels[:, 1] = -120
    assert not scene_filter._quiet_playback(Path("clip.flv"), clip)
    levels[:, 1] = -44
    clip.end_ms = 180000
    assert not scene_filter._quiet_playback(Path("clip.flv"), clip)


def test_additional_hud_requires_same_pair_on_three_distinct_frames(samples, tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    blank = samples[0]
    rng = np.random.default_rng(33)
    path = tmp_path / "scene.npz"
    with np.load(path) as data:
        model = dict(data)
    model["layout_boxes"] = np.array([[[50, 50, 16, 16], [100, 60, 16, 16]],
                                      [[30, 90, 16, 16], [80, 90, 16, 16]]])
    for i in range(2):
        for j in range(2):
            model[f"layout_{i}_{j}"] = rng.integers(0, 256, (16, 16), dtype=np.uint8)
    np.savez(path, **model)

    def frame(*patches):
        view = blank.copy()
        for i, j in patches:
            x, y, w, h = model["layout_boxes"][i, j]
            view[y+2:y+h+2, x+3:x+w+3] = model[f"layout_{i}_{j}"]
        return view

    game = frame((0, 0), (0, 1))
    other = frame((1, 0), (1, 1))
    partial = frame((0, 0), (1, 1))
    sequence = iter([game]*3 + [blank]*2 + [other]*2 + [game]*2 + [blank] + [partial]*5)
    monkeypatch.setattr(scene_filter, "_frame", lambda *_: next(sequence))
    clips = [Clip(start_ms=i, end_ms=i+50000) for i in (0, 50000, 100000)]
    assert scene_filter.filter_clips(Path("test.mp4"), clips) == clips[1:]


def test_invalid_additional_layout_preserves_base_filter(samples, tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    path = tmp_path / "scene.npz"
    with np.load(path) as data:
        model = dict(data)
    # A duplicated region must never amount to two independent votes.
    patch = samples[2][146:181, 272:302]
    model.update(layout_boxes=np.array([[[272, 146, 30, 35]]*2]),
                 layout_0_0=patch, layout_0_1=patch)
    np.savez(path, **model)
    sequence = iter([samples[1]]*5 + [samples[2]]*5)
    monkeypatch.setattr(scene_filter, "_frame", lambda *_: next(sequence))
    clips = [Clip(start_ms=i, end_ms=i+2000) for i in (0, 2000)]
    assert scene_filter.filter_clips(Path("test.mp4"), clips) == clips[:1]
