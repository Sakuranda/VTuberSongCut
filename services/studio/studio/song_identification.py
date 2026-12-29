"""Identify a review MP4 from independent, short audio fingerprints across multiple APIs.

Supports automatic failover across multiple regional Shazam discovery endpoints
as well as configurable AudD, ACRCloud, and custom HTTP recognition endpoints.
A hit identifies a recording, not necessarily its composer, original singer, or
the person singing on stream.
"""
from __future__ import annotations

import asyncio
import base64
from collections import defaultdict
import hashlib
import hmac
from importlib.util import find_spec
import io
import logging
import json
import math
from email.utils import parsedate_to_datetime
from tempfile import NamedTemporaryFile
from .runtime import data_root, resource_root
from .media_ownership import writable_root
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import wave

import httpx

log = logging.getLogger(__name__)

WINDOW_MS = 12_000
RATE = 16_000
REQUEST_INTERVAL = 6.0
DEFAULT_SHAZAM_ENDPOINTS = "zh-CN/CN,zh-TW/TW,zh-HK/HK,ja-JP/JP,en-US/US"
DEFAULT_PROVIDERS = "shazam,audd,acrcloud,custom"
_SHAZAM_DISCOVERY_RE = re.compile(r"^(https://[^/]+/discovery/v5)/[^/]+/[^/]+(/.*)$")

_serial = threading.Lock()
_next_request = 0.0
_limited_until = 0.0
_endpoint_cooldown: dict[str, float] = {}
_provider_cooldown: dict[str, float] = {}


def _cooldown_file():
    return data_root(resource_root()) / "song-cooldown.json"


def _saved_limit():
    try:
        saved = json.loads(_cooldown_file().read_text())
        deadline = float(saved["retry_after"])
        if math.isfinite(deadline):
            return deadline, max(0, int(saved["attempt"]))
        return 0, 0
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return 0, 0


def get_cooldown_status():
    deadline, _ = _saved_limit()
    remaining = math.ceil(max(0, deadline - time.time(), _limited_until - time.monotonic()))
    return dict(active=remaining > 0, remaining_s=remaining,
                retry_after=round(time.time() + remaining) if remaining else None,
                reason="rate_limited" if remaining else "")


def _rate_limit(retry):
    global _limited_until
    now = time.time()
    previous, attempt = _saved_limit()
    attempt = min(4, attempt + 1) if previous and previous > now - 3600 else 0
    try:
        seconds = int(retry) if retry.isdecimal() and len(retry) <= 9 else parsedate_to_datetime(retry[:128]).timestamp() - now
        if seconds <= 0:
            raise ValueError
    except (ValueError, TypeError, OverflowError, OSError):
        seconds = (120, 300, 600, 1200, 1800)[attempt]
    _limited_until = time.monotonic() + seconds
    try:
        path = _cooldown_file()
        writable_root(path.parent).mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
            json.dump(dict(host="amp.shazam.com", retry_after=now + seconds, attempt=attempt), stream)
        Path(stream.name).replace(path)
    except (OSError, ValueError):
        log.warning("Cannot persist Shazam cooldown")


def configured_shazam_endpoints() -> list[str]:
    raw = os.getenv("SONGCUT_SHAZAM_ENDPOINTS", DEFAULT_SHAZAM_ENDPOINTS).strip()
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or ["zh-CN/CN"]


def configured_providers() -> list[str]:
    raw = os.getenv("SONGCUT_SONG_PROVIDERS", DEFAULT_PROVIDERS).strip()
    items = []
    for part in raw.split(","):
        key = part.strip().lower()
        if key and key not in items:
            items.append(key)
    return items or ["shazam"]


def _audd_tokens() -> list[str]:
    raw = os.getenv("SONGCUT_AUDD_TOKEN", "").strip()
    return [t.strip() for t in raw.split(",") if t.strip()]


def _acrcloud_endpoints() -> list[tuple[str, str, str]]:
    endpoints: list[tuple[str, str, str]] = []
    raw_multi = os.getenv("SONGCUT_ACRCLOUD_ENDPOINTS", "").strip()
    for entry in raw_multi.split(","):
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) == 3 and all(parts):
            endpoints.append((parts[0], parts[1], parts[2]))
    host = os.getenv("SONGCUT_ACRCLOUD_HOST", "").strip()
    key = os.getenv("SONGCUT_ACRCLOUD_KEY", "").strip()
    secret = os.getenv("SONGCUT_ACRCLOUD_SECRET", "").strip()
    if host and key and secret and (host, key, secret) not in endpoints:
        endpoints.append((host, key, secret))
    return endpoints


def _custom_apis() -> list[str]:
    raw = os.getenv("SONGCUT_CUSTOM_SONG_APIS", "").strip()
    return [u.strip() for u in raw.split(",") if u.strip().startswith(("http://", "https://"))]


def any_provider_available() -> bool:
    for name in configured_providers():
        if name == "shazam" and find_spec("shazamio") is not None:
            return True
        if name == "audd" and _audd_tokens():
            return True
        if name == "acrcloud" and _acrcloud_endpoints():
            return True
        if name == "custom" and _custom_apis():
            return True
    return False


def cooldown_remaining() -> float:
    now = time.monotonic()
    waits: list[float] = []
    for name in configured_providers():
        if name == "shazam" and find_spec("shazamio") is not None:
            if (delay := get_cooldown_status()["remaining_s"]):
                waits.append(delay)
                continue
            eps = configured_shazam_endpoints()
            ep_waits = [max(0.0, _endpoint_cooldown.get(ep, 0.0) - now) for ep in eps]
            if any(w == 0.0 for w in ep_waits):
                return 0.0
            if ep_waits:
                waits.append(min(ep_waits))
        elif name == "audd" and _audd_tokens():
            tok_waits = [max(0.0, _provider_cooldown.get(f"audd:{i}", 0.0) - now) for i in range(len(_audd_tokens()))]
            if any(w == 0.0 for w in tok_waits):
                return 0.0
            waits.append(min(tok_waits))
        elif name == "acrcloud" and _acrcloud_endpoints():
            acr_waits = [max(0.0, _provider_cooldown.get(f"acr:{i}", 0.0) - now) for i in range(len(_acrcloud_endpoints()))]
            if any(w == 0.0 for w in acr_waits):
                return 0.0
            waits.append(min(acr_waits))
        elif name == "custom" and _custom_apis():
            cus_waits = [max(0.0, _provider_cooldown.get(f"custom:{i}", 0.0) - now) for i in range(len(_custom_apis()))]
            if any(w == 0.0 for w in cus_waits):
                return 0.0
            waits.append(min(cus_waits))
    return min(waits) if waits else 0.0


def _positions(duration_ms: int) -> list[int]:
    """First and last for agreement, middle as a fallback. Never overlap."""
    span = duration_ms - WINDOW_MS
    if span < WINDOW_MS:
        return [max(0, span // 2)]
    if span < 2 * WINDOW_MS:
        margin = (span - WINDOW_MS) // 2
        return [margin, span - margin]
    margin = min(span // 2 - WINDOW_MS, round(duration_ms * .28) - WINDOW_MS // 2)
    return [margin, span - margin, span // 2]


def _sample(path: Path, ffmpeg: str, start: int, side: bool) -> bytes:
    # L-R attenuates the streamer's centred mic while keeping stereo backing.
    filters = ["-af", "aformat=channel_layouts=stereo,pan=mono|c0=0.5*c0-0.5*c1"] if side else []
    pcm = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-ss", f"{start}ms",
         "-i", str(path), "-t", f"{WINDOW_MS}ms", "-map", "0:a:0", "-vn",
         "-filter_threads", "1", *filters, "-ar", str(RATE), "-ac", "1", "-f", "s16le", "pipe:1"],
        check=True, capture_output=True, timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ).stdout
    if len(pcm) < RATE * 2 * 4 or max(memoryview(pcm).cast("h")) < 16:
        return b""
    # A WAV streamed directly by FFmpeg has no final sample count in its header.
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, RATE, 0, "NONE", "NONE"))
        audio.writeframes(pcm)
    return buffer.getvalue()


class _LookupError(Exception):
    pass


def _rewrite_shazam_url(url: str, spec: str) -> str:
    match = _SHAZAM_DISCOVERY_RE.match(url)
    if not match:
        return url
    prefix, suffix = match.groups()
    if "@" in spec:
        locale, host = spec.split("@", 1)
        host = host.rstrip("/")
        prefix = f"{host}/discovery/v5" if "/discovery/v5" not in host else host
    else:
        locale = spec
    parts = [p.strip() for p in locale.split("/") if p.strip()]
    if len(parts) != 2:
        return url
    return f"{prefix}/{parts[0]}/{parts[1]}{suffix}"


class _Signatures:
    """Transport injected into ShazamIO. Forward fingerprints only, with multi-endpoint failover."""

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def request(self, method, url, *, headers, json, **kwargs):
        global _next_request
        signature = json.get("signature", {})
        uri = signature.get("uri", "")
        if (method != "POST" or not url.startswith("https://amp.shazam.com/")
                or not uri.startswith("data:audio/vnd.shazam.sig;base64,")):
            raise _LookupError("识曲组件格式已变化，请检查 ShazamIO 版本")
        payload = dict(signature=dict(uri=uri, samplems=signature["samplems"]),
                       timestamp=json["timestamp"], timezone=json["timezone"], context={}, geolocation={})

        is_discovery = _SHAZAM_DISCOVERY_RE.match(url) is not None
        now = time.monotonic()
        if is_discovery:
            all_eps = configured_shazam_endpoints()
            candidates = [(ep, _rewrite_shazam_url(url, ep))
                          for ep in all_eps if _endpoint_cooldown.get(ep, 0.0) <= now]
            if not candidates:
                raise _LookupError("连接识曲服务失败，请检查网络后重试")
        else:
            candidates = [("default", url)]

        last_error = "连接识曲服务失败，请检查网络后重试"
        for ep_idx, (ep_key, target_url) in enumerate(candidates):
            if httpx.URL(target_url).host == "amp.shazam.com" and get_cooldown_status()["active"]:
                raise _LookupError("识曲服务限流，请稍后重试")
            for attempt in range(2):
                await asyncio.sleep(max(0, _next_request - time.monotonic()))
                _next_request = time.monotonic() + REQUEST_INTERVAL
                try:
                    response = await self.client.post(target_url, headers=headers, json=payload)
                except httpx.TransportError as exc:
                    if not attempt:
                        await asyncio.sleep(1.5)
                        continue
                    if is_discovery:
                        _endpoint_cooldown[ep_key] = time.monotonic() + 45.0
                        if ep_idx + 1 < len(candidates):
                            log.warning("Shazam endpoint %s unreachable, switching to %s", ep_key, candidates[ep_idx + 1][0])
                    last_error = "识曲服务超时" if isinstance(exc, httpx.TimeoutException) else "连接识曲服务失败，请检查网络后重试"
                    break
                if response.status_code == 429:
                    if httpx.URL(target_url).host == "amp.shazam.com":
                        _rate_limit(response.headers.get("Retry-After", "").strip())
                    else:
                        _endpoint_cooldown[ep_key] = time.monotonic() + 120
                    raise _LookupError("识曲服务限流，请稍后重试")
                if response.status_code >= 500 and not attempt:
                    await asyncio.sleep(1.5)
                    continue
                if not response.is_success:
                    if is_discovery:
                        _endpoint_cooldown[ep_key] = time.monotonic() + 45.0
                        if ep_idx + 1 < len(candidates):
                            log.warning("Shazam endpoint %s HTTP %s, switching to %s",
                                        ep_key, response.status_code, candidates[ep_idx + 1][0])
                    last_error = f"识曲服务暂不可用（HTTP {response.status_code}）"
                    break
                if is_discovery:
                    _endpoint_cooldown.pop(ep_key, None)
                return response.json()

        raise _LookupError(last_error)


def _result(status, message, candidates=None):
    suggestions = candidates or []
    first = suggestions[0] if status == "matched" else {}
    code = {"unknown": "no_match", "uncertain": "conflicting_matches" if len(suggestions) > 1 else "weak_match",
            "error": "provider_error"}.get(status)
    if "限流" in message:
        code = "rate_limited"
    elif "超时" in message:
        code = "network_timeout"
    elif "连接识曲" in message:
        code = "network_error"
    return dict(status=status, error_code=code, title=first.get("title", ""), artist=first.get("artist", ""),
                message=message, candidates=suggestions)


def _chorus(track):
    for section in track.get("sections") or []:
        if isinstance(section, dict) and section.get("type") == "LYRICS":
            lines = section.get("text")
            if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
                try:
                    from .song_lyrics import chorus_line
                except ImportError:
                    return ""
                return chorus_line(track["title"], "\n".join(lines))
    return ""


def _aggregate(hits, error="", provider="Shazam"):
    # One vote per timestamp. A second mix of the same sample isn't a new vote.
    groups = defaultdict(dict)
    for start, side, track in hits:
        identity = (track["title"].strip().casefold(), (track.get("subtitle") or "").strip().casefold())
        groups[identity][start] = (side, track)
    ranked = sorted(groups.values(), key=len, reverse=True)
    candidates = []
    for group in ranked:
        samples = []
        source_name = provider
        for start, (side, track) in sorted(group.items()):
            stamp = f"{start // 60000:02d}:{start // 1000 % 60:02d}"
            key = str(track.get("key") or "")
            source_name = str(track.get("_provider") or provider)
            samples.append(stamp + (" 伴奏" if side else " 混音") + (f" #{key}" if key else ""))
        candidates.append(dict(title=track["title"].strip(), artist=(track.get("subtitle") or "").strip(),
                               provider=source_name, evidence="、".join(samples)))
    if error:
        return _result("uncertain" if candidates else "error", error, candidates)
    if not candidates:
        return _result("unknown", "未匹配到歌曲，可手动填写歌名")
    if len(candidates) > 1:
        return _result("uncertain", "不同位置匹配到多首歌曲，请检查是否需要拆分", candidates)
    if len(ranked[0]) < 2:
        return _result("uncertain", "仅一个位置匹配到歌曲，请核对歌名", candidates)
    result = _result("matched", "不同位置的指纹匹配到同一首歌，请复核", candidates)
    for _, track in ranked[0].values():
        if lyric := _chorus(track):
            result.update(lyric=lyric, lyric_source=str(track.get("_provider") or provider))
            break
    return result


async def _identify_shazam(path, duration_ms, ffmpeg, shazam, sample_cache=None):
    hits = []
    starts = _positions(duration_ms)
    cache = sample_cache if sample_cache is not None else {}
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        async with shazam(language="zh-CN", endpoint_country="CN", http_client=_Signatures(client)) as engine:
            for side in (False, True):
                for start in starts:
                    if any(hit[0] == start for hit in hits):
                        continue
                    key = (start, side)
                    if key not in cache:
                        cache[key] = _sample(path, ffmpeg, start, side)
                    sample = cache[key]
                    if not sample:
                        continue
                    try:
                        answer = await asyncio.wait_for(engine.recognize(sample), timeout=45)
                        if not isinstance(answer, dict) or not isinstance(answer.get("matches"), list):
                            raise _LookupError("识曲服务返回异常，请稍后重试")
                        if not answer["matches"]:
                            continue
                        track = answer.get("track")
                        if (not isinstance(track, dict) or not isinstance(track.get("title"), str)
                                or not track["title"].strip() or not isinstance(track.get("subtitle") or "", str)):
                            raise _LookupError("识曲结果缺少有效歌名，请稍后重试")
                    except (TimeoutError, httpx.TimeoutException):
                        return _aggregate(hits, "识曲服务超时，请稍后重试"), hits
                    except _LookupError as exc:
                        return _aggregate(hits, str(exc)), hits
                    except Exception:
                        return _aggregate(hits, "识曲请求失败，请检查网络或识曲组件后重试"), hits
                    hits.append((start, side, track))
                    if len(hits) == 2:
                        return _aggregate(hits), hits
    return _aggregate(hits), hits


async def _identify(path, duration_ms, ffmpeg, shazam):
    result, _ = await _identify_shazam(path, duration_ms, ffmpeg, shazam)
    return result


def _query_audd_sample(client: httpx.Client, sample: bytes) -> dict | None:
    tokens = _audd_tokens()
    url = os.getenv("SONGCUT_AUDD_URL", "https://api.audd.io/").strip() or "https://api.audd.io/"
    now = time.monotonic()
    active = [(idx, tok) for idx, tok in enumerate(tokens) if _provider_cooldown.get(f"audd:{idx}", 0.0) <= now]
    if not active:
        raise _LookupError("识曲服务限流，请稍后重试")
    last_err = "连接识曲服务失败，请检查网络后重试"
    for idx, tok in active:
        key = f"audd:{idx}"
        try:
            resp = client.post(
                url,
                data={"api_token": tok, "return": "lyrics"},
                files={"file": ("sample.wav", sample, "audio/wav")},
            )
        except httpx.TransportError:
            _provider_cooldown[key] = time.monotonic() + 45.0
            continue
        if resp.status_code == 429:
            _provider_cooldown[key] = time.monotonic() + 120.0
            last_err = "识曲服务限流，请稍后重试"
            continue
        if not resp.is_success:
            _provider_cooldown[key] = time.monotonic() + 45.0
            last_err = f"识曲服务暂不可用（HTTP {resp.status_code}）"
            continue
        body = resp.json()
        if not isinstance(body, dict) or body.get("status") == "error":
            code = ((body.get("error") or {}).get("error_code") if isinstance(body, dict) else None)
            _provider_cooldown[key] = time.monotonic() + (300.0 if code in {900, 901, 902} else 60.0)
            last_err = "识曲服务限流，请稍后重试" if code == 901 else "识曲服务暂不可用"
            continue
        res = body.get("result")
        if not res:
            return None
        title = str(res.get("title") or "").strip()
        if not title:
            return None
        artist = str(res.get("artist") or "").strip()
        track: dict = {"title": title, "subtitle": artist, "key": str(res.get("song_link") or "")[-12:], "_provider": "AudD"}
        lyrics_text = ((res.get("lyrics") or {}).get("lyrics") if isinstance(res.get("lyrics"), dict) else "") or ""
        if isinstance(lyrics_text, str) and lyrics_text.strip():
            track["sections"] = [{"type": "LYRICS", "text": lyrics_text.splitlines()}]
        return track
    raise _LookupError(last_err)


def _query_acrcloud_sample(client: httpx.Client, sample: bytes) -> dict | None:
    endpoints = _acrcloud_endpoints()
    now = time.monotonic()
    active = [(idx, ep) for idx, ep in enumerate(endpoints) if _provider_cooldown.get(f"acr:{idx}", 0.0) <= now]
    if not active:
        raise _LookupError("识曲服务限流，请稍后重试")
    last_err = "连接识曲服务失败，请检查网络后重试"
    for idx, (host, access_key, access_secret) in active:
        key = f"acr:{idx}"
        timestamp = str(int(time.time()))
        string_to_sign = f"POST\n/v1/identify\n{access_key}\naudio\n1\n{timestamp}"
        sign = base64.b64encode(
            hmac.new(access_secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")
        target = host if host.startswith(("http://", "https://")) else f"https://{host}"
        target = target.rstrip("/") + "/v1/identify"
        try:
            resp = client.post(
                target,
                data={
                    "access_key": access_key,
                    "sample_bytes": str(len(sample)),
                    "timestamp": timestamp,
                    "signature": sign,
                    "data_type": "audio",
                    "signature_version": "1",
                },
                files={"sample": ("sample.wav", sample, "audio/wav")},
            )
        except httpx.TransportError:
            _provider_cooldown[key] = time.monotonic() + 45.0
            continue
        if resp.status_code == 429:
            _provider_cooldown[key] = time.monotonic() + 120.0
            last_err = "识曲服务限流，请稍后重试"
            continue
        if not resp.is_success:
            _provider_cooldown[key] = time.monotonic() + 45.0
            last_err = f"识曲服务暂不可用（HTTP {resp.status_code}）"
            continue
        body = resp.json()
        code = ((body.get("status") or {}).get("code") if isinstance(body, dict) else None)
        if code == 1001:
            return None
        if code in {3001, 3003, 3015}:
            _provider_cooldown[key] = time.monotonic() + 180.0
            last_err = "识曲服务限流，请稍后重试"
            continue
        if code != 0:
            _provider_cooldown[key] = time.monotonic() + 60.0
            last_err = "识曲服务暂不可用"
            continue
        music = (((body.get("metadata") or {}).get("music")) or [])
        if not music or not isinstance(music[0], dict):
            return None
        first = music[0]
        title = str(first.get("title") or "").strip()
        if not title:
            return None
        artists = [str(a.get("name") or "").strip() for a in (first.get("artists") or []) if isinstance(a, dict) and a.get("name")]
        return {
            "title": title,
            "subtitle": " / ".join(artists),
            "key": str(first.get("acrid") or "")[:12],
            "_provider": "ACRCloud",
        }
    raise _LookupError(last_err)


def _query_custom_sample(client: httpx.Client, sample: bytes) -> dict | None:
    apis = _custom_apis()
    token = os.getenv("SONGCUT_CUSTOM_SONG_TOKEN", "").strip()
    now = time.monotonic()
    active = [(idx, u) for idx, u in enumerate(apis) if _provider_cooldown.get(f"custom:{idx}", 0.0) <= now]
    if not active:
        raise _LookupError("识曲服务限流，请稍后重试")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    last_err = "连接识曲服务失败，请检查网络后重试"
    for idx, url in active:
        key = f"custom:{idx}"
        try:
            resp = client.post(url, headers=headers, files={"file": ("sample.wav", sample, "audio/wav")})
        except httpx.TransportError:
            _provider_cooldown[key] = time.monotonic() + 45.0
            continue
        if resp.status_code == 429:
            _provider_cooldown[key] = time.monotonic() + 90.0
            last_err = "识曲服务限流，请稍后重试"
            continue
        if not resp.is_success:
            _provider_cooldown[key] = time.monotonic() + 45.0
            last_err = f"识曲服务暂不可用（HTTP {resp.status_code}）"
            continue
        body = resp.json()
        if not isinstance(body, dict):
            continue
        track_obj = body.get("track") if isinstance(body.get("track"), dict) else body
        title = str(track_obj.get("title") or "").strip()
        if not title:
            return None
        artist = str(track_obj.get("artist") or track_obj.get("subtitle") or "").strip()
        track: dict = {"title": title, "subtitle": artist, "key": str(track_obj.get("key") or ""), "_provider": "自定义识曲"}
        lyrics = track_obj.get("lyrics")
        if isinstance(lyrics, str) and lyrics.strip():
            track["sections"] = [{"type": "LYRICS", "text": lyrics.splitlines()}]
        return track
    raise _LookupError(last_err)


def _identify_http_provider(path: Path, duration_ms: int, ffmpeg: str, provider_name: str,
                            query_fn, sample_cache: dict, prior_hits: list) -> tuple[dict, list]:
    hits = list(prior_hits)
    starts = _positions(duration_ms)
    with httpx.Client(timeout=15.0, trust_env=False) as client:
        for side in (False, True):
            for start in starts:
                if any(hit[0] == start for hit in hits):
                    continue
                key = (start, side)
                if key not in sample_cache:
                    sample_cache[key] = _sample(path, ffmpeg, start, side)
                sample = sample_cache[key]
                if not sample:
                    continue
                try:
                    track = query_fn(client, sample)
                except _LookupError as exc:
                    return _aggregate(hits, str(exc), provider=provider_name), hits
                except Exception:
                    return _aggregate(hits, "识曲请求失败，请检查网络或识曲组件后重试", provider=provider_name), hits
                if not track:
                    continue
                hits.append((start, side, track))
                if len(hits) >= 2:
                    outcome = _aggregate(hits, provider=provider_name)
                    if outcome["status"] == "matched":
                        return outcome, hits
    return _aggregate(hits, provider=provider_name), hits


def _merge_candidates(first: list[dict], second: list[dict]) -> list[dict]:
    seen = set()
    merged = []
    for item in [*first, *second]:
        key = (item.get("title", "").casefold(), item.get("artist", "").casefold())
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged[:5]


def identify(path: Path, duration_ms: int, ffmpeg: str = "ffmpeg") -> dict:
    """Blocking worker entry point. Fails over across configured providers on errors or misses."""
    if duration_ms < 4000:
        return _result("unknown", "片段过短，无法可靠识曲")

    providers = configured_providers()
    has_shazam = False
    shazam_cls = None
    if "shazam" in providers:
        try:
            from shazamio import Shazam as shazam_cls
            has_shazam = True
        except ImportError:
            has_shazam = False

    active_non_shazam = [
        name for name in providers
        if (name == "audd" and _audd_tokens())
        or (name == "acrcloud" and _acrcloud_endpoints())
        or (name == "custom" and _custom_apis())
    ]
    if not has_shazam and not active_non_shazam:
        return _result("error", "未安装识曲组件，请安装 shazamio==0.9.0")

    with _serial:
        sample_cache: dict[tuple[int, bool], bytes] = {}
        accumulated_hits: list = []
        collected_candidates: list[dict] = []
        last_result: dict | None = None

        for name in providers:
            if name == "shazam":
                if not has_shazam:
                    continue
                if get_cooldown_status()["active"]:
                    last_result = _result("error", "识曲服务限流，请稍后重试")
                    continue
                try:
                    outcome, accumulated_hits = asyncio.run(
                        _identify_shazam(path, duration_ms, ffmpeg, shazam_cls, sample_cache)
                    )
                except (OSError, subprocess.SubprocessError):
                    return _result("error", "无法提取音频，请检查 MP4 音轨和 FFmpeg")
            elif name == "audd" and _audd_tokens():
                try:
                    outcome, accumulated_hits = _identify_http_provider(
                        path, duration_ms, ffmpeg, "AudD", _query_audd_sample, sample_cache, accumulated_hits
                    )
                except (OSError, subprocess.SubprocessError):
                    return _result("error", "无法提取音频，请检查 MP4 音轨和 FFmpeg")
            elif name == "acrcloud" and _acrcloud_endpoints():
                try:
                    outcome, accumulated_hits = _identify_http_provider(
                        path, duration_ms, ffmpeg, "ACRCloud", _query_acrcloud_sample, sample_cache, accumulated_hits
                    )
                except (OSError, subprocess.SubprocessError):
                    return _result("error", "无法提取音频，请检查 MP4 音轨和 FFmpeg")
            elif name == "custom" and _custom_apis():
                try:
                    outcome, accumulated_hits = _identify_http_provider(
                        path, duration_ms, ffmpeg, "自定义识曲", _query_custom_sample, sample_cache, accumulated_hits
                    )
                except (OSError, subprocess.SubprocessError):
                    return _result("error", "无法提取音频，请检查 MP4 音轨和 FFmpeg")
            else:
                continue

            collected_candidates = _merge_candidates(collected_candidates, outcome.get("candidates", []))
            if outcome["status"] == "matched":
                return outcome
            # Retain a clean uncertain result (e.g. medley or single-position hit without network error)
            # over a subsequent provider's network error.
            if last_result is None or last_result["status"] == "error" or outcome["status"] != "error":
                last_result = dict(outcome, candidates=collected_candidates) if collected_candidates else outcome

        return last_result or _result("error", "未配置可用的识曲服务")
