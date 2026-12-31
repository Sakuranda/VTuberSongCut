from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
from threading import Event

import pytest

from studio import song_search as search


@pytest.fixture(autouse=True)
def local_only(monkeypatch, tmp_path):
    monkeypatch.setattr(search, "_PRESSURE", tmp_path / "pressure")
    monkeypatch.setattr(search.song_identification, "identify", lambda *a: pytest.fail("fingerprints"))
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(tmp_path))
    monkeypatch.setenv("SONGCUT_SONG_IDLE_ONLY", "1")
    monkeypatch.delenv("SONGCUT_SONG_PAUSE_WHILE_RECORDING", raising=False)
    monkeypatch.setenv("SONGCUT_WHISPER_MODEL", "test")
    monkeypatch.setenv("SONGCUT_LYRIC_INDEX", str(tmp_path / "missing.db"))
    monkeypatch.setenv("SONGCUT_LYRIC_SEARCH_APIS", "off")
    monkeypatch.setattr(search, "_RESPONSE_TIMEOUT", 5)
    yield
    search.shutdown_worker()


def test_recent_recordings_are_only_scanned_on_opt_in(monkeypatch, tmp_path):
    recording = tmp_path / "other-room.flv"
    recording.touch()
    with monkeypatch.context() as m:
        m.setattr(search.os, "walk", lambda *_: pytest.fail("scanned recordings"))
        m.setattr(search, "_local", lambda *a: {"status": "matched"})
        assert search.identify(recording, 90_000, "ffmpeg", stopping=Event())["status"] == "matched"
    monkeypatch.setenv("SONGCUT_SONG_PAUSE_WHILE_RECORDING", "1")
    assert search._busy()
    os.utime(recording, (1, 1))
    assert not search._busy()


@pytest.mark.parametrize("name, threshold", [("cpu", 45), ("io", 25), ("memory", 10)])
def test_pressure_uses_some_avg10_and_is_optional(monkeypatch, name, threshold):
    search._PRESSURE.mkdir()
    pressure = search._PRESSURE / name
    for value in ["unsupported", f"some avg10={threshold} avg60=90\nfull avg10=90"]:
        pressure.write_text(value)
        assert not search._busy()
    pressure.write_text(f"some avg10={threshold + .1} avg60=0")
    assert search._busy()
    monkeypatch.setenv("SONGCUT_SONG_IDLE_ONLY", "0")
    assert not search._busy()


@pytest.mark.parametrize("mode, count", [("busy", 15), ("cancel", 1), ("recover", 2)])
def test_busy_wait_is_bounded_interruptible_and_resumes(monkeypatch, tmp_path, mode, count):
    waits = []
    stopping = Event()

    def wait(seconds):
        waits.append(seconds)
        return mode == "cancel"

    monkeypatch.setattr(stopping, "wait", wait)
    monkeypatch.setattr(search, "_busy", lambda: mode != "recover" or len(waits) < 2)
    monkeypatch.setattr(search, "_local", lambda *a: {"status": "matched"})
    result = search.identify(tmp_path / "clip", 90_000, "ffmpeg", stopping=stopping)
    assert waits == [3] * count
    assert result["status"] == ("matched" if mode == "recover" else "error")


def test_child_is_low_priority_offline_and_has_isolated_dependencies(monkeypatch, tmp_path):
    monkeypatch.setattr(search.sys, "platform", "linux")
    monkeypatch.setattr(search.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setenv("SONGCUT_SPEECH_PACKAGES", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", "existing")
    monkeypatch.setattr(search.subprocess, "Popen", lambda command, **kw: (command, kw["env"]))
    command, env = search._spawn_worker()
    assert command == ["nice", "-n", "19", "ionice", "-c", "3", sys.executable, "-m",
                       "studio.lyric_match", "--worker"]
    assert env["PYTHONPATH"] == str(tmp_path) + os.pathsep + "existing"
    assert env["HF_HUB_OFFLINE"] == env["MKL_NUM_THREADS"] == "1"
    assert os.environ["PYTHONPATH"] == "existing"


def _child(script):
    return subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            start_new_session=os.name == "posix")


_ECHO = """
import json, sys
for line in sys.stdin:
    print(json.dumps({'title': json.loads(line)['path'], 'status': 'matched'}), flush=True)
"""


def test_parallel_clients_keep_replies_with_their_clips(monkeypatch, tmp_path):
    children = []

    def spawn():
        children.append(_child(_ECHO))
        return children[-1]

    monkeypatch.setattr(search, "_spawn_worker", spawn)
    paths = [tmp_path / f"片段 {i}.mp4" for i in range(10)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda path: search._local(path, 45_000, "ffmpeg"), paths))
    assert [r["title"] for r in results] == [str(path.resolve()) for path in paths]
    assert len(children) == 1
    search.shutdown_worker()
    assert children[0].poll() == 0


@pytest.mark.parametrize("script", [
    "import sys; sys.exit(1)",
    "input(); print('not-json', flush=True)",
    "input(); print('[]', flush=True)",
    "import time; input(); time.sleep(30)",
])
def test_dead_malformed_and_stalled_children_are_replaced(monkeypatch, tmp_path, script):
    child = _child(script)
    monkeypatch.setattr(search, "_spawn_worker", lambda: child)
    monkeypatch.setattr(search, "_RESPONSE_TIMEOUT", .2)
    assert search._local(tmp_path / "bad", 90_000, "ffmpeg") == {}
    assert child.poll() is not None
    monkeypatch.setattr(search, "_spawn_worker", lambda: _child(_ECHO))
    monkeypatch.setattr(search, "_RESPONSE_TIMEOUT", 5)
    good = tmp_path / "good"
    assert search._local(good, 90_000, "ffmpeg")["title"] == str(good.resolve())


def test_shutdown_interrupts_inflight_worker_without_fingerprint_fallback(monkeypatch, tmp_path):
    ready, stopping = Event(), Event()

    def spawn():
        child = _child("import time; input(); time.sleep(30)")
        ready.set()
        return child

    monkeypatch.setattr(search, "_spawn_worker", spawn)
    with ThreadPoolExecutor(max_workers=1) as pool:
        response = pool.submit(search.identify, tmp_path / "clip", 90_000, "ffmpeg", stopping=stopping)
        assert ready.wait(3)
        stopping.set()
        search.shutdown_worker()
        assert "关闭" in response.result(timeout=2)["message"]
    assert search._worker is None
