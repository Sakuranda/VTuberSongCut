"""Audio peaks for the recording and annotation timelines."""
from functools import lru_cache
from pathlib import Path
import os
import subprocess
from threading import Timer

from . import rust_audio


def waveform(ffmpeg: str, source: Path, duration_ms: int) -> list[int]:
    if os.getenv("SONGCUT_DISABLE_RUST_AUDIO") != "1":
        peaks = rust_audio.compute_waveform(source, duration_ms, ffmpeg=ffmpeg)
        if peaks is not None:
            return peaks
    return _peaks(ffmpeg, source, duration_ms, source.stat().st_mtime_ns)


@lru_cache(maxsize=24)
def _peaks(ffmpeg: str, source: Path, duration_ms: int, modified: int) -> list[int]:
    # Stream mono PCM in buckets of at least 50 ms. Even multi-hour recordings
    # only retain a bounded overview in memory. Silence in unsigned PCM is 128.
    bucket = max(400, (duration_ms * 8 + 119999) // 120000)
    command = [ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(source), "-map", "0:a:0",
               "-ac", "1", "-ar", "8000", "-f", "u8", "pipe:1"]
    peaks = []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as process:
        timer = Timer(1800, process.kill)
        timer.start()
        try:
            while chunk := process.stdout.read(bucket):
                peaks.append(max(128 - min(chunk), max(chunk) - 128))
            if process.wait() or not peaks:
                raise ValueError("无法读取音频波形，仍可使用时间轴选段")
        finally:
            timer.cancel()
    return peaks
