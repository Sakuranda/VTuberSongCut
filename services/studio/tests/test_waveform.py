import io
import wave

from fastapi.testclient import TestClient

from studio.api import create_app
from studio.config import Settings
from studio.adapters.media import FFmpegMedia


def test_both_timelines_show_real_audio_peaks(tmp_path, monkeypatch):
    monkeypatch.setenv("SONGCUT_SERVER", "0")
    monkeypatch.setattr(FFmpegMedia, "probe", lambda self, path: (2000, False))
    audio = io.BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setparams((1, 1, 8000, 0, "NONE", ""))
        stream.writeframes(bytes([128]) * 8000 + bytes([80, 176]) * 4000)
    files = {"file": ("test.wav", audio.getvalue())}
    settings = Settings(tmp_path, tmp_path / "data", tmp_path / "upstream", tmp_path / "missing.pt")
    with TestClient(create_app(settings)) as client:
        client.headers["x-studio-token"] = client.get("/api/session").json()["token"]
        project = client.post("/api/projects/upload", files=files).json()
        dataset = client.app.state.training.create_dataset("test", "test")
        base = f"/api/training/datasets/{dataset['id']}/samples"
        sample = client.post(base, data={"revision": 0}, files=files).json()["samples"][0]
        peaks = client.get(f"/api/projects/{project['id']}/waveform").json()
        assert len(peaks) == 40 and max(peaks[:19]) <= 1 and min(peaks[21:]) >= 47
        assert client.get(f"{base}/{sample['id']}/waveform").json() == peaks
        assert client.get(f"{base}/absent/waveform").status_code == 404
