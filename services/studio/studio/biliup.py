"""Submit a reviewed MP4 to the local biliup Web API and return its queue receipt."""
from __future__ import annotations

from contextlib import suppress
import os
from pathlib import Path, PurePosixPath
import shutil
from threading import Lock
import time
from uuid import uuid4

import httpx


class BiliupSubmissionUnknown(RuntimeError):
    """The non-idempotent queue request may have succeeded. Never retry automatically."""


class Biliup:
    def __init__(self, *, transport: httpx.BaseTransport | None = None, login: dict | None = None):
        self.url = os.getenv("SONGCUT_BILIUP_URL", "").strip().rstrip("/")
        folder = os.getenv("SONGCUT_RECORDINGS")
        self.root = Path(folder).expanduser() if folder else None
        self.workdir = PurePosixPath(os.getenv("SONGCUT_BILIUP_WORKDIR", "/opt"))
        self._username = os.getenv("SONGCUT_BILIUP_USERNAME", "")
        self._password = os.getenv("SONGCUT_BILIUP_PASSWORD", "")
        self._cookie_file = os.getenv("SONGCUT_BILIUP_COOKIE_FILE", "")
        if login:
            self._username, self._password = login["username"], login["password"]
            self._cookie_file = ""
        self.connected = False
        self._lock = Lock()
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

    def _accounts(self):
        if not self.url:
            raise RuntimeError("尚未配置 biliup 网页地址")
        try:
            url = httpx.URL(self.url)
        except httpx.InvalidURL:
            raise RuntimeError("请检查 biliup 网页地址") from None
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query or url.fragment):
            raise RuntimeError("请使用不含登录信息和查询参数的 biliup 网页地址")
        if not self.root or not self.root.is_dir() or not os.access(self.root, os.W_OK):
            raise RuntimeError("请将 SONGCUT_RECORDINGS 设为可写的 biliup 录播目录")
        if not self.workdir.is_absolute():
            raise RuntimeError("请将 SONGCUT_BILIUP_WORKDIR 设为 biliup 容器内的录播目录绝对路径")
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
        if video.suffix.lower() != ".mp4" or cover.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
            raise ValueError("投稿需要 MP4 视频和 JPG 或 PNG 封面")
        if not all(p.is_file() and p.stat().st_size for p in (video, cover)):
            raise ValueError("找不到已审核的视频或封面，请重新生成")
        if account not in {row["id"] for row in self._accounts()}:
            raise ValueError("请重新选择已在 biliup 登记的 B 站账号")
        try:
            profile = self._json(self._request("GET", f"/v1/users/{account}"))
        except RuntimeError:
            raise RuntimeError("无法验证 B 站登录状态，请在 biliup 检查投稿账号") from None
        if not isinstance(profile, dict) or profile.get("code", 0) != 0 or not profile.get("data"):
            raise RuntimeError("请先在 biliup 重新登录 B 站投稿账号")

        # biliup accepts bare filenames from its recording root and reads them
        # asynchronously. Keep independent copies so later edits cannot change a submission.
        name = "songcut-publish-" + uuid4().hex
        movie = self.root / (name + ".mp4")
        image = self.root / (name + cover.suffix.lower())
        partial = movie.with_suffix(".part")
        template = {
            "template_name": name, "user_cookie": f"account:{account}", "uploader": "biliup-rs",
            "copyright": copyright, "copyright_source": source.strip() if copyright == 2 else "",
            "cover_path": str(self.workdir / image.name), "tid": tid, "tags": tags,
            # biliup treats these two fields as strftime templates.
            "title": title.replace("%", "%%"), "description": description.replace("%", "%%"),
            "dtime": scheduled_at,
        }
        keep = False
        try:
            shutil.copyfile(cover, image)
            shutil.copyfile(video, partial)
            partial.rename(movie)
            videos = self._json(self._request("GET", "/v1/videos"))
            if not isinstance(videos, list) or not any(
                isinstance(v, dict) and v.get("name") == movie.name for v in videos
            ):
                raise RuntimeError("biliup 看不到已导出的 MP4，请核对共享录播目录")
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
            raise RuntimeError("无法将投稿文件写入 biliup 录播目录，请检查权限与剩余空间") from None
        finally:
            if not keep:
                for path in (partial, image, movie):
                    with suppress(OSError):
                        path.unlink()
