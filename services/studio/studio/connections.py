"""Local service connections. Never return passwords, cookies or CLI session data."""
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event, RLock, Thread, Timer
import time
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request
from pydantic import Field, SecretStr

from .biliup import Biliup
from .domain import Record


_configured_proxy = ""


class Login(Record):
    username: str = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=1, max_length=2048)


class AuthCode(Record):
    code: SecretStr = Field(min_length=1, max_length=4096)


class ProxyConfig(Record):
    proxy: str = Field(default="", max_length=300)


def validate_ai_proxy(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if any(ch.isspace() for ch in value):
        raise ValueError("代理地址不能包含空格或换行")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https", "socks5", "socks5h"}
        or not parsed.hostname
        or parsed.port is None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("请填写形如 http://192.168.31.133:7890 或 socks5://127.0.0.1:7890 的代理地址")
    return value.rstrip("/")


def mask_proxy(value: str) -> str:
    if not value:
        return ""
    parsed = urlsplit(value)
    if not parsed.password:
        return value
    host = f"[{parsed.hostname}]" if ":" in (parsed.hostname or "") else (parsed.hostname or "")
    user = f"{parsed.username}:***@" if parsed.username else "***@"
    netloc = f"{user}{host}:{parsed.port}" if parsed.port else f"{user}{host}"
    return urlunsplit((parsed.scheme, netloc, "", "", ""))


def _apply_ai_proxy(env: dict[str, str], proxy: str | None = None) -> dict[str, str]:
    effective = _configured_proxy if proxy is None else proxy
    if not effective and proxy is None:
        effective = os.environ.get("SONGCUT_AI_PROXY", "").strip()
    if effective:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[key] = effective
    return env


def codex_environment(proxy: str | None = None):
    keep = {"PATH", "HOME", "LANG", "USER", "TMPDIR", "CODEX_HOME", "HTTP_PROXY", "HTTPS_PROXY",
            "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "XDG_RUNTIME_DIR"}
    env = {**{k: v for k, v in os.environ.items() if k in keep}, "NO_COLOR": "1", "TERM": "dumb"}
    return _apply_ai_proxy(env, proxy)


def antigravity_environment(proxy: str | None = None):
    keep = {"PATH", "HOME", "LANG", "USER", "TMPDIR", "HTTP_PROXY", "HTTPS_PROXY",
            "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME",
            "XDG_DATA_HOME", "AGY_ADC_AUTH", "AGY_ACCOUNT",
            "AGY_CA_CERT", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GEMINI_BASE_URL",
            "GEMINI_API_KEY"}
    if not sys.platform.startswith("linux") or os.environ.get("SONGCUT_USE_SYSTEM_KEYRING") == "1":
        keep.add("DBUS_SESSION_BUS_ADDRESS")
    env = {
        **{k: v for k, v in os.environ.items() if k in keep},
        "NO_COLOR": "1",
        "TERM": "dumb",
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
    }
    return _apply_ai_proxy(env, proxy)


def resolve_antigravity_exe() -> str | None:
    configured = os.environ.get("SONGCUT_ANTIGRAVITY", "").strip()
    if configured:
        found = shutil.which(configured)
        if found:
            return found
        candidate = Path(configured).expanduser()
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    found = shutil.which("agy")
    if found:
        return found
    home = Path.home()
    for fallback in (home / "songcut" / "bin" / "agy", home / ".local" / "bin" / "agy"):
        if fallback.is_file() and os.access(fallback, os.X_OK):
            return str(fallback)
    return None


class Connections:
    def __init__(self, data: Path, staging=None):
        self.data, self.staging = data, staging
        global _configured_proxy
        self.file = data / "biliup-login.json"
        self.proxy_file = data / "ai-proxy.json"
        self.lock = RLock()
        self.proxy = self._load_proxy()
        _configured_proxy = self.proxy
        self.bili = Biliup(data=self.data, staging=self.staging, login=json.loads(self.file.read_text()) if self.file.is_file() else None)
        self.exe = shutil.which(os.environ.get("SONGCUT_CODEX", "codex"))
        self.antigravity_exe = resolve_antigravity_exe()
        self.pending = None
        self.message = self.code = self.url = ""
        self.agy_pending = None
        self.agy_submitting = False
        self.agy_url = self.agy_message = ""
        self._agy_url_ready = Event()
        self._agy_done = Event()
        self.cache_until = 0
        self.router = APIRouter(prefix="/api/connections")
        self.router.add_api_route("", self.refresh, methods=["GET"])
        self.router.add_api_route("/biliup", self.login, methods=["PUT"])
        self.router.add_api_route("/proxy", self.save_proxy, methods=["PUT"])
        self.router.add_api_route("/codex/start", self.start, methods=["POST"])
        self.router.add_api_route("/codex/cancel", self.cancel, methods=["POST"])
        self.router.add_api_route("/antigravity/start", self.antigravity_start, methods=["POST"])
        self.router.add_api_route("/antigravity/submit", self.antigravity_submit, methods=["POST"])
        self.router.add_api_route("/antigravity/cancel", self.antigravity_cancel, methods=["POST"])
        self.router.add_api_route("/antigravity/logout", self.antigravity_logout, methods=["POST"])

    def _load_proxy(self) -> str:
        if self.proxy_file.is_file():
            with suppress(OSError, ValueError, TypeError):
                saved = json.loads(self.proxy_file.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(saved.get("proxy"), str):
                    return validate_ai_proxy(saved["proxy"])
        with suppress(ValueError):
            return validate_ai_proxy(os.environ.get("SONGCUT_AI_PROXY", ""))
        return ""

    def save_proxy(self, body: ProxyConfig):
        global _configured_proxy
        cleaned = validate_ai_proxy(body.proxy)
        with self.lock:
            self.proxy_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.proxy_file.with_suffix(".tmp")
            try:
                with open(tmp, "w", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
                    json.dump({"proxy": cleaned}, stream)
                tmp.replace(self.proxy_file)
            finally:
                tmp.unlink(missing_ok=True)
            self.proxy = cleaned
            _configured_proxy = cleaned
            self.cache_until = 0
        return self.view()

    def _logged_in(self):
        if self.exe:
            with suppress(OSError, subprocess.TimeoutExpired):
                return subprocess.run([self.exe, "login", "status"], timeout=8, stdin=subprocess.DEVNULL,
                                      capture_output=True, env=codex_environment(self.proxy)).returncode == 0
        return False

    def _antigravity_logged_in(self):
        if self.antigravity_exe:
            with suppress(OSError, subprocess.TimeoutExpired):
                return subprocess.run([self.antigravity_exe, "login", "--status"], timeout=8,
                                      stdin=subprocess.DEVNULL, capture_output=True,
                                      env=antigravity_environment(self.proxy)).returncode == 0
        return False

    def status(self):
        with self.lock:
            if time.monotonic() >= self.cache_until:
                self.cached = {
                    **self.bili.status(),
                    "codex": self._logged_in(),
                    "antigravity": self._antigravity_logged_in(),
                }
                self.cache_until = time.monotonic() + 15
            return self.cached.copy()

    def view(self):
        status = self.status()
        gateway_port = 0
        if self.bili.url and os.getenv("SONGCUT_RECORDINGS", "").strip():
            gateway_port = int(os.getenv("SONGCUT_BILIUP_GATEWAY_PORT", "19158") or "0")
        with self.lock:
            codex = dict(installed=bool(self.exe), connected=status["codex"], pending=bool(self.pending),
                         code=self.code, url=self.url, message=self.message or
                         ("已连接 Codex" if status["codex"] else "等待设备授权" if self.exe else "服务器未安装 Codex"))
            antigravity = dict(
                installed=bool(self.antigravity_exe),
                connected=status["antigravity"],
                pending=bool(self.agy_pending),
                url=self.agy_url,
                message=self.agy_message or (
                    "已连接 Antigravity" if status["antigravity"]
                    else "等待 Google 授权" if self.antigravity_exe
                    else "服务器未安装 Antigravity CLI"
                ),
            )
            return dict(
                codex=codex,
                antigravity=antigravity,
                proxy=mask_proxy(self.proxy),
                biliup=dict(
                    manage_url=os.getenv("SONGCUT_BILIUP_MANAGE_URL", "").strip() if gateway_port > 0 else "",
                    configured=self.file.is_file() or bool(
                        os.getenv("SONGCUT_BILIUP_USERNAME") or os.getenv("SONGCUT_BILIUP_COOKIE_FILE")
                    ),
                    connected=self.bili.connected,
                    message=status["message"],
                    gateway_port=gateway_port,
                ),
            )

    def refresh(self, request: Request):
        with self.lock:
            if not self.pending and not self.agy_pending:
                self.cache_until = 0
        result = self.view()
        biliup = result["biliup"]
        if biliup["gateway_port"] > 0 and not biliup["manage_url"] and request.url.scheme == "http":
            biliup["manage_url"] = str(request.url.replace(port=biliup["gateway_port"], path="/", query=""))
        return result

    def login(self, body: Login):
        values = dict(username=body.username.strip(), password=body.password.get_secret_value())
        with self.lock:
            client = Biliup(data=self.data, staging=self.staging, login=values)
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
                self.pending = subprocess.Popen([self.exe, "login", "--device-auth"], env=codex_environment(self.proxy),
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

    def antigravity_start(self):
        wait_event = None
        with self.lock:
            if not self.antigravity_exe:
                raise ValueError("服务器没有安装 Antigravity CLI")
            if not self.agy_pending and not self._antigravity_logged_in():
                self.agy_url = ""
                self.agy_submitting = False
                self.agy_message = "正在获取 Google 授权地址"
                self._agy_url_ready = Event()
                self._agy_done = Event()
                self.agy_pending = subprocess.Popen(
                    [self.antigravity_exe, "login", "--no-browser"],
                    env=antigravity_environment(self.proxy),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                )
                wait_event = self._agy_url_ready
                Thread(
                    target=self._read_antigravity,
                    args=(self.agy_pending, self._agy_url_ready, self._agy_done),
                    daemon=True,
                ).start()
        if wait_event is not None:
            wait_event.wait(timeout=1.5)
        return self.view()

    def _read_antigravity(self, process, url_ready: Event, done_event: Event):
        timer = Timer(900, process.kill)
        timer.daemon = True
        timer.start()
        diag = ""
        try:
            for line in process.stdout:
                clean = re.sub(r"\x1b\[[0-9;]*[mK]", "", line)
                low = clean.lower()
                if "invalid_grant" in low:
                    diag = "Google 授权码无效或已过期，请重新点击登录获取最新链接并粘贴授权码"
                elif any(k in low for k in ("timed out", "timeout", "deadline exceeded", "connection refused", "network is unreachable")):
                    diag = "服务器连接 Google 服务超时，请在下方填写可用的 AI 代理地址后重试"
                with self.lock:
                    if self.agy_pending is not process:
                        break
                    url = re.search(r"https://(?:accounts\.google\.com|antigravity\.google)/[^\s\"'<>]+", clean)
                    if url:
                        self.agy_url = url[0]
                        self.agy_message = "打开 Google 授权页完成登录，再粘贴返回的授权码或完整回调链接"
                        url_ready.set()
            result = process.wait()
        finally:
            timer.cancel()
            with suppress(OSError):
                process.stdout.close()
            if process.stdin and not process.stdin.closed:
                with suppress(OSError):
                    process.stdin.close()
            url_ready.set()
        with self.lock:
            if self.agy_pending is process:
                self.agy_pending = None
                self.agy_submitting = False
                self.agy_url = ""
                self.agy_message = (
                    "" if result == 0
                    else (diag or "Google 授权未完成，请核对授权码或检查下方 AI 代理地址设置")
                )
                self.cache_until = 0
            done_event.set()

    def antigravity_submit(self, body: AuthCode):
        lines = [part.strip() for part in body.code.get_secret_value().splitlines() if part.strip()]
        if not lines:
            raise ValueError("请输入有效的 Google 授权码或回调链接")
        token_line = lines[0]
        with self.lock:
            if not self.agy_pending:
                raise ValueError("当前没有待完成的 Antigravity 授权，请先点击登录")
            if self.agy_submitting:
                raise ValueError("正在验证授权码，请稍候")
            self.agy_submitting = True
            self.agy_message = "正在验证 Google 授权码"
            process = self.agy_pending
            done_event = self._agy_done
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.write(token_line + "\n")
                process.stdin.flush()
                process.stdin.close()
        except OSError:
            self._cancel_antigravity("无法写入授权码，请重新发起登录")
            raise ValueError("授权会话已失效，请重新发起登录") from None
        if not done_event.wait(timeout=25):
            self._cancel_antigravity("验证 Google 授权超时，请检查服务器网络或代理后重试")
            raise ValueError("验证 Google 授权超时，请检查服务器网络或代理后重试")
        with self.lock:
            self.cache_until = 0
        if not self.status()["antigravity"]:
            with self.lock:
                msg = self.agy_message or "Google 授权未通过，请重新发起登录并粘贴完整的授权码"
            raise ValueError(msg)
        return self.view()

    def _cancel_antigravity(self, message: str = ""):
        with self.lock:
            if self.agy_pending:
                with suppress(OSError):
                    if self.agy_pending.stdin and not self.agy_pending.stdin.closed:
                        self.agy_pending.stdin.close()
                with suppress(OSError):
                    self.agy_pending.kill()
                self.agy_pending = None
            self.agy_submitting = False
            self.agy_url = ""
            self.agy_message = message
            self._agy_done.set()
            self.cache_until = 0

    def antigravity_cancel(self):
        self._cancel_antigravity()
        return self.view()

    def antigravity_logout(self):
        self._cancel_antigravity()
        with self.lock:
            if not self.antigravity_exe:
                raise ValueError("服务器没有安装 Antigravity CLI")
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [self.antigravity_exe, "logout"],
                    timeout=10,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    env=antigravity_environment(self.proxy),
                )
            self.agy_message = ""
            self.cache_until = 0
        return self.view()

    def close(self):
        global _configured_proxy
        _configured_proxy = ""
        self._cancel()
        self._cancel_antigravity()
        self.bili.close()
