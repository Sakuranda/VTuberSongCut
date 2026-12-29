"""Run optional local recognition separately from the studio ML runtime."""
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from . import online_lyric_search, song_identification

log = logging.getLogger(__name__)


def local_enabled():
    return bool(os.getenv("SONGCUT_WHISPER_MODEL") and (
        os.getenv("SONGCUT_LYRIC_INDEX") or online_lyric_search.enabled()
    ))


def _busy():
    if os.getenv("SONGCUT_SONG_IDLE_ONLY") != "1":
        return False
    for name, limit in (("io", 12), ("memory", 2), ("cpu", 15)):
        path = Path("/proc/pressure") / name
        if path.exists() and float(path.read_text().split()[1].split("=")[1]) > limit:
            return True
    if root := os.getenv("SONGCUT_RECORDINGS"):
        for base, _, names in os.walk(root):
            for name in names:
                if name.lower().endswith((".part", ".flv", ".ts", ".mkv", ".mp4", ".m4s", ".xml")):
                    try:
                        if (Path(base) / name).stat().st_mtime > time.time() - 120:
                            return True
                    except FileNotFoundError:
                        return True
    return False


def _local(path, duration_ms, ffmpeg):
    if not local_enabled() or getattr(sys, "frozen", False):
        return {}
    env = os.environ.copy()
    env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", HF_HUB_OFFLINE="1")
    if extra := env.get("SONGCUT_SPEECH_PACKAGES"):
        env["PYTHONPATH"] = extra + os.pathsep + env.get("PYTHONPATH", "")
    command = [sys.executable, "-m", "studio.lyric_match", "--duration-ms", str(duration_ms),
               "--ffmpeg", ffmpeg, str(path.resolve())]
    if sys.platform == "linux" and shutil.which("ionice") and shutil.which("nice"):
        command = ["nice", "-n", "19", "ionice", "-c", "3", *command]
    proc = subprocess.run(command, capture_output=True, timeout=240, check=True, env=env)
    return json.loads(proc.stdout)


def identify(path, duration_ms, ffmpeg, *, stopping):
    # Wait for the recorder and any in-progress export burst to subside.
    for _ in range(120):
        if not _busy():
            break
        if stopping.wait(10):
            return {"status": "error", "message": "工作台正在关闭，请稍后重新识曲"}
    else:
        return {"status": "error", "message": "录播或磁盘仍在忙，请空闲时重新识曲"}
    try:
        local = _local(path, duration_ms, ffmpeg)
    except (ValueError, OSError, subprocess.SubprocessError):
        log.warning("Local recognition unavailable, falling back to fingerprints", exc_info=True)
        local = {}
    if local.get("status") == "matched":
        return local
    result = song_identification.identify(path, duration_ms, ffmpeg)
    if result["status"] == "matched" or not local:
        return result
    if result["status"] == "error":
        local["message"] += "。" + result["message"]
        local["error_code"] = result.get("error_code")
    local["candidates"] = (result.get("candidates", []) + local["candidates"])[:5]
    return local
