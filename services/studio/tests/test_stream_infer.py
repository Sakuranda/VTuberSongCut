from io import BytesIO
import json
from pathlib import Path
import shutil
import wave

import pytest

from studio import stream_infer as stream
from studio.adapters import autoslicer


class ShortReads(BytesIO):
    """Exercise fragmented reads including a split float and forbid seeking."""
    def readinto(self, buf):
        assert len(buf) <= 4 * (stream.WINDOW * stream.FRAME + 1)
        return super().readinto(buf[:19997])

    def seek(self, *args):
        raise AssertionError("a decoder pipe cannot seek")


@pytest.mark.parametrize("samples", [
    16000, 64 * 16000, 64 * 16000 + 1, 96 * 16000 - 1, 153 * 16000 + 900,
])
def test_overlapping_audio_windows_keep_every_mel_frame_once(samples):
    np = pytest.importorskip("numpy")
    pcm = np.arange(samples, dtype="<f4")
    windows = []

    def frontend(audio):
        assert len(audio) <= stream.WINDOW * stream.FRAME
        # Encodes each frame's original sample index, discarding artificial edges.
        mel = np.full(len(audio) // stream.HOP + 1, -1, dtype=np.float32)
        mel[:len(audio[::stream.HOP])] = audio[::stream.HOP]
        if audio[0] > 0:
            mel[:stream.CONTEXT * stream.POOL] = -2
        if audio[-1] != pcm[-1]:
            mel[-stream.CONTEXT * stream.POOL:] = -2
        return mel

    for mel, total, final in stream.mel_windows(ShortReads(pcm.tobytes()), frontend):
        windows.append(mel)
    assert total == samples and final
    actual = np.concatenate(windows)
    assert len(actual) == samples // stream.HOP + 1
    np.testing.assert_array_equal(actual[:len(pcm[::stream.HOP])], pcm[::stream.HOP])


@pytest.mark.parametrize("samples,windows_expected", [
    (600 * 16000, [30001]),
    (600 * 16000 + 1, [30001, 1501]),
    (600 * 16000 + 640, [30001, 1503]),
    (2400 * 16000, [30001, 30001, 30001, 30001, 6001]),
])
def test_long_recording_matches_upstream_frame_offsets_and_overlap(samples, windows_expected):
    np = pytest.importorskip("numpy")

    class Silence:
        # Simulate 40 minutes of audio without constructing a whole recording.
        remaining = samples * 4

        def readinto(self, buf):
            size = min(self.remaining, len(buf))
            self.remaining -= size
            return size

    windows = []

    def predict(mel):
        windows.append(mel.shape[-1])
        return np.full(mel.shape[-1] // stream.POOL, len(windows) / 10, dtype=np.float32)

    def frontend(audio):
        return np.zeros((1, 1, len(audio) // stream.HOP + 1))

    probs, total = stream.predict_stream(Silence(), frontend, predict)
    assert windows == windows_expected
    assert total == samples and probs.shape == (samples // stream.FRAME + 1,) and probs.dtype == np.float32
    expected, counts = np.zeros_like(probs), np.zeros_like(probs)
    for i, frames in enumerate(windows):
        start = int(i * 570 * 3.125)
        expected[start:start + frames // 16] += (i + 1) / 10
        counts[start:start + frames // 16] += 1
    np.testing.assert_allclose(probs, expected / np.maximum(counts, 1))


def test_bad_audio_and_invalid_outputs_do_not_create_silent_results():
    np = pytest.importorskip("numpy")
    for data in (b"", b"abc", bytes(100)):
        with pytest.raises(ValueError):
            stream.predict_stream(BytesIO(data), None, None)
    for output in (np.zeros(1), np.full(3, np.nan)):
        with pytest.raises(ValueError, match="概率"):
            stream.predict_stream(BytesIO(bytes(4 * 16000)), lambda _: np.zeros(51), lambda _: output)


@pytest.mark.parametrize("enabled,packaged,expected", [
    ("1", False, True), ("0", False, False), ("1", True, False),
])
def test_only_opted_in_source_workers_use_streaming(tmp_path, monkeypatch, enabled, packaged, expected):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/infer.py").touch()
    checkpoint = tmp_path / "model.pt"
    checkpoint.touch()
    monkeypatch.setenv("SONGCUT_STREAM_INFER", enabled)
    monkeypatch.setattr(autoslicer, "frozen", lambda: packaged)
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if expected:
            assert kwargs["env"]["OMP_NUM_THREADS"] == "2"
        (tmp_path / "vod.segments.json").write_text('{"segments":[]}')
        return autoslicer.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(autoslicer.subprocess, "run", run)
    detector = autoslicer.AutoSlicerDetector(tmp_path, checkpoint, python="model-python",
                                             postprocess={"min_song_s": 15})
    assert detector.detect(tmp_path / "vod.mp4", tmp_path, 60000) == []
    assert commands[0][:2] == ["model-python", "-u"]
    assert Path(commands[0][2]).name == ("stream_infer.py" if expected else "infer.py")
    assert Path(commands[1][2]).name == "model_probe.py" and "--resegment" in commands[1]


@pytest.mark.parametrize("classes", [1, 4])
def test_real_worker_matches_model_and_resegments(tmp_path, monkeypatch, classes):
    repository = Path(__file__).resolve().parents[3] / "upstream/AutoSlicer-v2"
    if not (repository / "src/models.py").is_file() or not shutil.which("ffmpeg"):
        pytest.skip("AutoSlicer or ffmpeg is not installed")
    np = pytest.importorskip("numpy")
    torch = pytest.importorskip("torch")
    pytest.importorskip("torchaudio")
    pytest.importorskip("scipy")
    monkeypatch.syspath_prepend(str(repository / "src"))
    monkeypatch.setenv("SONGCUT_STREAM_INFER", "1")
    from features import LogMel
    from models import build_model

    options = dict(channels=[2, 2, 2, 2], rnn_hidden=8, n_out=classes)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(7)
        model = build_model("crnn", **options).eval()
        with torch.no_grad():
            model.head[-1].bias[int(classes > 1)] = 4.
    checkpoint = tmp_path / "model.pt"
    torch.save(dict(args=dict(model="crnn", model_kwargs=json.dumps(options)), model=model.state_dict()), checkpoint)
    source = tmp_path / "原始录播.wav"
    audio = np.random.default_rng(3).integers(-8000, 8000, 70 * 16000, dtype="<i2")
    with wave.open(str(source), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        f.writeframes(audio.tobytes())
    profile = {"min_song_s": 10, "pad_after_s": 0}
    detector = autoslicer.AutoSlicerDetector(repository, checkpoint, postprocess=profile)
    clips = detector.detect(source, tmp_path, 70000)
    assert len(clips) == 1 and clips[0].start_ms == 0
    data = json.loads((tmp_path / "原始录播.segments.json").read_text(encoding="utf-8"))
    assert data["duration_s"] == 70 and data["input"] == str(source) and data["songcut_postprocess"] == profile
    probs = np.load(tmp_path / "原始录播.probs.npy", allow_pickle=False)
    with torch.inference_mode():
        mel = LogMel()(torch.from_numpy(audio).float() / 32768)
        logits = model(mel)[0]
        expected = logits.softmax(-1)[:, 1] if classes > 1 else logits.sigmoid()
        np.testing.assert_allclose(probs[:len(expected)], expected.numpy(), atol=1e-6)
    assert probs.shape == (219,) and probs[-1] == 0
