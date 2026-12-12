"""Identify a review MP4 from independent, short audio fingerprints.

ShazamIO is optional. It computes signatures locally and uses the online
Shazam catalogue. A hit identifies a recording, not necessarily its composer,
original singer, or the person singing on stream.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
import io
import os
from pathlib import Path
import subprocess
import threading
import time
import wave

import httpx


WINDOW_MS = 12_000
RATE = 16_000
REQUEST_INTERVAL = 6.0
_serial = threading.Lock()
_next_request = 0.0
_limited_until = 0.0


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


class _Signatures:
    """Transport injected into ShazamIO. Forward fingerprints only, with bounded retries."""

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def request(self, method, url, *, headers, json, **kwargs):
        global _next_request, _limited_until
        signature = json.get("signature", {})
        uri = signature.get("uri", "")
        if (method != "POST" or not url.startswith("https://amp.shazam.com/")
                or not uri.startswith("data:audio/vnd.shazam.sig;base64,")):
            raise _LookupError("识曲组件格式已变化，请检查 ShazamIO 版本")
        payload = dict(signature=dict(uri=uri, samplems=signature["samplems"]),
                       timestamp=json["timestamp"], timezone=json["timezone"], context={}, geolocation={})
        for attempt in range(2):
            await asyncio.sleep(max(0, _next_request - time.monotonic()))
            _next_request = time.monotonic() + REQUEST_INTERVAL
            try:
                response = await self.client.post(url, headers=headers, json=payload)
            except httpx.TransportError:
                if attempt:
                    raise _LookupError("连接识曲服务失败，请检查网络后重试") from None
                await asyncio.sleep(1.5)
                continue
            if response.status_code == 429:
                retry = response.headers.get("Retry-After", "").strip()
                seconds = int(retry) if len(retry) <= 6 and retry.isdecimal() else 60
                # Fail fast during cooldown instead of suspending the NAS worker.
                _limited_until = time.monotonic() + min(3600, max(60, seconds))
                raise _LookupError("识曲服务限流，请稍后重试")
            if response.status_code >= 500 and not attempt:
                await asyncio.sleep(1.5)
                continue
            if not response.is_success:
                raise _LookupError(f"识曲服务暂不可用（HTTP {response.status_code}）")
            return response.json()


def _result(status, message, candidates=None):
    suggestions = candidates or []
    first = suggestions[0] if status == "matched" else {}
    return dict(status=status, title=first.get("title", ""), artist=first.get("artist", ""),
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


def _aggregate(hits, error=""):
    # One vote per timestamp. A second mix of the same sample isn't a new vote.
    groups = defaultdict(dict)
    for start, side, track in hits:
        identity = (track["title"].strip().casefold(), (track.get("subtitle") or "").strip().casefold())
        groups[identity][start] = (side, track)
    ranked = sorted(groups.values(), key=len, reverse=True)
    candidates = []
    for group in ranked:
        samples = []
        for start, (side, track) in sorted(group.items()):
            stamp = f"{start // 60000:02d}:{start // 1000 % 60:02d}"
            key = str(track.get("key") or "")
            samples.append(stamp + (" 伴奏" if side else " 混音") + (f" #{key}" if key else ""))
        candidates.append(dict(title=track["title"].strip(), artist=(track.get("subtitle") or "").strip(),
                               provider="Shazam", evidence="、".join(samples)))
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
            result.update(lyric=lyric, lyric_source="Shazam")
            break
    return result


async def _identify(path, duration_ms, ffmpeg, shazam):
    hits = []
    starts = _positions(duration_ms)
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        async with shazam(language="zh-CN", endpoint_country="CN", http_client=_Signatures(client)) as engine:
            for side in (False, True):
                for start in starts:
                    if any(hit[0] == start for hit in hits):
                        continue
                    sample = _sample(path, ffmpeg, start, side)
                    if not sample:
                        continue
                    try:
                        answer = await asyncio.wait_for(engine.recognize(sample), timeout=35)
                        if not isinstance(answer, dict) or not isinstance(answer.get("matches"), list):
                            raise _LookupError("识曲服务返回异常，请稍后重试")
                        if not answer["matches"]:
                            continue
                        track = answer.get("track")
                        if (not isinstance(track, dict) or not isinstance(track.get("title"), str)
                                or not track["title"].strip() or not isinstance(track.get("subtitle") or "", str)):
                            raise _LookupError("识曲结果缺少有效歌名，请稍后重试")
                    except _LookupError as exc:
                        return _aggregate(hits, str(exc))
                    except Exception:
                        return _aggregate(hits, "识曲请求失败，请检查网络或识曲组件后重试")
                    hits.append((start, side, track))
                    if len(hits) == 2:
                        return _aggregate(hits)
    return _aggregate(hits)


def identify(path: Path, duration_ms: int, ffmpeg: str = "ffmpeg") -> dict:
    """Blocking worker entry point. Only matched results carry a proposed title."""
    if duration_ms < 4000:
        return _result("unknown", "片段过短，无法可靠识曲")
    try:
        from shazamio import Shazam
    except ImportError:
        return _result("error", "未安装识曲组件，请安装 shazamio==0.9.0")
    with _serial:
        if _limited_until > time.monotonic():
            return _result("error", "识曲服务限流，请稍后重试")
        try:
            return asyncio.run(_identify(path, duration_ms, ffmpeg, Shazam))
        except (OSError, subprocess.SubprocessError):
            return _result("error", "无法提取音频，请检查 MP4 音轨和 FFmpeg")
