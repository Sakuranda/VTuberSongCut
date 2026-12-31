import json
import os
import sqlite3
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
import wave

import imageio_ffmpeg
import pytest

from studio import lyric_match, song_search


@pytest.fixture
def index(tmp_path, monkeypatch):
    # Optional OpenCC is only required to match traditional against simplified text.
    monkeypatch.setattr(lyric_match, "_translation", lambda: {})
    songs = [
        ("清晨", "小路尽头看见那只纸做的风车今天沿着小溪慢慢升起"),
        ("夜晚", "冬日夜晚轻轻推开那扇窗屋外有微微发亮的冰雪"),
    ]
    source = tmp_path / "songs.json"
    source.write_text(json.dumps([{"title": t, "artist": "测试", "lyrics": words} for t, words in songs]))
    path = tmp_path / "test.db"
    lyric_match.build_index(path, [source])
    return path, songs


def test_index_accepts_distinctive_lyrics_and_never_returns_full_text(index):
    path, songs = index
    hit = lyric_match.lookup([path], "小路尽头 看见那只纸做的风车！今天沿着小溪慢慢升起")
    assert hit["title"] == "清晨" and hit["status"] == "matched"
    assert songs[0][1] not in json.dumps(hit, ensure_ascii=False)
    assert not lyric_match.lookup([path], "这只是聊天")
    assert not lyric_match.lookup([path], "纸做的风车" * 40)
    mixed = lyric_match.lookup([path], songs[0][1] + " " + songs[1][1])
    assert mixed["status"] == "uncertain" and len(mixed["candidates"]) == 2
    with pytest.raises(FileExistsError):
        lyric_match.build_index(path, [])


def test_local_match_avoids_online_query(monkeypatch, tmp_path):
    monkeypatch.setattr(song_search, "_busy", lambda: False)
    monkeypatch.setattr(song_search, "_local", lambda *a: {"title": "清晨", "status": "matched"})
    monkeypatch.setattr(song_search.song_identification, "identify", lambda *a: pytest.fail("network"))
    result = song_search.identify(tmp_path / "video.mp4", 90000, "ffmpeg", stopping=Event())
    assert result["title"] == "清晨"


def test_shutdown_does_not_scan_or_start_recognition(monkeypatch, tmp_path):
    monkeypatch.setattr(song_search, "_busy", lambda: pytest.fail("checked pressure while stopping"))
    monkeypatch.setattr(song_search, "_local", lambda *a: pytest.fail("started while stopping"))
    stopped = Event()
    stopped.set()
    assert song_search.identify(tmp_path / "foo", 80000, "ffmpeg", stopping=stopped)["status"] == "error"


@pytest.fixture
def speech(monkeypatch):
    windows = []
    transcripts = []

    def decode(command, **kwargs):
        windows.append((command[command.index("-ss") + 1], command[command.index("-t") + 1]))
        return SimpleNamespace(stdout=b"\x00\x01")

    def transcribe(audio, **kwargs):
        assert kwargs["without_timestamps"] is True
        return [SimpleNamespace(text="噪音", avg_logprob=-2),
                SimpleNamespace(text=transcripts.pop(0), avg_logprob=-.2)], None

    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace(
        int16=int, frombuffer=lambda *_: SimpleNamespace(astype=lambda _: 32768)))
    monkeypatch.setattr(lyric_match.subprocess, "run", decode)
    monkeypatch.setattr(lyric_match, "_engine", lambda *_: SimpleNamespace(transcribe=transcribe))
    monkeypatch.setattr(lyric_match.online_lyric_search, "lookup_online", lambda *_: pytest.fail("network"))
    return windows, transcripts


def test_first_strong_window_skips_second_decode_and_online(index, speech, tmp_path):
    path, songs = index
    windows, transcripts = speech
    transcripts.append(songs[0][1])
    hit = lyric_match.recognize_file(tmp_path / "clip.mp4", 100_000, "ffmpeg", "model", [path])
    assert hit["status"] == "matched" and hit["title"] == songs[0][0]
    assert windows == [("22000ms", "22")]


def test_second_window_completes_weak_local_evidence(index, speech, tmp_path):
    path, songs = index
    windows, transcripts = speech
    words = songs[0][1]
    transcripts.extend([words[:11], words[11:]])
    assert lyric_match.lookup([path], words[:11])["status"] == "uncertain"
    hit = lyric_match.recognize_file(tmp_path / "clip.mp4", 100_000, "ffmpeg", "model", [path])
    assert hit["status"] == "matched" and hit["title"] == songs[0][0]
    assert windows == [("22000ms", "22"), ("59000ms", "22")]


def test_online_receives_combined_words_once_and_merges_candidates(index, speech, tmp_path, monkeypatch):
    path, songs = index
    windows, transcripts = speech
    transcripts.extend([songs[0][1][:11], "只是聊两句"])
    calls = []

    def online(words):
        calls.append(words)
        return {"status": "uncertain", "candidates": [{"title": "其他候选"}]}

    monkeypatch.setenv("SONGCUT_LYRIC_SEARCH_APIS", "qqmusic")
    monkeypatch.setattr(lyric_match.online_lyric_search, "lookup_online", online)
    result = lyric_match.recognize_file(tmp_path / "clip.mp4", 60_000, "ffmpeg", "model", [path])
    assert calls == [songs[0][1][:11] + " 只是聊两句"]
    assert [c["title"] for c in result["candidates"]] == ["清晨", "其他候选"]
    assert len(windows) == 2


@pytest.mark.parametrize("duration, start", [(59_000, "17500ms"), (9_000, "0ms")])
def test_short_clip_uses_one_centered_window_and_respects_offline_mode(
        speech, tmp_path, monkeypatch, duration, start):
    windows, transcripts = speech
    transcripts.append("只是聊天")
    monkeypatch.setenv("SONGCUT_LYRIC_SEARCH_APIS", "off")
    assert lyric_match.recognize_file(tmp_path / "clip.mp4", duration, "ffmpeg", "model", []) == {}
    assert windows == [(start, "24")]


def test_legacy_transcribe_without_timestamps_argument(speech, tmp_path, monkeypatch):
    def legacy(audio, *, language, beam_size, condition_on_previous_text, temperature, max_new_tokens):
        return [SimpleNamespace(text="内容", avg_logprob=0)], None

    monkeypatch.setattr(lyric_match, "_engine", lambda *_: SimpleNamespace(transcribe=legacy))
    assert lyric_match.transcribe(tmp_path / "clip.mp4", 90_000, "ffmpeg", "model") == "内容 内容"


@pytest.mark.parametrize("cpus, configured, expected", [
    (None, None, 1), (3, None, 1), (4, None, 2), (4, "1", 1),
    (4, "bad", 2), (4, "99", 2), (8, "3", 3), (16, "99", 4), (4, "0", 1),
])
def test_whisper_threads_reserve_capacity(monkeypatch, cpus, configured, expected):
    monkeypatch.setattr(lyric_match.os, "cpu_count", lambda: cpus)
    if configured is None:
        monkeypatch.delenv("SONGCUT_WHISPER_THREADS", raising=False)
    else:
        monkeypatch.setenv("SONGCUT_WHISPER_THREADS", configured)
    assert lyric_match._threads() == expected


def test_worker_borrows_read_only_indexes_and_closes_on_eof(index, monkeypatch, capsys):
    path, songs = index
    monkeypatch.setenv("SONGCUT_LYRIC_INDEX", str(path))
    connections = []

    def send(requests):
        requests.put(b"not-json")
        for n in range(2):
            requests.put(json.dumps(dict(path=f"clip{n}.mp4", duration_ms=90_000)))
        requests.put(None)

    def recognize(*args, indexes):
        db, = indexes
        connections.append(db)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("CREATE TABLE unwanted (id INTEGER)")
        return lyric_match.lookup(indexes, songs[len(connections)-1][1])

    monkeypatch.setattr(lyric_match, "_read_requests", send)
    monkeypatch.setattr(lyric_match, "recognize_file", recognize)
    lyric_match._worker()
    bad, first, second = map(json.loads, capsys.readouterr().out.splitlines())
    assert bad == {} and first["title"] == "清晨" and second["title"] == "夜晚"
    assert connections[0] is connections[1]
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_worker_reuses_model_and_opencc_until_idle_and_single_shot_still_works(
        index, monkeypatch, tmp_path):
    # Use the real child process, FFmpeg and FTS5, without downloading optional
    # dependencies, a model, or any recording.
    path, songs = index
    trace = tmp_path / "loads"
    video = tmp_path / "测试 音轨.wav"
    with wave.open(str(video), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        audio.writeframes(b"\0\0" * 16000)
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    (tmp_path / "numpy.py").write_text(
        "from types import SimpleNamespace\nint16 = int\n"
        "def frombuffer(*args): return SimpleNamespace(astype=lambda _: 32768)\n")
    (tmp_path / "faster_whisper.py").write_text(f"""
from types import SimpleNamespace
class WhisperModel:
    def __init__(self, model, **kwargs):
        assert kwargs['cpu_threads'] == 1 and kwargs['local_files_only']
        with open({str(trace)!r}, 'a') as f: f.write('W')
    def transcribe(self, audio, **kwargs):
        return [SimpleNamespace(text={songs[0][1]!r}, avg_logprob=0)], None
""", encoding="utf-8")
    (tmp_path / "opencc.py").write_text(f"""
class OpenCC:
    def __init__(self, *args):
        with open({str(trace)!r}, 'a') as f: f.write('C')
    def convert(self, char): return char
""")
    monkeypatch.setenv("SONGCUT_SPEECH_PACKAGES", str(tmp_path))
    monkeypatch.setenv("SONGCUT_WHISPER_MODEL", "test")
    monkeypatch.setenv("SONGCUT_WHISPER_THREADS", "1")
    monkeypatch.setenv("SONGCUT_WHISPER_IDLE_SECONDS", "1")
    monkeypatch.setenv("SONGCUT_LYRIC_INDEX", str(path))
    monkeypatch.setenv("SONGCUT_LYRIC_SEARCH_APIS", "off")
    monkeypatch.setattr(song_search, "_RESPONSE_TIMEOUT", 10)
    try:
        for _ in range(2):
            assert song_search._local(video, 1000, ffmpeg)["title"] == "清晨"
        assert trace.read_text() == "WC"
        child = song_search._worker.proc
        assert child.wait(timeout=6) == 0
        assert song_search._local(video, 1000, ffmpeg)["title"] == "清晨"
        assert song_search._worker.proc is not child
        assert trace.read_text() == "WCWC"
    finally:
        song_search.shutdown_worker()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env.get("PYTHONPATH", "")
    reply = subprocess.run([sys.executable, "-m", "studio.lyric_match", "--duration-ms", "1000",
                            "--ffmpeg", ffmpeg, str(video)], env=env, timeout=10, check=True,
                           capture_output=True)
    assert json.loads(reply.stdout)["title"] == "清晨"


def test_weak_lyrics_and_network_error_keep_clues(monkeypatch, tmp_path):
    monkeypatch.setattr(song_search, "_busy", lambda: False)
    monkeypatch.setattr(song_search, "_local", lambda *a: {
        "status": "uncertain", "message": "弱匹配", "candidates": [{"title": "夜晚"}]})
    monkeypatch.setattr(song_search.song_identification, "identify",
                        lambda *a: {"status": "error", "message": "请求失败"})
    result = song_search.identify(tmp_path / "test", 80000, "ffmpeg", stopping=Event())
    assert result["status"] == "uncertain" and "请求失败" in result["message"]
    assert result["candidates"] == [{"title": "夜晚"}]


def test_online_lyric_apis_fail_over_and_verify_full_lyrics(monkeypatch):
    from studio import online_lyric_search
    import httpx

    online_lyric_search.reset_state()
    monkeypatch.setattr(online_lyric_search, "REQUEST_SPACING", 0)
    monkeypatch.setattr(lyric_match, "_translation", lambda: {})
    monkeypatch.setenv("SONGCUT_LYRIC_SEARCH_APIS", "qqmusic,netease,lrclib")
    called = []
    full_lyrics = "小路尽头看见那只纸做的风车\n今天沿着小溪慢慢升起\n远方云朵轻轻飘过山岗\n微风吹过树梢沙沙作响\n小路尽头看见那只纸做的风车"

    def fake_request(self, method, url, **kwargs):
        called.append(url)
        if "y.qq.com" in url:
            return httpx.Response(429, request=httpx.Request(method, url))
        if "music.163.com" in url:
            return httpx.Response(503, request=httpx.Request(method, url))
        return httpx.Response(200, json=[{
            "trackName": "纸风车",
            "artistName": "测试歌手",
            "plainLyrics": full_lyrics,
        }], request=httpx.Request(method, url))

    monkeypatch.setattr(httpx.Client, "request", fake_request)
    transcript = "小路尽头看见那只纸做的风车 今天沿着小溪慢慢升起"
    out = online_lyric_search.lookup_online(transcript)
    assert out["status"] == "matched"
    assert out["title"] == "纸风车" and out["artist"] == "测试歌手"
    assert any("y.qq.com" in u for u in called)
    assert any("music.163.com" in u for u in called)
    assert any("lrclib.net" in u for u in called)
    assert not online_lyric_search.lookup_online("只是随便聊两句")
