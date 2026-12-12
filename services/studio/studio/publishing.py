"""Persistent, revisioned review queue. Only the confirmed submit route contacts the upload API."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from fastapi import APIRouter
from fastapi.responses import FileResponse
from pydantic import Field, StrictBool

from . import cover
from .adapters.media import export_stem
from .biliup import BiliupSubmissionUnknown
from .connections import Connections
from .domain import Clip, Project, Record, uid
from .store import ConflictError

log = logging.getLogger(__name__)


class Fields(Record):
    description: str = ""
    tags: list[str] = Field(default_factory=lambda: ["虚拟主播", "翻唱", "直播切片"])
    tid: int = Field(default=31, ge=1)
    account: str = ""
    cover_prompt: str = "保留主播形象，突出舞台灯光和现场演唱氛围。只在曲名明确时加上简洁清晰的中文歌名。"
    copyright: int = Field(default=2, ge=1, le=2)
    source: str = ""


class Defaults(Fields):
    title_template: str = Field(default="【{performer}】{title}｜{date} 直播切片", min_length=1)
    auto_cover: bool = True


class Revision(Record):
    revision: int


class Edits(Fields, Revision):
    title: str
    scheduled_at: int | None = None


class Submit(Revision):
    confirmed: StrictBool


def render_title(template, project, clip, song=""):
    date = re.search(r"(20\d\d)-?(\d\d)-?(\d\d)", project.source_name)
    stamp = "-".join(date.groups()) if date else datetime.now().strftime("%Y-%m-%d")
    seconds = clip.start_ms // 1000
    values = {"performer": clip.performer or os.getenv("SONGCUT_PERFORMER", "主播"),
              "title": song or clip.title, "date": stamp, "source": Path(project.source_name).stem,
              "start": f"{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}"}
    return re.sub(r"\{(performer|title|date|source|start)\}", lambda m: values[m[1]], template).strip()


class Publishing:
    def __init__(self, config, store, media, runner):
        self.store, self.media, self.runner = store, media, runner
        self.folder = config.data / "publishing"
        self.connections = Connections(config.data)
        self.covers = ThreadPoolExecutor(max_workers=1, thread_name_prefix="covers")
        self.router = APIRouter(prefix="/api")
        for path, func, method in [
            ("/publishing", self.listing, "GET"),
            ("/publishing/settings", self.save_settings, "PUT"),
            ("/projects/{ident}/clips/{clip_id}/prepare", self.prepare, "POST"),
            ("/publishing/{ident}", self.edit, "PUT"),
            ("/publishing/{ident}/cover", self.generate, "POST"),
            ("/publishing/{ident}/frame", self.frame, "POST"),
            ("/publishing/{ident}/submit", self.submit, "POST"),
            ("/publishing/{ident}/{asset}", self.asset, "GET"),
        ]:
            self.router.add_api_route(path, func, methods=[method])
        with store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS publish_defaults (id INTEGER PRIMARY KEY, data TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, project_id TEXT, clip_id TEXT,
                          data TEXT NOT NULL, UNIQUE(project_id, clip_id))""")
            for raw, in db.execute("SELECT data FROM drafts").fetchall():
                d = json.loads(raw)
                if d["status"] == "submitting":
                    self._write(db, d, "uncertain", "提交期间服务重启，请先在 biliup 核对，避免重复投稿")
                elif d["status"] in {"preparing", "covering"}:
                    self._write(db, d, "failed", "服务重启，请重新准备视频或封面")

    def close(self):
        self.covers.shutdown(wait=True)
        self.connections.close()

    def settings(self):
        with self.store.connect() as db:
            row = db.execute("SELECT data FROM publish_defaults WHERE id=1").fetchone()
        return Defaults.model_validate_json(row[0]) if row else Defaults(source=os.getenv("SONGCUT_SOURCE_URL", ""))

    def save_settings(self, body: Defaults):
        if not body.title_template.strip() or re.search(r"[{}]", re.sub(
                r"\{(performer|title|date|source|start)\}", "", body.title_template)):
            raise ValueError("请使用标题模板下方列出的变量")
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO publish_defaults VALUES (1,?)", (body.model_dump_json(),))
        return body

    @staticmethod
    def _read(db, ident, revision=None):
        row = db.execute("SELECT data FROM drafts WHERE id=?", (ident,)).fetchone()
        if not row:
            raise KeyError(ident)
        d = json.loads(row[0])
        if revision is not None and (d["revision"] != revision or d["status"] not in {"review", "failed"}):
            raise ConflictError("稿件已变化或正在处理，请刷新复核队列")
        return d

    @staticmethod
    def _write(db, d, status, message):
        d.update(status=status, message=message, revision=d["revision"] + 1)
        db.execute("""INSERT INTO drafts VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data""",
                   (d["id"], d["project_id"], d["clip_id"], json.dumps(d, ensure_ascii=False)))

    def _finish(self, d, status, message):
        with self.store.connect() as db:
            self._write(db, d, status, message)
        return self._view(d)

    def _view(self, d, project=None):
        project = project or self.store.get(d["project_id"])
        clip = Clip.model_validate(d["_clip"])
        result = {k: v for k, v in d.items() if not k.startswith("_")}
        result.update(has_video=bool(d["_video"] and Path(d["_video"]).is_file()),
                      has_cover=self._cover(d).is_file(), clip_title=clip.title,
                      start_ms=clip.start_ms, end_ms=clip.end_ms, source_name=project.source_name)
        if clip in project.clips:
            result["project_revision"] = project.revision
        return result

    def listing(self):
        with self.store.connect() as db:
            rows = db.execute("""SELECT d.data,p.data FROM drafts d JOIN projects p ON d.project_id=p.id
                                 ORDER BY d.rowid DESC""").fetchall()
        items = []
        for raw, data in rows:
            project, d = Project.model_validate_json(data), json.loads(raw)
            if any(c.id == d["clip_id"] for c in project.clips) or d["status"] in {"submitted", "uncertain", "submitting"}:
                items.append(self._view(d, project))
        return {**self.connections.status(), "settings": self.settings(), "items": items}

    def _cover(self, d):
        return self.folder / d["id"] / "cover.jpg"

    def asset(self, ident: str, asset: str):
        with self.store.connect() as db:
            d = self._read(db, ident)
        path = {"cover": self._cover(d), "video": Path(d["_video"])}[asset]
        if not path.is_file() or d["status"] == "preparing":
            raise KeyError(asset)
        if asset == "video":
            clip = Clip.model_validate(d["_clip"])
            clip.title = d["title"] or clip.title
            name = export_stem("{title} - {start}", clip, "", 1, set()) + ".mp4"
            return FileResponse(path, filename=name, content_disposition_type="inline")
        return FileResponse(path)

    def edit(self, ident: str, body: Edits):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            if d["title"] != body.title:
                d["_custom_title"] = True
            d.update(body.model_dump(exclude={"revision"}))
            self._write(db, d, d["status"], "已保存修改" if d["status"] == "review" else d["message"])
        return self._view(d)

    def _begin(self, project, clip, auto=False):
        defaults = self.settings()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM drafts WHERE project_id=? AND clip_id=?", (project.id, clip.id)).fetchone()
            if row:
                d = json.loads(row[0])
                if auto and d["status"] != "failed":
                    return None
                if d["status"] not in {"review", "failed"}:
                    raise ConflictError("稿件正在处理或已交给 biliup，请勿重复提交")
            else:
                d = defaults.model_dump(exclude={"title_template", "auto_cover"})
                d.update(id=uid(), revision=0, project_id=project.id, clip_id=clip.id,
                         _template=defaults.title_template, _custom_title=False, scheduled_at=None)
                d["source"] = d["source"] or os.getenv("SONGCUT_SOURCE_URL", "")
            if not d["_custom_title"]:
                d["title"] = render_title(d["_template"], project, clip)
            d.update(project_revision=project.revision, _clip=clip.model_dump(), _video="", _auto=defaults.auto_cover)
            self._write(db, d, "preparing", "正在准备 MP4 和视频截图")
        return d

    def prepare(self, ident: str, clip_id: str, body: Revision):
        project = self.store.get(ident)
        if project.revision != body.revision:
            raise ConflictError("录播已修改，请重新载入")
        clip = next((c for c in project.clips if c.id == clip_id), None)
        if not clip or not project.has_video:
            raise ValueError("请选择包含视频的片段")
        def render(job):
            folder = self.folder / d["id"]
            try:
                folder.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=folder) as tmp:
                    video = self.media.review_video(project, clip, Path(tmp),
                                on_progress=lambda value: self.runner.update_progress(job, value))
                    video.replace(folder / "video.mp4")
                self._ready(d, folder / "video.mp4")
            except Exception:
                self._finish(d, "failed", "成片准备失败，请检查视频、字幕设置和磁盘空间后重试")
                raise
            return []
        # Acquire a slot before changing the existing review snapshot.
        with self.runner.reserve(project.id):
            d = self._begin(project, clip)
            result = self._view(d, project)
            try:
                self.runner.submit(project.id, "prepare", render, project.revision)
            except Exception:
                self._finish(d, "failed", "无法启动成片任务，请稍后重试")
                raise
        return result

    def on_export(self, project: Project, clip: Clip, path: Path):
        d = self._begin(project, clip, auto=True)
        if d:
            self._ready(d, path)

    def _ready(self, d, path):
        d["_video"] = str(path)
        self._cover(d).unlink(missing_ok=True)
        try:
            self._snapshot(d, self._cover(d))
        except Exception:
            log.exception("Cannot prepare thumbnail for draft %s", d["id"])
            self._finish(d, "failed", "成片已保存，截图失败，请重新截取封面")
            return
        if d["_auto"] and self.connections.status()["codex"]:
            self._start_cover(d)
        else:
            self._finish(d, "review", "已使用视频截图，请复核切点、标题和封面")

    def _snapshot(self, d, dest):
        clip = d["_clip"]
        cover.snapshot(self.media.ffmpeg, Path(d["_video"]), dest, clip["end_ms"] - clip["start_ms"])

    def _claim_cover(self, ident, body):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            if not Path(d["_video"]).is_file():
                raise ValueError("请先准备成片")
            self._write(db, d, "covering", "正在准备封面")
        return d

    def frame(self, ident: str, body: Revision):
        d = self._claim_cover(ident, body)
        try:
            self._snapshot(d, self._cover(d))
        except Exception:
            return self._finish(d, "failed", "截取失败，请检查成片后重试")
        return self._finish(d, "review", "已更新视频截图，请复核")

    def generate(self, ident: str, body: Revision):
        if not self.connections.status()["codex"]:
            raise ValueError("请先在账号连接中登录 Codex")
        return self._start_cover(self._claim_cover(ident, body))

    def _start_cover(self, d):
        view = self._finish(d, "covering", "Codex 正在生成封面")
        self.covers.submit(self._generate, d)
        return view

    def _generate(self, d):
        try:
            with TemporaryDirectory() as tmp:
                frame = Path(tmp) / "frame.jpg"
                self._snapshot(d, frame)
                name = cover.generate(self.connections.exe, frame, self._cover(d), d["cover_prompt"], d["title"])
            clip = Clip.model_validate(d["_clip"])
            if name and not d["_custom_title"] and re.fullmatch(r"演唱片段 \d+|未命名歌曲", clip.title):
                d["title"] = render_title(d["_template"], self.store.get(d["project_id"]), clip, name)
            self._finish(d, "review", "封面已生成，请检查图片和曲名")
        except Exception:
            log.exception("Cannot generate cover for draft %s", d["id"])
            status = "review" if self._cover(d).is_file() else "failed"
            self._finish(d, status, "Codex 未生成新图，请检查连接或使用视频截图")

    def submit(self, ident: str, body: Submit):
        if not body.confirmed:
            raise ValueError("请先人工确认稿件")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            d = self._read(db, ident, body.revision)
            project = Project.model_validate_json(db.execute("SELECT data FROM projects WHERE id=?",
                                                               (d["project_id"],)).fetchone()[0])
            if d["status"] != "review" or Clip.model_validate(d["_clip"]) not in project.clips:
                raise ConflictError("成片未准备好或原片段已修改，请重新导出并复核")
            self._write(db, d, "submitting", "正在交给 biliup")
        try:
            with self.connections.lock:
                receipt = self.connections.bili.submit(Path(d["_video"]), self._cover(d),
                    **{key: d[key] for key in ("title", "description", "tags", "tid", "account", "scheduled_at",
                                                "copyright", "source")})
        except BiliupSubmissionUnknown as exc:
            return self._finish(d, "uncertain", str(exc))
        except (ValueError, RuntimeError) as exc:
            return self._finish(d, "review", str(exc))
        except Exception:
            return self._finish(d, "uncertain", "未收到完整回执，请先到 biliup 核对投稿结果")
        d["_receipt"] = receipt
        return self._finish(d, "submitted", receipt["message"] + " · " + receipt["task_id"])
