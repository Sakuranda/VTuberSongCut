"""Short Chinese chorus suggestions. Only track metadata goes to lyric services.

Neither service publishes per-line popularity. Look for a repeated passage in
the full track and label the result accordingly. A missing line is acceptable.
"""
from collections import Counter, defaultdict
from functools import lru_cache
import random
import re
import threading
import time
import unicodedata

import httpx


_HAN = re.compile(r"[\u3400-\u9fff]")
_FOREIGN = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af\uff66-\uff9f]")
_STAMP = re.compile(r"\[\d+:\d+(?:[.:]\d+)?\]|<\d+:\d+(?:[.:]\d+)?>")
_CREDITS = re.compile(
    r"作词|作詞|作曲|填词|填詞|编曲|編曲|录音|錄音|制作人|製作人|监制|監製|混音|母带|母帶|"
    r"和声|和聲|出品|发行|發行|版权|版權|未经|未經|禁止|www\.|https?://|[:：]"
)
_VERSION = re.compile(r"\s*\((?:live|现场版|現場版|原版|完整版|伴奏|伴奏版|instrumental)\)$", re.I)
_SERVICES = (
    ("LRCLIB", "https://lrclib.net/api/search"),
    ("AMLL", "https://api.amll.dev/v1/lrclib/search"),
)
_USER_AGENT = "VTuberSongCut v0.1.0 (https://github.com/Sakuranda/VTuberSongCut)"


class _AmbiguousTrack(Exception):
    pass


def _key(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _chinese_title(title: str) -> bool:
    return bool(_HAN.search(title) and not _FOREIGN.search(title))


def chorus_line(title: str, lyrics: str) -> str:
    """Pick one line or two consecutive lines repeated in separate passages."""
    if not lyrics or not _chinese_title(title) or _FOREIGN.search(lyrics):
        return ""
    lines, numbers = [], []
    for n, raw in enumerate(lyrics.splitlines()):
        text = _STAMP.sub("", raw).strip()
        if text and not text.startswith("[") and not _CREDITS.search(text):
            lines.append(" ".join(text.split()).strip("，,。.!！？?…～~"))
            numbers.append(n)
    # Avoid quoting a translation pasted between lines of an English song.
    if len(lines) < 5 or sum(bool(_HAN.search(s)) for s in lines) < .75 * len(lines):
        return ""

    keys = [_key(line) if re.fullmatch(r"[\u3400-\u9fff，。！？、,!? ]+", line) else ""
            for line in lines]
    positions = defaultdict(list)
    for i, key in enumerate(keys):
        if len(key) < 4:
            continue
        positions[(key,)].append(i)
        # A line break can divide a single hook. Never join unrelated lines.
        if i and numbers[i] == numbers[i-1] + 1 and len(keys[i-1]) >= 4 and keys[i-1] != key:
            positions[(keys[i-1], key)].append(i-1)

    name = _key(title)
    frequency = Counter(keys)
    best, result = -1, ""
    for phrase, indexes in positions.items():
        if indexes[-1] - indexes[0] < 3:
            continue
        text = " ".join(lines[indexes[0]:indexes[0]+len(phrase)])
        words = "".join(phrase)
        if not 8 <= len(words) <= 28 or len(text) > 30 or len(set(words)) < 5 or words == name:
            continue
        # Favour a refrain's opening line when the response varies. A title
        # echo and a repeated second half distinguish it from short fillers.
        score = (min(len(indexes), 4) + min(frequency[phrase[0]], 6)
                 + 3 * (len(phrase) == 2) + 2 * (len(name) >= 2 and name in words)
                 + len(set(name) & set(words)) / max(1, len(set(name))))
        if score > best:
            best, result = score, text
    return result


def _select(rows: list, title: str, artist: str) -> str:
    matches = defaultdict(list)
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("instrumental"):
            continue
        track, singer = row.get("trackName"), row.get("artistName")
        if not isinstance(track, str) or not isinstance(singer, str) or _key(track) != _key(title):
            continue
        if not _key(singer) or _FOREIGN.search(singer) or (artist and _key(singer) != _key(artist)):
            continue
        lines = matches[_key(singer)]
        lyrics = row.get("plainLyrics") or row.get("syncedLyrics")
        if not isinstance(lyrics, str) or lyrics in seen:
            continue
        seen.add(lyrics)
        line = chorus_line(title, lyrics)
        if line:
            lines.append(line)
    # Different singers can have entirely different songs with the same title.
    if len(matches) > 1:
        raise _AmbiguousTrack
    options = next(iter(matches.values()), [])
    votes = Counter(_key(line) for line in options)
    return max(options, default="", key=lambda line: (votes[_key(line)], len(set(title) & set(line))))


_lock = threading.Lock()
_next_request: dict[str, float] = {}


@lru_cache(maxsize=512)
def _query(url: str, title: str, artist: str) -> str:
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    # LRCLIB asks clients to serialize requests and to honour Retry-After.
    # Only cache the selected short line. Transient failures are retryable.
    with _lock:
        delay = _next_request.get(url, 0) - time.monotonic()
        if delay > .5:
            raise httpx.HTTPError("Lyric service cooling down")
        if delay > 0:
            time.sleep(delay)
        response = httpx.get(url, params=params, headers={"User-Agent": _USER_AGENT}, timeout=2.5)
        _next_request[url] = time.monotonic() + .4
        if response.status_code == 429:
            wait = response.headers.get("Retry-After", "")
            _next_request[url] += (int(wait) if wait.isdecimal() else 60) * random.uniform(1, 1.2)
        response.raise_for_status()
    rows = response.json()
    return _select(rows, title, artist) if isinstance(rows, list) else ""


def find_lyric(title: str, artist: str = "") -> tuple[str, str]:
    """Return (short line, evidence) or two empty strings if inconclusive."""
    title = _VERSION.sub("", unicodedata.normalize("NFKC", title.strip()))
    artist = artist.strip()
    if not _chinese_title(title) or _FOREIGN.search(artist):
        return "", ""
    for source, url in _SERVICES:
        try:
            line = _query(url, title, artist)
        except _AmbiguousTrack:
            return "", ""
        except (httpx.HTTPError, ValueError):
            continue
        if line:
            return line, f"{source} · 重复副歌"
    return "", ""
