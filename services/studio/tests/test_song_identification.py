import asyncio
import io
import subprocess
import sys
from types import SimpleNamespace
import wave

import httpx
import imageio_ffmpeg
import pytest

from studio import song_identification as songs


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("No network requests are allowed in recognition tests")

    monkeypatch.setattr(httpx.AsyncClient, "post", unexpected)
    monkeypatch.setattr(songs, "_next_request", 0)
    monkeypatch.setattr(songs, "_limited_until", 0)
    monkeypatch.setattr(songs, "REQUEST_INTERVAL", 0)


@pytest.mark.parametrize("duration, count", [(8500, 1), (23000, 1), (24000, 2), (35000, 2),
                                            (36000, 3), (45000, 3), (300000, 3)])
def test_sample_positions_never_overlap(duration, count):
    starts = sorted(songs._positions(duration))
    assert len(starts) == count
    assert starts[0] >= 0 and starts[-1] + min(duration, 12000) <= duration
    assert all(b - a >= 12000 for a, b in zip(starts, starts[1:]))


@pytest.fixture
def tone(tmp_path):
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    path = tmp_path / "合成单声道.m4a"
    subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=333:duration=36", "-c:a", "aac", str(path)], check=True)
    return path, ffmpeg


def test_sample_has_exact_wav_length_and_ignores_silent_side(tone):
    path, ffmpeg = tone
    with wave.open(io.BytesIO(songs._sample(path, ffmpeg, 12000, False))) as f:
        assert (f.getnchannels(), f.getframerate(), f.getnframes()) == (1, 16000, 192000)
    assert not songs._sample(path, ffmpeg, 12000, True)


def test_optional_shazamio_forwards_signature_only(tone, monkeypatch):
    pytest.importorskip("shazamio")
    path, ffmpeg = tone
    bodies = []

    async def capture(self, url, *, json, headers):
        assert url.startswith("https://amp.shazam.com/discovery/v5/zh-CN/CN/")
        assert set(json) == {"signature", "timestamp", "timezone", "geolocation", "context"}
        assert set(json["signature"]) == {"uri", "samplems"}
        assert json["signature"]["samplems"] == 12000
        assert json["signature"]["uri"].startswith("data:audio/vnd.shazam.sig;base64,")
        assert json["geolocation"] == json["context"] == {}
        assert str(path) not in str(json)
        bodies.append(json)
        return httpx.Response(200, json=hit("人工合成测试"))

    monkeypatch.setattr(httpx.AsyncClient, "post", capture)
    assert songs.identify(path, 36000, ffmpeg)["status"] == "matched"
    assert len(bodies) == 2


def hit(title="想い出 （现场）"):
    return dict(matches=[dict(id="123")], track=dict(title=title, subtitle="演唱者", key="123"))


MISS = dict(matches=[])


def recognize(monkeypatch, answers, duration=90000):
    calls = []
    closed = []

    class Provider:
        def __init__(self, **options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closed.append(True)

        async def recognize(self, sample):
            calls.append(sample)
            if len(calls) > len(answers):
                pytest.fail("Unexpected recognition request")
            reply = answers[len(calls) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

    monkeypatch.setitem(sys.modules, "shazamio", SimpleNamespace(Shazam=Provider))
    monkeypatch.setattr(songs, "_sample", lambda path, ffmpeg, start, side: (start, side))
    result = songs.identify("not-read.mp4", duration)
    assert closed
    return result, calls


def test_agreement_across_mixes_keeps_original_spelling_and_evidence(monkeypatch):
    reply = hit()
    reply["track"]["sections"] = [{"type": "LYRICS", "text": ["首行", "次行"]}]
    monkeypatch.setitem(sys.modules, "studio.song_lyrics",
                        SimpleNamespace(chorus_line=lambda title, text: text.splitlines()[0]))
    out, calls = recognize(monkeypatch, [reply, MISS, MISS, hit()])
    assert out["status"] == "matched" and out["title"] == "想い出 （现场）"
    assert out["artist"] == "演唱者" and len(out["candidates"]) == 1
    assert out["lyric"] == "首行" and out["lyric_source"] == "Shazam"
    assert "次行" not in str(out)
    evidence = out["candidates"][0]["evidence"]
    assert "混音 #123" in evidence and "伴奏 #123" in evidence
    assert calls[0][0] != calls[-1][0] and calls[-1][1]


@pytest.mark.parametrize("answers, status, count", [
    ([MISS] * 6, "unknown", 0),
    ([hit(), hit("另一首")], "uncertain", 2),
    ([hit(), MISS, MISS, MISS, MISS], "uncertain", 1),
    ([hit(), TimeoutError("private")], "uncertain", 1),
    ([{"error": "private"}], "error", 0),
    ([RuntimeError("private")], "error", 0),
])
def test_no_guess_from_weak_or_conflicting_data(monkeypatch, answers, status, count):
    out, _ = recognize(monkeypatch, answers)
    assert out["status"] == status and len(out["candidates"]) == count
    assert out["title"] == out["artist"] == "" and "private" not in str(out)


def test_one_location_cannot_count_as_agreement(monkeypatch):
    out, calls = recognize(monkeypatch, [hit()], duration=12000)
    assert out["status"] == "uncertain" and calls == [(0, False)]


def test_optional_dependency_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "shazamio", None)
    result = songs.identify("not-read.mp4", 90000)
    assert result["status"] == "error" and "shazamio" in result["message"]


def request(post):
    transport = songs._Signatures(SimpleNamespace(post=post))
    payload = dict(signature=dict(uri="data:audio/vnd.shazam.sig;base64,AA", samplems=12000),
                   timestamp=1, timezone="UTC")
    return asyncio.run(transport.request("POST", "https://amp.shazam.com/test", headers={}, json=payload))


def test_bounded_retry_and_spacing(monkeypatch):
    waits = []
    responses = iter([httpx.Response(503), httpx.Response(200, json=MISS)])

    async def record(delay):
        waits.append(delay)

    async def post(*args, **kwargs):
        return next(responses)

    monkeypatch.setattr(songs.asyncio, "sleep", record)
    monkeypatch.setattr(songs, "REQUEST_INTERVAL", 6)
    assert request(post) == MISS and 5 < waits[-1] <= 6


def test_limited_request_stops_immediately(monkeypatch):
    async def post(*args, **kwargs):
        return httpx.Response(429, headers={"Retry-After": "9" * 5000})

    with pytest.raises(songs._LookupError, match="限流"):
        request(post)
    monkeypatch.setitem(sys.modules, "shazamio", SimpleNamespace(Shazam=None))
    assert "限流" in songs.identify("not-read.mp4", 30000)["message"]
    assert 0 < songs._limited_until - songs.time.monotonic() <= 3600
