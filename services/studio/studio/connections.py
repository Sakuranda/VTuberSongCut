"""Local service connections. Never return passwords, cookies or Codex session data."""
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import RLock, Thread, Timer
import time

from fastapi import APIRouter
from pydantic import Field, SecretStr

from .biliup import Biliup
from .domain import Record


class Login(Record):
    username: str = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=1, max_length=2048)


def codex_environment():
    keep = {"PATH", "HOME", "LANG", "USER", "TMPDIR", "CODEX_HOME", "HTTP_PROXY", "HTTPS_PROXY",
            "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "XDG_RUNTIME_DIR"}
    return {**{k: v for k, v in os.environ.items() if k in keep}, "NO_COLOR": "1", "TERM": "dumb"}


class Connections:
    def __init__(self, data: Path):
        self.file = data / "biliup-login.json"
        self.lock = RLock()
        self.bili = Biliup(login=json.loads(self.file.read_text()) if self.file.is_file() else None)
        self.exe = shutil.which(os.environ.get("SONGCUT_CODEX", "codex"))
        self.pending = None
        self.message = self.code = self.url = ""
        self.cache_until = 0
        self.router = APIRouter(prefix="/api/connections")
        self.router.add_api_route("", self.refresh, methods=["GET"])
        self.router.add_api_route("/biliup", self.login, methods=["PUT"])
        self.router.add_api_route("/codex/start", self.start, methods=["POST"])
        self.router.add_api_route("/codex/cancel", self.cancel, methods=["POST"])

    def _logged_in(self):
        if self.exe:
            with suppress(OSError, subprocess.TimeoutExpired):
                return subprocess.run([self.exe, "login", "status"], timeout=8, stdin=subprocess.DEVNULL,
                                      capture_output=True, env=codex_environment()).returncode == 0
        return False

    def status(self):
        with self.lock:
            if time.monotonic() >= self.cache_until:
                self.cached = {**self.bili.status(), "codex": self._logged_in()}
                self.cache_until = time.monotonic() + 15
            return self.cached.copy()

    def view(self):
        status = self.status()
        with self.lock:
            codex = dict(installed=bool(self.exe), connected=status["codex"], pending=bool(self.pending),
                         code=self.code, url=self.url, message=self.message or
                         ("已连接 Codex" if status["codex"] else "等待设备授权" if self.exe else "服务器未安装 Codex"))
            return dict(codex=codex, biliup=dict(configured=self.file.is_file() or bool(os.getenv("SONGCUT_BILIUP_USERNAME")
                        or os.getenv("SONGCUT_BILIUP_COOKIE_FILE")), connected=self.bili.connected, message=status["message"]))

    def refresh(self):
        with self.lock:
            if not self.pending:
                self.cache_until = 0
        return self.view()

    def login(self, body: Login):
        values = dict(username=body.username.strip(), password=body.password.get_secret_value())
        with self.lock:
            client = Biliup(login=values)
            status = client.status()
            if not client.connected:
                client.close()
                raise ValueError(status["message"])
            tmp = self.file.with_suffix(".tmp")
            try:
                with open(tmp, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
                    json.dump(values, stream)
                tmp.replace(self.file)
            finally:
                tmp.unlink(missing_ok=True)
            self.bili.close()
            self.bili = client
            self.cache_until = 0
        return self.view()

    def start(self):
        with self.lock:
            if not self.exe:
                raise ValueError("服务器没有安装 Codex")
            if not self.pending and not self._logged_in():
                self.code = self.url = ""
                self.message = "正在申请设备验证码"
                self.pending = subprocess.Popen([self.exe, "login", "--device-auth"], env=codex_environment(),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
                Thread(target=self._read, args=(self.pending,), daemon=True).start()
        return self.view()

    def _read(self, process):
        timer = Timer(900, process.kill)
        timer.daemon = True
        timer.start()
        try:
            for line in process.stdout:
                line = re.sub(r"\x1b\[[0-9;]*[mK]", "", line)
                with self.lock:
                    if self.pending is not process:
                        break
                    url = re.search(r"https://(?:auth\.openai\.com|chatgpt\.com)/[\w/-]+", line)
                    code = re.search(r"\b[A-Z0-9]{4,6}-[A-Z0-9]{4,6}\b", line)
                    if url:
                        self.url = url[0]
                    if code:
                        self.code = code[0]
                        self.message = "请在官方登录页完成设备验证"
            result = process.wait()
        finally:
            timer.cancel()
            process.stdout.close()
        with self.lock:
            if self.pending is process:
                self.pending = None
                self.code = self.url = ""
                self.message = "" if result == 0 else "设备授权未完成，请检查 NAS 到 OpenAI 的网络连接和设备登录设置"
                self.cache_until = 0

    def _cancel(self):
        with self.lock:
            if self.pending:
                self.pending.kill()
                self.pending = None
            self.code = self.url = self.message = ""
            self.cache_until = 0

    def cancel(self):
        self._cancel()
        return self.view()

    def close(self):
        self._cancel()
        self.bili.close()
