import httpx
import pytest

from studio import song_lyrics as lyrics


# Synthetic text. The hook repeats with two different responses.
HOOK = "把漫天星星收进透明口袋"
REPLY = "把星河寄给遥远的家"
SONG = "\n".join([
    "[ti:星河]", "作词：匿名测试", "树叶沉默地走向冬天",
    HOOK, "每一次分别都要等到春天", "等山那边的火光再度亮起",
    HOOK, REPLY, "远方没有人替我作答",
    HOOK, "每一次分别都要等到春天", "别忘记那些没寄出的信",
    HOOK, REPLY,
])
EXPECTED = f"{HOOK} {REPLY}"
ROW = {"trackName": "星河", "artistName": "测试乐队", "plainLyrics": SONG}


@pytest.fixture(autouse=True)
def replies(monkeypatch):
    calls, responses = [], []

    def get(url, *, params, headers, timeout):
        assert "VTuberSongCut" in headers["User-Agent"] and 0 < timeout <= 3
        calls.append((url, params))
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response, request=httpx.Request("GET", url))

    lyrics._query.cache_clear()
    monkeypatch.setattr(lyrics, "_next_request", {})
    monkeypatch.setattr(lyrics.httpx, "get", get)
    yield calls, responses
    lyrics._query.cache_clear()


def test_repeated_hook_and_adjacent_response():
    assert lyrics.chorus_line("星河", SONG) == EXPECTED
    stamped = "\n".join(f"[00:{i:02d}.10]{line}" for i, line in enumerate(SONG.splitlines()))
    assert lyrics.chorus_line("星河", stamped) == EXPECTED
    assert lyrics.chorus_line("星河", SONG.replace(REPLY, "\n" + REPLY)) != EXPECTED


def test_one_line_and_no_invented_phrase():
    text = "\n".join(["从前", HOOK, "后来", "天亮了", HOOK])
    assert lyrics.chorus_line("星河", text) == HOOK
    assert not lyrics.chorus_line("星河", text.replace(HOOK, "啦啦啦啦啦啦啦啦啦啦"))
    assert not lyrics.chorus_line("星河", text.replace(HOOK, "作词：不能显示这一句"))
    assert not lyrics.chorus_line("星河", text.replace(HOOK, "第一段只有一个句子", 1))
    assert not lyrics.chorus_line("星河", text.replace("从前", HOOK).rsplit(HOOK, 1)[0])


def test_no_translated_or_foreign_passages(replies):
    for name in ("Spring", "夜の歌", "冬날", "1234", ""):
        assert lyrics.find_lyric(name) == ("", "")
        assert not lyrics.chorus_line(name, SONG)
    assert not lyrics.chorus_line("星河", "春を歌う\n" + SONG)
    assert not lyrics.chorus_line("星河", "Just a test\n" * 10 + SONG)
    assert not replies[0]


def test_exact_track_match_metadata_only_and_cache(replies):
    calls, responses = replies
    responses.append([dict(ROW, artistName="另一乐队"), ROW])
    for _ in range(2):
        assert lyrics.find_lyric("星河（Live）", "测试乐队") == (EXPECTED, "LRCLIB · 重复副歌")
    assert calls == [("https://lrclib.net/api/search", {"track_name": "星河", "artist_name": "测试乐队"})]


def test_same_title_without_artist_is_ambiguous(replies):
    calls, responses = replies
    responses.append([ROW, dict(ROW, artistName="另一乐队")])
    assert lyrics.find_lyric("星河") == ("", "")
    assert len(calls) == 1


def test_skip_bad_or_mismatching_results_and_use_fallback(replies):
    _, responses = replies
    responses.extend([[None, {}, dict(ROW, instrumental=True), dict(ROW, artistName="另一乐队"),
                       dict(ROW, trackName="星河二号"), dict(ROW, plainLyrics=[])],
                      [dict(ROW, plainLyrics=None, syncedLyrics=SONG)]])
    assert lyrics.find_lyric("星河", "测试乐队") == (EXPECTED, "AMLL · 重复副歌")


def test_provider_failure_does_not_poison_cache(replies):
    _, responses = replies
    responses.extend([httpx.ReadTimeout("unavailable"), httpx.ConnectError("offline"), [ROW]])
    assert lyrics.find_lyric("星河") == ("", "")
    assert lyrics.find_lyric("星河") == (EXPECTED, "LRCLIB · 重复副歌")


def test_respect_retry_after(replies):
    calls, responses = replies
    responses.extend([httpx.Response(429, headers={"Retry-After": "30"},
                                     request=httpx.Request("GET", "https://lrclib.net/api/search")),
                      [ROW], [dict(ROW, trackName="夏风")]])
    assert lyrics.find_lyric("星河")[1].startswith("AMLL")
    assert lyrics.find_lyric("夏风")[1].startswith("AMLL")
    assert sum("lrclib.net/" in url for url, _ in calls) == 1
