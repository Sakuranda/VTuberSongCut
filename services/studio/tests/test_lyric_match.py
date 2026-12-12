import json
from threading import Event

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


def test_active_recording_holds_work(monkeypatch, tmp_path):
    monkeypatch.setenv("SONGCUT_SONG_IDLE_ONLY", "1")
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(tmp_path))
    (tmp_path / "test.flv").touch()
    stopped = Event()
    stopped.set()
    assert song_search.identify(tmp_path / "foo", 80000, "ffmpeg", stopping=stopped)["status"] == "error"


def test_weak_lyrics_and_network_error_keep_clues(monkeypatch, tmp_path):
    monkeypatch.setattr(song_search, "_busy", lambda: False)
    monkeypatch.setattr(song_search, "_local", lambda *a: {
        "status": "uncertain", "message": "弱匹配", "candidates": [{"title": "夜晚"}]})
    monkeypatch.setattr(song_search.song_identification, "identify",
                        lambda *a: {"status": "error", "message": "请求失败"})
    result = song_search.identify(tmp_path / "test", 80000, "ffmpeg", stopping=Event())
    assert result["status"] == "uncertain" and "请求失败" in result["message"]
    assert result["candidates"] == [{"title": "夜晚"}]
