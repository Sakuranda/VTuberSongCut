"""Optional native audio analysis. None means the caller should use Python."""
from __future__ import annotations

from concurrent.futures import Future
from hashlib import sha256
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Lock
from typing import TYPE_CHECKING, Any

from ..runtime import data_root, resource_root

if TYPE_CHECKING:
    import numpy as np
    from ..config import Settings


_log = logging.getLogger(__name__)
_lock = Lock()
_running: dict[Path, Future] = {}
_budget = 256 * 1024 * 1024


def find_audio_binary(settings: Settings | None = None) -> Path | None:
    root = settings.root if settings else resource_root()
    candidates = (os.getenv("SONGCUT_AUDIO_BIN"), root / "bin/songcut-audio",
                  Path.home() / "songcut/bin/songcut-audio",
                  root / "crates/songcut-audio/target/release/songcut-audio",
                  shutil.which("songcut-audio"))
    for candidate in candidates:
        if candidate:
            path = Path(candidate).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return path.resolve()
    return None


def cache_key(path: Path, extra: str) -> str:
    path = path.resolve()
    stat = path.stat()
    identity = (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, extra)
    return sha256(json.dumps(identity).encode()).hexdigest()


def _directory(settings: Settings | None) -> Path:
    return (settings.data if settings else data_root(resource_root())) / "cache/audio"


def cleanup_audio_cache(settings: Settings | None = None, max_bytes: int = _budget) -> None:
    """Evict oldest completed native entries, never arbitrary files in the directory."""
    entries = []
    for path in _directory(settings).glob("native-*"):
        if re.fullmatch(r"native-[0-9a-f]{64}\.(json|npy)", path.name) and not path.is_symlink():
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            entries.append((stat.st_mtime_ns, path, stat.st_size))
    total = sum(size for _, _, size in entries)
    for _, path, size in sorted(entries):
        if total <= max_bytes:
            break
        path.unlink(missing_ok=True)
        total -= size


def _validate(data: dict, mode: str) -> dict:
    if not isinstance(data, dict) or data.get("engine") != "songcut-audio":
        raise ValueError("unexpected audio engine")
    if mode != "levels":
        peaks = data["peaks"]
        if not peaks or len(peaks) != data["buckets"] or not all(
                type(value) is int and 0 <= value <= 128 for value in peaks):
            raise ValueError("invalid peaks")
    if mode != "waveform":
        pairs = data["dbfs"]
        if not isinstance(pairs, list) or not all(
                len(pair) == 2 and all(map(math.isfinite, pair)) for pair in pairs):
            raise ValueError("invalid dB levels")
        for key in ("mid_rms", "side_rms", "total_rms", "total_dbfs"):
            if len(data[key]) != len(pairs) or not all(map(math.isfinite, data[key])):
                raise ValueError("invalid window data")
    return data


def _load_mel(path: Path) -> np.ndarray:
    import numpy as np

    value = np.load(path, mmap_mode="r", allow_pickle=False)
    if value.dtype != np.float32 or value.ndim != 2 or value.shape[0] != 80 or not value.shape[1]:
        raise ValueError("invalid mel array")
    return value


def _compute(source: Path, mode: str, options: list[str], settings: Settings | None,
             ffmpeg: str | None) -> Any:
    binary = find_audio_binary(settings)
    if not binary:
        _log.warning("Native audio unavailable", extra={"operation": mode, "reason": "missing_binary"})
        return None
    decoder = ffmpeg or os.getenv("AUTOSLICER_FFMPEG") or os.getenv("SONGCUT_FFMPEG") or "ffmpeg"
    command = [str(binary), mode, "--input", str(source.resolve()), "--ffmpeg", str(decoder), *options]
    extra = json.dumps([binary.stat().st_mtime_ns, *command])
    key = cache_key(source, extra)
    mel = mode == "logmel"
    target = _directory(settings) / (f"native-{key}" + (".npy" if mel else ".json"))
    with _lock:
        pending = _running.get(target)
        if pending is None:
            future = _running[target] = Future()
    if pending is not None:
        return pending.result()
    try:
        result = _cached(target, command, mode, settings)
        future.set_result(result)
        return result
    except BaseException as error:
        future.set_exception(error)
        raise
    finally:
        with _lock:
            del _running[target]


def _cached(target: Path, command: list[str], mode: str, settings: Settings | None) -> Any:
    mel = mode == "logmel"
    try:
        return _load_mel(target) if mel else _validate(json.loads(target.read_bytes()), mode)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, EOFError):
        _log.warning("Native audio cache unreadable", extra={"operation": mode})

    result = None
    if not mel:
        raw = subprocess.run(command, capture_output=True, check=True, timeout=1800).stdout
        result = _validate(json.loads(raw), mode)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            temp = Path(directory) / target.name
            if mel:
                subprocess.run([*command, "--output", str(temp)], check=True, capture_output=True, timeout=1800)
                result = _load_mel(temp)
            else:
                temp.write_bytes(raw)
            os.replace(temp, target)
            cleanup_audio_cache(settings)
    except OSError:
        _log.warning("Native audio cache write failed", extra={"operation": mode})
    return result


def _optional(source: Path, mode: str, options: list[str], settings: Settings | None,
              ffmpeg: str | None) -> Any:
    try:
        return _compute(Path(source), mode, options, settings, ffmpeg)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, ImportError, EOFError) as error:
        _log.warning("Native audio failed; using Python fallback",
                     extra={"operation": mode, "reason": type(error).__name__,
                            "returncode": getattr(error, "returncode", None)})
        return None


def compute_waveform(source: Path, duration_ms: int, buckets: int = 120000, *,
                     settings: Settings | None = None, ffmpeg: str | None = None) -> list[int] | None:
    data = _optional(source, "waveform", ["--duration-ms", str(duration_ms), "--buckets", str(buckets)],
                     settings, ffmpeg)
    return data["peaks"] if data else None


def compute_stereo_levels(source: Path, start: float = 0, duration: float | None = None, *,
                          window_ms: int = 100, settings: Settings | None = None,
                          ffmpeg: str | None = None) -> np.ndarray | None:
    """Return model_probe's [windows, 2] mid/side dB, not linear amplitudes."""
    options = ["--start", str(start), "--window-ms", str(window_ms)]
    if duration is not None:
        options.extend(["--duration", str(duration)])
    data = _optional(source, "levels", options, settings, ffmpeg)
    if data is None:
        return None
    try:
        import numpy as np
    except ImportError:
        _log.warning("NumPy unavailable", extra={"operation": "levels", "reason": "missing_numpy"})
        return None
    return np.asarray(data["dbfs"], dtype=np.float32).reshape(-1, 2)


def analyze_audio(source: Path, duration_ms: int, buckets: int = 120000, *, window_ms: int = 100,
                  settings: Settings | None = None, ffmpeg: str | None = None) -> dict[str, Any] | None:
    return _optional(source, "analyze", ["--duration-ms", str(duration_ms), "--buckets", str(buckets),
                     "--window-ms", str(window_ms)], settings, ffmpeg)


def compute_logmel(source: Path, *, settings: Settings | None = None,
                   ffmpeg: str | None = None) -> np.ndarray | None:
    return _optional(source, "logmel", [], settings, ffmpeg)
