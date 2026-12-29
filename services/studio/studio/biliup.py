"""Submit a reviewed MP4 to the local biliup Web API and return its queue receipt."""
from __future__ import annotations

from contextlib import closing, suppress
import json
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
from threading import Lock
import time
from uuid import uuid4

import httpx

from .media_ownership import private_asset, publish_source, staging_root, writable_root
from .runtime import data_root, resource_root

logger = logging.getLogger(__name__)
RETAIN_FOREVER_MS = 4102444800000  # 2100-01-01T00:00:00Z
STREAMER_DTO_KEYS = (
    "id", "url", "remark", "filename_prefix", "time_range", "upload_streamers_id",
    "format", "override", "preprocessor", "segment_processor", "downloaded_processor",
    "postprocessor", "opt_args", "excluded_keywords",
)


def _is_rm_step(step) -> bool:
    return step == "rm" or (isinstance(step, dict) and set(step.keys()) == {"rm"})


def _strip_rm_postprocessor(postprocessor) -> tuple[bool, list]:
    """biliup treats postprocessor=None (NULL) as default [HookStep::Rm] (delete after stream)."""
    if postprocessor is None:
        return True, []
    if not isinstance(postprocessor, list):
        return False, []
    cleaned = [step for step in postprocessor if not _is_rm_step(step)]
    return len(cleaned) != len(postprocessor), cleaned


class BiliupSubmissionUnknown(RuntimeError):
    """The non-idempotent queue request may have succeeded. Never retry automatically."""


class Biliup:
    def __init__(self, *, data=None, staging=None, transport: httpx.BaseTransport | None = None, login: dict | None = None):
        self.url = os.getenv("SONGCUT_BILIUP_URL", "").strip().rstrip("/")
        folder = os.getenv("SONGCUT_RECORDINGS")
        self.root = Path(folder).expanduser().resolve() if folder else None
        self.data = data or data_root(resource_root())
        folder = staging or os.getenv("SONGCUT_PUBLISH_STAGING")
        self.staging = Path(folder).expanduser() if folder else None
        self.workdir = PurePosixPath(os.getenv("SONGCUT_BILIUP_WORKDIR", "/opt"))
        self._username = os.getenv("SONGCUT_BILIUP_USERNAME", "")
        self._password = os.getenv("SONGCUT_BILIUP_PASSWORD", "")
        self._cookie_file = os.getenv("SONGCUT_BILIUP_COOKIE_FILE", "")
        if login:
            self._username, self._password = login["username"], login["password"]
            self._cookie_file = ""
        self.connected = False
        self._lock = Lock()
        self._last_api_guard = 0.0
        self._client = httpx.Client(transport=transport, trust_env=False, timeout=15)

    def close(self):
        self._client.close()

    def _request(self, method, path, **kwargs):
        try:
            return self._client.request(method, self.url + path, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            # Server errors can contain cookie paths or upstream credentials.
            raise RuntimeError("无法连接 biliup，请检查网页地址和服务状态") from None

    @staticmethod
    def _check(response):
        if response.status_code == 401:
            raise RuntimeError("请检查 biliup 网页登录配置或更新已过期的会话")
        if response.status_code == 403:
            raise RuntimeError("biliup 拒绝访问，请检查网页用户的投稿权限")
        if not response.is_success:
            raise RuntimeError(f"biliup 请求失败（HTTP {response.status_code}）")

    def _json(self, response):
        self._check(response)
        try:
            return response.json()
        except ValueError:
            raise RuntimeError("无法解析 biliup 回执，请检查网页地址和版本") from None

    def _authenticate(self) -> dict:
        if not self.url:
            raise RuntimeError("尚未配置 biliup 网页地址")
        try:
            url = httpx.URL(self.url)
        except httpx.InvalidURL:
            raise RuntimeError("请检查 biliup 网页地址") from None
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query or url.fragment):
            raise RuntimeError("请使用不含登录信息和查询参数的 biliup 网页地址")
        if not self.workdir.is_absolute():
            raise RuntimeError("请将 SONGCUT_BILIUP_WORKDIR 设为 biliup 容器内的投稿暂存目录绝对路径")
        with self._lock:
            if self._cookie_file:
                try:
                    cookie = Path(self._cookie_file).expanduser().read_text("ascii").strip()
                except (OSError, UnicodeError):
                    raise RuntimeError("无法读取 biliup 网页会话文件") from None
                if not cookie or "\n" in cookie or "\r" in cookie:
                    raise RuntimeError("biliup 会话文件应只包含一行 Cookie 值")
                self._client.headers["Cookie"] = cookie
            me = self._request("GET", "/v1/me")
            if me.status_code == 401 and self._username and self._password and not self._cookie_file:
                self._check(self._request("POST", "/v1/users/login", json={
                    "username": self._username, "password": self._password,
                }))
                me = self._request("GET", "/v1/me")
            profile = self._json(me)
            self.connected = True
            return profile if isinstance(profile, dict) else {}

    def _accounts(self):
        profile = self._authenticate()
        needed = {"template.edit", "account.manage", "upload.submit", "file.view"}
        permissions = profile.get("permissions") if isinstance(profile, dict) else None
        if not isinstance(permissions, list) or not all(p in permissions for p in needed):
            raise RuntimeError("biliup 网页用户需要文件查看、模板编辑、账号管理和投稿权限")
        rows = self._json(self._request("GET", "/v1/users"))
        if not isinstance(rows, list):
            raise RuntimeError("无法读取 biliup 投稿账号列表")
        # The API may put a credential file path in both name and value.
        accounts = [{"id": str(row["id"]), "name": f"账号 #{row['id']}"} for row in rows
                    if isinstance(row, dict) and row.get("platform") == "bilibili-cookies"
                    and type(row.get("id")) is int and row["id"] > 0]
        if not accounts:
            raise RuntimeError("请先在 biliup 中登录并添加 B 站投稿账号")
        return accounts

    def inspect_retention_policy(self) -> dict:
        warnings = []
        database = self.root / "data/data.sqlite3" if self.root else None
        if not database or not database.is_file():
            return {"warnings": [{"code": "database_unavailable"}]}
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for ident, value in db.execute("SELECT id,postprocessor FROM livestreamers"):
                    if _strip_rm_postprocessor(json.loads(value) if value else None)[0]:
                        warnings.append({"code": "rm", "streamer_id": ident})
                if "stream_sessions" in tables:
                    count = db.execute("SELECT count(*) FROM stream_sessions WHERE retain_until IS NULL OR retain_until < ?", (RETAIN_FOREVER_MS,)).fetchone()[0]
                    if count:
                        warnings.append({"code": "retention", "count": count})
                if "segments" in tables:
                    count = db.execute("SELECT count(*) FROM segments WHERE state='pending_delete' OR delete_after IS NOT NULL").fetchone()[0]
                    if count:
                        warnings.append({"code": "pending_delete", "count": count})
        except (sqlite3.Error, ValueError, TypeError):
            warnings.append({"code": "inspection_failed"})
        return {"warnings": warnings}

    def guard_retention(self, state_file: Path) -> dict:
        if os.getenv("SONGCUT_BILIUP_LEGACY_MUTATE_GUARD") != "1":
            return self.inspect_retention_policy()
        writable_root(state_file.parent)
        pending: set[int] = set()
        if state_file.is_file():
            with suppress(OSError, ValueError, TypeError):
                raw = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("pending_worker_reload"), list):
                    pending = {int(x) for x in raw["pending_worker_reload"] if type(x) is int and x > 0}

        fixed_db: list[int] = []
        reloaded: list[int] = []

        if self.root and self.root.is_dir():
            db_file = self.root / "data" / "data.sqlite3"
            if db_file.resolve() == db_file and db_file.is_file() and db_file.stat().st_nlink == 1 and os.access(db_file, os.W_OK):
                with suppress(sqlite3.Error, OSError):
                    con = sqlite3.connect(db_file, timeout=5)
                    con.row_factory = sqlite3.Row
                    try:
                        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if "livestreamers" in tables:
                            updates = []
                            for row in con.execute("SELECT id, postprocessor FROM livestreamers"):
                                sid = row["id"]
                                raw_pp = row["postprocessor"]
                                parsed_pp = None
                                if raw_pp is not None:
                                    with suppress(ValueError, TypeError):
                                        parsed_pp = json.loads(raw_pp) if isinstance(raw_pp, str) else raw_pp
                                needs_fix, cleaned = _strip_rm_postprocessor(parsed_pp)
                                if needs_fix:
                                    pending.add(sid)
                                    updates.append((json.dumps(cleaned), sid))
                            with con:
                                for pp_json, sid in updates:
                                    con.execute("UPDATE livestreamers SET postprocessor=? WHERE id=?", (pp_json, sid))
                                    fixed_db.append(sid)
                                if "stream_sessions" in tables:
                                    con.execute(
                                        "UPDATE stream_sessions SET retain_until=? "
                                        "WHERE ended_at IS NULL AND (retain_until IS NULL OR retain_until < ?)",
                                        (RETAIN_FOREVER_MS, RETAIN_FOREVER_MS),
                                    )
                                if "segments" in tables:
                                    con.execute(
                                        "UPDATE segments SET state='finished', delete_after=NULL "
                                        "WHERE state='pending_delete'"
                                    )
                    finally:
                        con.close()

        now = time.monotonic()
        should_poll_api = bool(pending) or not state_file.is_file() or (now - self._last_api_guard >= 60.0)
        if should_poll_api and self.url and (self._username or self._cookie_file):
            self._last_api_guard = now
            with suppress(RuntimeError):
                self._authenticate()
                rows = self._json(self._request("GET", "/v1/streamers"))
                if isinstance(rows, list):
                    for item in rows:
                        if not isinstance(item, dict) or type(item.get("id")) is not int:
                            continue
                        sid = item["id"]
                        needs_fix, cleaned = _strip_rm_postprocessor(item.get("postprocessor"))
                        if needs_fix:
                            pending.add(sid)
                        if sid in pending:
                            is_idle = item.get("status") == "Idle" and item.get("upload_status") in (None, "Idle")
                            if is_idle:
                                payload = {k: item.get(k) for k in STREAMER_DTO_KEYS}
                                payload["postprocessor"] = cleaned
                                resp = self._request("PUT", "/v1/streamers", json=payload)
                                if resp.is_success:
                                    pending.discard(sid)
                                    reloaded.append(sid)
                                    logger.info("Reloaded idle biliup streamer worker id=%s with non-deleting postprocessor", sid)

        with suppress(OSError):
            state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = private_asset(state_file.with_suffix(".tmp"))
            tmp.write_text(json.dumps({"pending_worker_reload": sorted(pending)}), encoding="utf-8")
            tmp.replace(state_file)

        return {"pending_worker_reload": sorted(pending), "fixed_db": fixed_db, "reloaded": reloaded}

    def status(self) -> dict:
        self.connected = False
        try:
            accounts = self._accounts()
        except RuntimeError as exc:
            return {"ready": False, "message": str(exc), "accounts": []}
        return {"ready": True, "message": "已连接 biliup，提交前将验证所选账号", "accounts": accounts}

    def _enqueue(self, filename, template_id):
        # A timeout after sending this request must leave the staged media intact.
        unknown = BiliupSubmissionUnknown(
            f"未能确认投稿结果，请先在 biliup 上传队列核对文件 {filename}，避免重复投稿"
        )
        try:
            response = self._request("POST", "/v1/uploads",
                                     json={"files": [filename], "template_id": template_id})
        except RuntimeError:
            raise unknown from None
        if response.is_server_error or response.status_code == 408:
            raise unknown
        self._check(response)
        try:
            body = response.json()
        except ValueError:
            raise unknown from None
        task_id = body.get("task_id") if isinstance(body, dict) else None
        if not isinstance(task_id, str) or not task_id.strip():
            raise unknown
        return {"status": "queued", "task_id": task_id, "template_id": template_id,
                "message": "已交给 biliup 排队，请在上传队列查看投稿结果"}

    def submit(self, video: Path, cover: Path, *, title: str, description: str, tags: list[str],
               tid: int, scheduled_at: int | None, account: str, copyright: int = 2,
               source: str = "") -> dict:
        if not title.strip() or len(title) > 80:
            raise ValueError("请填写不超过 80 字的标题")
        if any(token in field for token in ("{title}", "{streamer}", "{url}") for field in (title, description)):
            raise ValueError("请先替换标题或简介中未填写的 biliup 模板变量")
        if copyright not in (1, 2) or (copyright == 2 and not source.strip()):
            raise ValueError("请确认稿件类型并为转载稿件填写来源")
        if not tags or not all(t.strip() for t in tags) or tid <= 0:
            raise ValueError("请选择分区并填写标签")
        if scheduled_at is not None and not 7200 <= scheduled_at - int(time.time()) <= 15 * 86400:
            raise ValueError("请将定时发布时间设在 2 小时至 15 天后")
        cover = publish_source(self.data, cover, cover=True)
        video = publish_source(self.data, video, draft_id=cover.parent.name)
        approved = {path: path.stat() for path in (video, cover)}
        # Some legacy biliup instances only list bare names in their recording
        # directory. This explicit mode can create reviewed outputs, never unlink.
        create_only = self.staging is None and os.getenv("SONGCUT_BILIUP_CREATE_ONLY") == "1"
        if create_only:
            if not self.root or not self.root.is_dir() or self.root.resolve() != self.root:
                raise ValueError("找不到 biliup 共享目录")
            staging = self.root
        else:
            staging = staging_root(self.data, self.staging)
            staging.mkdir(parents=True, exist_ok=True)
        if account not in {row["id"] for row in self._accounts()}:
            raise ValueError("请重新选择已在 biliup 登记的 B 站账号")
        try:
            profile = self._json(self._request("GET", f"/v1/users/{account}"))
        except RuntimeError:
            raise RuntimeError("无法验证 B 站登录状态，请在 biliup 检查投稿账号") from None
        if not isinstance(profile, dict) or profile.get("code", 0) != 0 or not profile.get("data"):
            raise RuntimeError("请先在 biliup 重新登录 B 站投稿账号")

        # biliup accepts bare filenames from its staging mount and reads them
        # asynchronously. Keep independent copies so later edits cannot change a submission.
        name = "songcut-publish-" + uuid4().hex
        movie = staging / (name + ".mp4")
        image = staging / (name + cover.suffix.lower())
        partial = movie.with_suffix(".part")
        template = {
            "template_name": name, "user_cookie": f"account:{account}", "uploader": "biliup-rs",
            "copyright": copyright, "copyright_source": source.strip() if copyright == 2 else "",
            "cover_path": str(self.workdir / image.name), "tid": tid, "tags": tags,
            # biliup treats these two fields as strftime templates.
            "title": title.replace("%", "%%"), "description": description.replace("%", "%%"),
            "dtime": scheduled_at,
        }
        created = []
        keep = False
        try:
            if (staging.resolve() if create_only else staging_root(self.data, self.staging)) != staging:
                raise ValueError("投稿暂存目录已改变")
            for source_file, destination in ((cover, image), (video, movie if create_only else partial)):
                with source_file.open("rb") as stream:
                    publish_source(self.data, source_file, cover=source_file == cover, draft_id=cover.parent.name)
                    if not os.path.samestat(approved[source_file], os.fstat(stream.fileno())):
                        raise ValueError("成片或封面已替换，请重新审核")
                    with destination.open("xb") as output:
                        created.append(destination)
                        shutil.copyfileobj(stream, output)
            if not create_only:
                os.link(partial, movie)
                created.append(movie)
                partial.unlink()
            videos = self._json(self._request("GET", "/v1/videos"))
            if not isinstance(videos, list) or not any(
                isinstance(v, dict) and v.get("name") == movie.name for v in videos
            ):
                raise RuntimeError("biliup 看不到已导出的 MP4，请核对共享投稿暂存目录")
            saved = self._json(self._request("POST", "/v1/upload/streamers", json=template))
            if not isinstance(saved, dict) or type(saved.get("id")) is not int or saved["id"] <= 0:
                raise RuntimeError("biliup 未返回投稿模板编号")
            if saved.get("cover_path") != template["cover_path"] or saved.get("dtime") != scheduled_at:
                raise RuntimeError("biliup 未保留封面或发布时间，已停止提交")
            receipt = self._enqueue(movie.name, saved["id"])
            keep = True
            return receipt
        except BiliupSubmissionUnknown:
            keep = True
            raise
        except OSError:
            raise RuntimeError("无法将投稿文件写入 biliup 投稿暂存目录，请检查权限与剩余空间") from None
        finally:
            if not keep and not create_only:
                for path in created:
                    with suppress(OSError):
                        path.unlink()
