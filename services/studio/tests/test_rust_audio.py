"""Synthetic-only native parity checks. Build the release binary before running."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
from threading import Barrier
from time import perf_counter

import pytest

from studio import model_probe
from studio.adapters import rust_audio as native
from studio.adapters.waveform import waveform

np = pytest.importorskip("numpy")
ROOT = Path(__file__).resolve().parents[3]
BIN = ROOT / "crates/songcut-audio/target/release/songcut-audio"
FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not FFMPEG, reason="install ffmpeg")
requires_native = pytest.mark.skipif(not BIN.is_file(), reason="build songcut-audio")


@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_AUDIO_BIN", str(BIN))
    monkeypatch.setenv("SONGCUT_DATA", str(tmp_path))
    monkeypatch.setenv("AUTOSLICER_FFMPEG", FFMPEG)
    source = tmp_path / "stereo fixture.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=size=32x32:rate=2:duration=13",
                    "-f", "lavfi", "-i", "aevalsrc=0.6*sin(2*PI*440*t)|0.3*cos(2*PI*733*t):s=44100:d=12.073",
                    "-c:v", "ffv1", "-c:a", "pcm_s16le", str(source)], check=True)
    return source


def cli(*args, stdin=None):
    return json.loads(subprocess.check_output([BIN, *args], input=stdin, timeout=30))


@pytest.fixture
def python_only(monkeypatch):
    monkeypatch.setenv("SONGCUT_DISABLE_RUST_AUDIO", "1")


@pytest.mark.parametrize("disabled", [True, False], ids=["disabled", "missing"])
def test_runtime_fallback(media, monkeypatch, disabled):
    if disabled:
        monkeypatch.setenv("SONGCUT_DISABLE_RUST_AUDIO", "1")
        monkeypatch.setattr(native, "find_audio_binary", lambda settings: pytest.fail("disabled"))
    else:
        monkeypatch.delenv("SONGCUT_DISABLE_RUST_AUDIO", raising=False)
        monkeypatch.setattr(native, "find_audio_binary", lambda settings: None)
    peaks = waveform(FFMPEG, media, 12073)
    levels = model_probe.stereo_levels(media, 1.35, 1.27)
    assert len(peaks) == 242 and all(type(peak) is int for peak in peaks)
    assert levels.shape == (12, 2) and levels.dtype == np.float32
    assert np.isfinite(levels).all()


@requires_native
def test_runtime_native_disk_hits(media, monkeypatch):
    monkeypatch.delenv("SONGCUT_DISABLE_RUST_AUDIO", raising=False)
    original = subprocess.Popen
    calls = []

    def counted(command, **kwargs):
        assert Path(command[0]) == BIN.resolve()
        calls.append(command[1])
        return original(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", counted)
    peaks = waveform(FFMPEG, media, 12073)
    levels = model_probe.stereo_levels(media, 1.35, 1.27)
    assert len(peaks) == 242 and all(type(peak) is int for peak in peaks)
    assert levels.shape == (12, 2) and levels.dtype == np.float32
    assert model_probe.stereo_levels(media, 0, .05).shape == (0, 2)
    assert len(list((media.parent / "cache/audio").glob("native-*.json"))) == 3
    assert waveform(FFMPEG, media, 12073) == peaks
    np.testing.assert_array_equal(model_probe.stereo_levels(media, 1.35, 1.27), levels)
    assert calls == ["waveform", "levels", "levels"]


@requires_native
def test_single_pass_parity_and_timing(media, python_only):
    before = native.cache_key(media, "")
    options = ["--input", media, "--duration-ms", "12073", "--buckets", "120000"]
    peaks = cli("waveform", *options)
    levels = cli("levels", "--input", media)
    start = perf_counter()
    reference = waveform(FFMPEG, media, 12073)
    db = model_probe.stereo_levels(media, 0, 12.073)
    elapsed = perf_counter() - start
    start = perf_counter()
    both = cli("analyze", *options)
    native_time = perf_counter() - start
    assert both["peaks"] == peaks["peaks"] == reference
    assert both["buckets"] == len(reference) == 242
    for name in ("mid_rms", "side_rms", "total_rms", "dbfs", "total_dbfs"):
        assert both[name] == levels[name]
    assert db.shape == (120, 2)
    np.testing.assert_allclose(both["dbfs"], db, atol=2e-5, rtol=0)
    np.testing.assert_allclose(both["total_rms"], np.hypot(both["mid_rms"], both["side_rms"]), atol=1e-7)
    assert native.cache_key(media, "") == before
    print(f"peaks={len(reference)} max_db_error={np.max(np.abs(db-both['dbfs'])):.8g} "
          f"Python={elapsed*1000:.2f}ms Rust={native_time*1000:.2f}ms")


@requires_native
def test_seek_and_partial_window(media, python_only):
    expected = model_probe.stereo_levels(media, 1.35, 1.27)
    actual = native.compute_stereo_levels(media, 1.35, 1.27)
    assert actual.shape == (12, 2)
    np.testing.assert_allclose(actual, expected, atol=2e-5, rtol=0)
    assert native.compute_stereo_levels(media, 0, 0.05).shape == (0, 2)


@pytest.mark.parametrize("encoding,dtype,scale", [("f32le", "<f4", 1), ("s16le", "<i2", 32768)])
@requires_native
def test_pcm(encoding, dtype, scale):
    samples = np.repeat([[0., 0.], [.5, .5], [.5, -.5], [.5, 0.]], 800, axis=0)
    raw = (samples * scale).astype(dtype).tobytes()
    result = cli("levels", "--input", "-", "--pcm-format", encoding, stdin=raw)
    np.testing.assert_allclose(result["mid_rms"], [0, .5, 0, .25])
    np.testing.assert_allclose(result["side_rms"], [0, 0, .5, .25])
    np.testing.assert_allclose(result["total_dbfs"], [-120, -6.0206, -6.0206, -9.0309], atol=1e-5)
    result = cli("waveform", "--input", "-", "--duration-ms", "800", "--buckets", "2",
                 "--pcm-format", encoding, stdin=raw)
    assert result["peaks"] == [64, 64]


@requires_native
def test_logmel(tmp_path, monkeypatch):
    samples = np.random.default_rng(731).normal(0, .08, 64000).astype("<f4")
    samples[:4000] = 0
    output = tmp_path / "mel.npy"
    command = [BIN, "logmel", "--input", "-", "--output", output]
    assert subprocess.run(command, input=b"\0" * 128, capture_output=True).returncode != 0
    assert not output.exists()
    subprocess.run(command, input=samples.tobytes(), check=True)
    actual = np.load(output)
    assert actual.shape == (80, 201) and actual.dtype == np.float32
    assert np.isfinite(actual).all() and actual[:, 100].mean() > actual[:, 0].mean()
    np.testing.assert_allclose(actual[:, 0], np.log(1e-5), atol=1e-6)
    assert subprocess.run(command, input=b"", capture_output=True).returncode != 0
    np.testing.assert_array_equal(np.load(output), actual)

    # Periodic Hann, centered reflect padding, HTK spacing without area normalization.
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(samples, 512, mode="reflect"), 1024)[::320]
    power = abs(np.fft.rfft(windows * np.hanning(1025)[:-1])) ** 2
    edges = 700 * (10 ** np.linspace(np.log10(1 + 20/700), np.log10(1 + 8000/700), 82) - 1)
    slopes = edges[:, None] - np.fft.rfftfreq(1024, 1/16000)
    widths = np.diff(edges)[:, None]
    filters = np.maximum(0, np.minimum(-slopes[:-2] / widths[:-1], slopes[2:] / widths[1:]))
    expected = np.log(filters @ power.T + 1e-5)
    np.testing.assert_allclose(actual, expected, atol=1e-6, rtol=0)
    print(f"NumPy mel max_error={np.max(abs(actual-expected)):.8g}")
    upstream = ROOT / "upstream/AutoSlicer-v2/src"
    if (upstream / "features.py").exists():
        monkeypatch.syspath_prepend(str(upstream))
        torch = pytest.importorskip("torch")
        pytest.importorskip("torchaudio")
        from features import LogMel
        expected = LogMel()(torch.from_numpy(samples))[0].numpy()
        print(f"AutoSlicer mel max_error={np.max(abs(actual-expected)):.8g}")
        np.testing.assert_allclose(actual, expected, atol=1e-4, rtol=0)


@requires_native
def test_cache_and_singleflight(media, monkeypatch):
    original = subprocess.run
    calls = []
    barrier = Barrier(6)

    def counted(command, **kwargs):
        calls.append(command[1])
        return original(command, **kwargs)

    def request(_):
        barrier.wait(timeout=10)
        return native.analyze_audio(media, 12073)

    monkeypatch.setattr(subprocess, "run", counted)
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(request, range(6)))
    assert results[0] and all(result == results[0] for result in results)
    assert native.analyze_audio(media, 12073) == results[0]
    mel = native.compute_logmel(media)
    assert mel.shape[0] == 80
    np.testing.assert_array_equal(mel, native.compute_logmel(media))
    assert calls == ["analyze", "logmel"]
    directory = media.parent / "cache/audio"
    unrelated = directory / "other.json"
    unrelated.write_text("{}")
    next(directory.glob("native-*.json")).write_text("{}")
    assert native.analyze_audio(media, 12073) == results[0]
    assert len(calls) == 3
    native.cleanup_audio_cache(max_bytes=0)
    assert list(directory.iterdir()) == [unrelated]


@requires_native
def test_fallback_and_cache_failure(media, monkeypatch, caplog, python_only):
    assert native.compute_waveform(media, 12073, ffmpeg="/missing/ffmpeg") is None
    monkeypatch.setenv("SONGCUT_DATA", str(media.parent / "not-directory"))
    (media.parent / "not-directory").write_text("blocked")
    assert native.compute_waveform(media, 12073) == waveform(FFMPEG, media, 12073)
    monkeypatch.setattr(native, "find_audio_binary", lambda settings: None)
    assert native.compute_waveform(media, 12073) is None
    assert native.compute_stereo_levels(media) is None
    assert native.analyze_audio(media, 12073) is None
    assert caplog.records[-1].reason == "missing_binary"


@requires_native
def test_source_identity_and_mono_parity(tmp_path, monkeypatch, python_only):
    monkeypatch.setenv("SONGCUT_DATA", str(tmp_path))
    monkeypatch.setenv("SONGCUT_AUDIO_BIN", str(BIN))
    source = tmp_path / "mono.wav"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=877:duration=1.007",
                    "-ar", "8000", str(source)], check=True)
    key = native.cache_key(source, "a")
    assert key != native.cache_key(source, "b")
    both = native.analyze_audio(source, 1007, ffmpeg=FFMPEG)
    assert both["peaks"] == waveform(FFMPEG, source, 1007)
    assert both["side_rms"] == [0.] * 10
    assert native.cache_key(source, "a") == key
    replacement = tmp_path / "replacement.wav"
    replacement.write_bytes(bytes(source.stat().st_size))
    assert native.cache_key(replacement, "a") != key
    replacement.replace(source)
    assert native.cache_key(source, "a") != key
    assert native.analyze_audio(source, 1007, ffmpeg=FFMPEG) is None
