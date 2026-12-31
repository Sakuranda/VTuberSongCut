"""Run optional local recognition separately from the studio ML runtime."""
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import online_lyric_search, song_identification

log = logging.getLogger(__name__)
_PRESSURE = Path("/proc/pressure")
_RESPONSE_TIMEOUT = 240


def local_enabled():
    return bool(os.getenv("SONGCUT_WHISPER_MODEL") and (
        os.getenv("SONGCUT_LYRIC_INDEX") or online_lyric_search.enabled()
    ))


def _busy():
    if os.getenv("SONGCUT_SONG_IDLE_ONLY") == "1":
        for name, limit in (("io", 25), ("memory", 10), ("cpu", 45)):
            try:
                # Linux PSI reports the percentage of time some tasks stalled.
                some, avg10, *_ = (_PRESSURE / name).read_text().split()
                if some == "some" and float(avg10.removeprefix("avg10=")) > limit:
                    return True
            except (OSError, ValueError):
                continue  # PSI is optional, including on non-Linux systems.
    root = os.getenv("SONGCUT_RECORDINGS")
    if root and os.getenv("SONGCUT_SONG_PAUSE_WHILE_RECORDING") == "1":
        cutoff = time.time() - 120
        for base, _, names in os.walk(root):
            for name in names:
                if name.lower().endswith((".part", ".flv", ".ts", ".mkv", ".mp4", ".m4s", ".xml")):
                    try:
                        if (Path(base) / name).stat().st_mtime > cutoff:
                            return True
                    except OSError:
                        continue
    return False


def _spawn_worker():
    env = os.environ.copy()
    env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", HF_HUB_OFFLINE="1")
    if extra := env.get("SONGCUT_SPEECH_PACKAGES"):
        env["PYTHONPATH"] = extra + os.pathsep + env.get("PYTHONPATH", "")
    command = [sys.executable, "-m", "studio.lyric_match", "--worker"]
    if sys.platform == "linux":
        if shutil.which("ionice"):
            command = ["ionice", "-c", "3", *command]
        if shutil.which("nice"):
            command = ["nice", "-n", "19", *command]
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env, start_new_session=os.name == "posix")


class _Worker:
    """One request at a time. A pipe reader also reaps a child that exits while idle."""

    def __init__(self):
        self.proc = _spawn_worker()
        self.responses = queue.Queue()
        threading.Thread(target=self._read, name="whisper-output", daemon=True).start()

    def _read(self):
        try:
            with self.proc.stdout as stream:
                for line in stream:
                    self.responses.put(line)
        finally:
            self.responses.put(None)
            self.proc.wait()

    def close(self):
        try:
            self.proc.stdin.close()  # EOF lets an idle worker close its databases.
        except OSError:
            pass
        try:
            self.proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            # Include an in-progress FFmpeg decode when stopping the worker.
            if os.name == "posix":
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    self.proc.kill()
            else:
                self.proc.kill()
            self.proc.wait()


_worker = None
_worker_lock = threading.Lock()
_request_lock = threading.Lock()


def shutdown_worker():
    """Interrupt even an in-flight request without waiting on the request lock."""
    global _worker
    with _worker_lock:
        if _worker is not None:
            _worker.close()
            _worker = None


def _local(path, duration_ms, ffmpeg, stopping=None):
    global _worker
    if not local_enabled() or getattr(sys, "frozen", False):
        return {}
    with _request_lock:
        try:
            request = json.dumps(dict(path=str(path.resolve()), duration_ms=duration_ms, ffmpeg=str(ffmpeg)))
            with _worker_lock:
                if stopping is not None and stopping.is_set():
                    return {}
                if _worker is not None and _worker.proc.poll() is not None:
                    _worker.close()
                    _worker = None
                if _worker is None:
                    _worker = _Worker()
                worker = _worker
                worker.proc.stdin.write((request + "\n").encode())
                worker.proc.stdin.flush()
            reply = worker.responses.get(timeout=_RESPONSE_TIMEOUT)
            if reply is None:
                raise BrokenPipeError("Whisper worker exited")
            result = json.loads(reply)
            if not isinstance(result, dict) or (result and result.get("status") not in ("matched", "uncertain")):
                raise ValueError("Invalid Whisper response")
            return result
        except (queue.Empty, ValueError, OSError, subprocess.SubprocessError):
            # Never let a late reply be consumed by the next clip.
            shutdown_worker()
            if stopping is None or not stopping.is_set():
                log.warning("Local recognition unavailable, falling back to fingerprints", exc_info=True)
            return {}


def identify(path, duration_ms, ffmpeg, *, stopping):
    stopped = {"status": "error", "message": "工作台正在关闭，请稍后重新识曲"}
    for attempt in range(16):
        if stopping.is_set():
            return stopped
        if not _busy():
            break
        if attempt == 15:
            return {"status": "error", "message": "系统仍在忙，请空闲时重新识曲"}
        if stopping.wait(3):
            return stopped
    local = _local(path, duration_ms, ffmpeg, stopping)
    if stopping.is_set():
        return stopped
    if local.get("status") == "matched":
        return local
    result = song_identification.identify(path, duration_ms, ffmpeg)
    if result["status"] == "matched" or not local:
        return result
    if result["status"] == "error":
        local["message"] = "。".join(filter(None, (local.get("message"), result["message"])))
        local["error_code"] = result.get("error_code")
    local["candidates"] = (result.get("candidates", []) + local.get("candidates", []))[:5]
    return local
