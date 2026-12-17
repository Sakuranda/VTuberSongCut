"""Multi-source online lyric search with automatic API failover and strict phrase verification.

Only short normalized lyric excerpts from local transcription are queried; audio
files and full transcripts are never uploaded, and matches still require the
same multi-phrase n-gram agreement as the offline FTS5 lyric index.
"""
from __future__ import annotations

import html
import logging
import os
import re
import threading
import time

import httpx

log = logging.getLogger(__name__)

DEFAULT_APIS = "qqmusic,netease,lrclib,amll"
REQUEST_SPACING = 0.35
DEFAULT_COOLDOWN = 60.0
_TAG = re.compile(r"<[^>]+>")
_CLAUSE_SPLIT = re.compile(r"[，,。.!！？?；;：:\n\r\t]+")
_USER_AGENT = "VTuberSongCut/0.1 (+https://github.com/Sakuranda/VTuberSongCut)"

_lock = threading.Lock()
_next_request: dict[str, float] = {}
_cooldown_until: dict[str, float] = {}


def configured_apis() -> list[str]:
    raw = os.getenv("SONGCUT_LYRIC_SEARCH_APIS", DEFAULT_APIS).strip()
    if not raw or raw.lower() in {"0", "none", "off", "false", "disabled"}:
        return []
    items = []
    for part in raw.split(","):
        item = part.strip()
        if item and item not in items:
            items.append(item)
    return items


def enabled() -> bool:
    return bool(configured_apis())


def reset_state() -> None:
    with _lock:
        _next_request.clear()
        _cooldown_until.clear()


def _clean_html(value: str) -> str:
    return _TAG.sub("", html.unescape(value or "")).replace("\r\n", "\n").strip()


def extract_queries(transcript: str, limit: int = 3) -> list[str]:
    """Select up to `limit` distinct, high-entropy Chinese phrases across the transcript."""
    from .lyric_match import normalize

    raw_parts = [p.strip() for p in _CLAUSE_SPLIT.split(transcript) if p.strip()]
    chunks: list[str] = []
    for part in raw_parts:
        words = [normalize(w) for w in part.split() if normalize(w)]
        buf = ""
        for word in words:
            if len(word) > 14:
                if len(buf) >= 6:
                    chunks.append(buf)
                buf = ""
                for offset in (0, max(0, (len(word) - 10) // 2), max(0, len(word) - 10)):
                    piece = word[offset:offset + 10]
                    if len(piece) >= 6:
                        chunks.append(piece)
            elif len(buf) + len(word) <= 13:
                buf += word
            else:
                if len(buf) >= 6:
                    chunks.append(buf)
                buf = word
        if len(buf) >= 6:
            chunks.append(buf)

    valid: list[str] = []
    for chunk in chunks:
        if 6 <= len(chunk) <= 14 and len(set(chunk)) >= 4:
            if not any(chunk in prev or prev in chunk for prev in valid):
                valid.append(chunk)
    if len(valid) <= limit:
        return valid
    # Sample evenly across early, middle, and late positions so medleys surface both songs.
    indices = [round(i * (len(valid) - 1) / (limit - 1)) for i in range(limit)]
    return [valid[i] for i in dict.fromkeys(indices)]


def _wait_slot(api_key: str) -> bool:
    now = time.monotonic()
    with _lock:
        if _cooldown_until.get(api_key, 0.0) > now:
            return False
        delay = max(0.0, _next_request.get(api_key, 0.0) - now)
        _next_request[api_key] = now + delay + REQUEST_SPACING
    if delay > 0:
        time.sleep(delay)
    return True


def _mark_cooldown(api_key: str, seconds: float = DEFAULT_COOLDOWN) -> None:
    with _lock:
        _cooldown_until[api_key] = time.monotonic() + min(1800.0, max(15.0, seconds))


def _http_request(client: httpx.Client, api_key: str, method: str, url: str, **kwargs) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(2):
        if not _wait_slot(api_key):
            raise httpx.HTTPError(f"{api_key} is cooling down")
        try:
            resp = client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.8)
                continue
            _mark_cooldown(api_key, 45.0)
            raise
        if resp.status_code == 429:
            retry = resp.headers.get("Retry-After", "").strip()
            wait = float(retry) if retry.isdecimal() else 90.0
            _mark_cooldown(api_key, wait)
            resp.raise_for_status()
        if resp.status_code >= 500:
            if attempt == 0:
                time.sleep(0.8)
                continue
            _mark_cooldown(api_key, 45.0)
            resp.raise_for_status()
        if not resp.is_success:
            _mark_cooldown(api_key, 30.0)
            resp.raise_for_status()
        return resp
    raise last_exc or httpx.HTTPError(f"{api_key} request failed")


def _query_qqmusic(client: httpx.Client, phrase: str) -> list[dict]:
    resp = _http_request(
        client,
        "qqmusic",
        "GET",
        "https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
        params={
            "ct": 24,
            "qqmusic_ver": 1298,
            "remoteplace": "txt.yqq.lyric",
            "aggr": 0,
            "catZhida": 1,
            "lossless": 0,
            "sem": 1,
            "t": 7,
            "p": 1,
            "n": 6,
            "w": phrase,
            "format": "json",
        },
        headers={"Referer": "https://y.qq.com/", "User-Agent": "Mozilla/5.0"},
    )
    payload = resp.json()
    items = ((payload.get("data") or {}).get("lyric") or {}).get("list") or []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _clean_html(str(item.get("songname") or ""))
        singers = [s.get("name", "").strip() for s in (item.get("singer") or []) if isinstance(s, dict) and s.get("name")]
        lyrics = _clean_html(str(item.get("content") or ""))
        if title and lyrics:
            rows.append(dict(title=title, artist=" / ".join(singers), lyrics=lyrics, provider="Whisper · QQ音乐歌词"))
    return rows


def _query_netease(client: httpx.Client, phrase: str) -> list[dict]:
    resp = _http_request(
        client,
        "netease",
        "POST",
        "https://music.163.com/api/cloudsearch/pc",
        data={"s": phrase, "type": 1006, "limit": 6, "offset": 0},
        headers={"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0"},
    )
    payload = resp.json()
    items = ((payload.get("result") or {}).get("songs")) or []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("name") or "").strip()
        artists = [a.get("name", "").strip() for a in (item.get("ar") or item.get("artists") or [])
                   if isinstance(a, dict) and a.get("name")]
        raw_lyrics = item.get("lyrics")
        text = ""
        if isinstance(raw_lyrics, list):
            text = "\n".join(_clean_html(str(line)) for line in raw_lyrics if line)
        elif isinstance(raw_lyrics, dict):
            lines = raw_lyrics.get("txt")
            if isinstance(lines, list):
                text = "\n".join(_clean_html(str(line)) for line in lines if line)
            elif isinstance(lines, str):
                text = _clean_html(lines)
        elif isinstance(raw_lyrics, str):
            text = _clean_html(raw_lyrics)
        song_id = item.get("id")
        if len(text) < 40 and song_id:
            try:
                detail = _http_request(
                    client,
                    "netease",
                    "GET",
                    "https://music.163.com/api/song/lyric",
                    params={"id": song_id, "lv": 1},
                    headers={"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0"},
                ).json()
                full = ((detail.get("lrc") or {}).get("lyric")) or ""
                if isinstance(full, str) and len(full) > len(text):
                    text = _clean_html(full)
            except (httpx.HTTPError, ValueError):
                pass
        if title and text:
            rows.append(dict(title=title, artist=" / ".join(artists), lyrics=text, provider="Whisper · 网易云歌词"))
    return rows


def _query_lrclib_like(client: httpx.Client, api_key: str, url: str, label: str, phrase: str) -> list[dict]:
    resp = _http_request(
        client,
        api_key,
        "GET",
        url,
        params={"q": phrase},
        headers={"User-Agent": _USER_AGENT},
    )
    items = resp.json()
    if not isinstance(items, list):
        return []
    rows = []
    for item in items[:8]:
        if not isinstance(item, dict) or item.get("instrumental"):
            continue
        title = str(item.get("trackName") or item.get("title") or "").strip()
        artist = str(item.get("artistName") or item.get("artist") or "").strip()
        lyrics = item.get("plainLyrics") or item.get("syncedLyrics") or item.get("lyrics") or ""
        if title and isinstance(lyrics, str) and lyrics.strip():
            rows.append(dict(title=title, artist=artist, lyrics=lyrics, provider=f"Whisper · {label}"))
    return rows


def _query_provider(client: httpx.Client, spec: str, phrase: str) -> list[dict]:
    key = spec.lower()
    if key == "qqmusic":
        return _query_qqmusic(client, phrase)
    if key == "netease":
        return _query_netease(client, phrase)
    if key == "lrclib":
        return _query_lrclib_like(client, "lrclib", "https://lrclib.net/api/search", "LRCLIB", phrase)
    if key == "amll":
        return _query_lrclib_like(client, "amll", "https://api.amll.dev/v1/lrclib/search", "AMLL", phrase)
    if spec.startswith(("http://", "https://")):
        return _query_lrclib_like(client, spec, spec, "自定义歌词API", phrase)
    raise ValueError(f"Unknown lyric search provider: {spec}")


def lookup_online(transcript: str) -> dict:
    """Query configured lyric APIs with automatic failover and verify against full transcript."""
    apis = configured_apis()
    if not apis or not transcript.strip():
        return {}
    phrases = extract_queries(transcript)
    if not phrases:
        return {}

    from .lyric_match import format_ranked_matches, rank_song_rows

    collected: list[dict] = []
    with httpx.Client(timeout=6.0, trust_env=False) as client:
        for spec in apis:
            api_key = spec.lower() if not spec.startswith(("http://", "https://")) else spec
            with _lock:
                if _cooldown_until.get(api_key, 0.0) > time.monotonic():
                    continue
            provider_rows: list[dict] = []
            failed = False
            for phrase in phrases:
                try:
                    provider_rows.extend(_query_provider(client, spec, phrase))
                except (httpx.HTTPError, ValueError) as exc:
                    log.warning("Lyric API %s failed on phrase query, switching provider: %s", spec, exc)
                    failed = True
                    break
            if provider_rows:
                collected.extend(provider_rows)
                ranked = rank_song_rows(collected, transcript)
                outcome = format_ranked_matches(ranked)
                if outcome.get("status") == "matched" and not failed:
                    return outcome
    if not collected:
        return {}
    return format_ranked_matches(rank_song_rows(collected, transcript))
