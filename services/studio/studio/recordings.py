"""Read-only recorder directory, durable detection queue and MP4 review exports."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

from fastapi import APIRouter

from .adapters.autoslicer import AutoSlicerDetector
from .domain import Clip, ExportSettings, Project, Record
from .jobs import JobResult
from .store import ConflictError
from .service import preview_path, check_detection
from .media_ownership import auto_preview_allowed, managed, raw_root
from .suggestions import filter_detection


class Archive(Record):
    archived: bool


VIDEO = {".flv", ".mp4", ".mkv", ".mov", ".webm", ".ts", ".m4v", ".avi"}
logger = logging.getLogger(__name__)


class Recordings:
    def __init__(self, config, store, library, media, studio, training, compute_lock, on_export, filter_clips=None,
                 biliup_guard=None, characters=None):
        self.config, self.store, self.library, self.media = config, store, library, media
        self.studio, self.training, self.compute_lock = studio, training, compute_lock
        self.on_export, self.filter_clips = on_export, filter_clips
        self.biliup_guard = biliup_guard
        self.characters = characters
        self._guard_state_file = self.config.data / "biliup-retention-guard.json"
        self.root = raw_root()
        self.model_id = os.getenv("SONGCUT_AUTO_MODEL_ID", "").strip()
        self.pattern = os.getenv("SONGCUT_AUTO_PATTERN", "ii7*")
        self.router = APIRouter(prefix="/api/recordings")
        self.router.add_api_route("", self.listing, methods=["GET"])
        self.router.add_api_route("/{ident}/open", self.open, methods=["POST"])
        self.router.add_api_route("/{ident}/process", self.process, methods=["POST"], status_code=202)
        self.router.add_api_route("/{ident}/archive", self.archive, methods=["POST"])
        self.visible = set()
        self.retention = {}
        self.error = ""
        self.stop, self.wake = Event(), Event()
        self.thread = Thread(target=self._watch, name="recording-index", daemon=True)
        if not self.root:
            return
        self.min_auto_bytes = max(0, int(os.getenv("SONGCUT_MIN_AUTO_BYTES", 4 * 1024 * 1024)))
        self.interval = max(1, int(os.getenv("SONGCUT_SCAN_SECONDS", "15")))
        self.stable = max(1, int(os.getenv("SONGCUT_STABLE_SECONDS", "90")))
        with self.store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS recording_roots (root TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS recordings (
                id TEXT PRIMARY KEY, root TEXT, name TEXT, size_bytes INTEGER, mtime_ns INTEGER,
                changed REAL, auto INTEGER, status TEXT, message TEXT, plan TEXT,
                UNIQUE(root, name))""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(recordings)")}
            if "archived" not in columns:
                db.execute("ALTER TABLE recordings ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            if "reason_code" not in columns:
                db.execute("ALTER TABLE recordings ADD COLUMN reason_code TEXT DEFAULT ''")
            db.execute("""UPDATE recordings SET status='queued', message='服务重启，等待继续处理'
                          WHERE root=? AND status IN ('detecting','exporting')""", (str(self.root),))

    def start(self):
        if self.root and not self.thread.is_alive():
            self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join(timeout=5)

    def _watch(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.scan()
                self.error = ""
                self._dispatch()
            except Exception as exc:
                self.error = f"录播目录暂不可用：{exc}"
                logger.exception("Recording index failed")
            self.wake.wait(self.interval)

    @staticmethod
    def _identity(path, stat):
        # Replacing a recording under an existing name must never reuse stale edits.
        raw = f"{path}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"
        return hashlib.sha256(os.fsencode(raw)).hexdigest()[:32]

    def _files(self):
        if not self.root.is_dir():
            raise ValueError("没有找到录播目录，请检查挂载路径")
        def on_error(error):
            if Path(error.filename) == self.root:
                raise error
            logger.warning("Cannot scan recording subdirectory: %s", error)

        data = self.config.data.resolve()
        for base, directories, files in os.walk(self.root, onerror=on_error):
            directories[:] = [d for d in directories if not d.startswith(".")
                              and (Path(base) / d) != data]
            for name in files:
                path = Path(base) / name
                if (name.startswith((".", "songcut-publish-")) or path.suffix.lower() not in VIDEO
                        or path.is_symlink()):
                    continue
                try:
                    if path.is_file():
                        yield path, path.stat()
                except FileNotFoundError:
                    continue  # recorder may rename a completed file during the scan

    def _detection_config(self, source_name: str):
        if self.characters is not None:
            char = self.characters.match_filename(source_name)
            if char is not None:
                model_id = (char.detector_model_id or "").strip()
                return char, model_id, bool(char.auto_detect and model_id), bool(char.use_scene_filter)
            if self.characters.all():
                return None, "", False, False
        auto = bool(self.model_id and fnmatch.fnmatchcase(Path(source_name).name, self.pattern))
        return None, self.model_id, auto, True

    def scan(self):
        if self.biliup_guard:
            try:
                bili = self.biliup_guard()
                if bili is not None:
                    self.retention = bili.guard_retention(self._guard_state_file)
            except Exception:
                logger.debug("biliup retention guard skipped", exc_info=True)
        if self.characters is not None:
            try:
                self.characters.sync_from_biliup()
            except Exception:
                logger.debug("character biliup sync skipped", exc_info=True)
        files = list(self._files())  # never hold a database lock during a network filesystem walk
        root, now, visible = str(self.root), time.time(), set()
        with self.store.connect() as db:
            first = db.execute("INSERT OR IGNORE INTO recording_roots VALUES (?)", (root,)).rowcount
            for path, stat in files:
                ident = self._identity(path, stat)
                visible.add(ident)
                _, _, auto, _ = self._detection_config(path.name)
                settled = stat.st_size > 0 and now - stat.st_mtime >= self.stable
                # On first install, index old recordings without starting a backlog.
                # A growing file changes identity and begins its own quiet period.
                status = "ready" if first and settled else "recording"
                db.execute("""INSERT INTO recordings (id,root,name,size_bytes,mtime_ns,changed,auto,status,message,plan) VALUES (?,?,?,?,?,?,?,?,?,NULL)
                    ON CONFLICT(root,name) DO UPDATE SET id=excluded.id,size_bytes=excluded.size_bytes,
                    mtime_ns=excluded.mtime_ns,changed=excluded.changed,auto=excluded.auto,
                    status=excluded.status,message='',plan=NULL,archived=0,reason_code='' WHERE recordings.id != excluded.id""",
                           (ident, root, str(path.relative_to(self.root)), stat.st_size, stat.st_mtime_ns,
                            now, auto and not first, status, ""))
                state = db.execute("SELECT auto,changed,status FROM recordings WHERE id=?", (ident,)).fetchone()
                if state[2] != "recording" and not (first and state[2] == "ready"):
                    continue
                status, reason, message = "recording", "writing", "等待录播文件稳定"
                if not stat.st_size:
                    reason, message = "zero_byte", "录播文件为零字节，等待写入"
                elif stat.st_mtime > now:
                    reason, message = "future_mtime", "文件修改时间在未来，请检查录制端时钟"
                elif settled and (state[2] == "ready" or state[1] <= now - self.stable):
                    status, reason, message = "ready", "settled", "录播已稳定，可手动打开"
                    if state[0] and auto and state[2] == "recording":
                        if stat.st_size < self.min_auto_bytes:
                            status, reason, message = "empty", "tiny_fragment", "片段过短（疑似断流碎片），已跳过自动检测"
                        else:
                            status, message = "queued", "等待检测"
                db.execute("UPDATE recordings SET status=?,reason_code=?,message=? WHERE id=?",
                           (status, reason, message, ident))
        self.visible = visible

    def archive(self, ident: str, body: Archive):
        with self.store.connect() as db:
            if not self.root or not db.execute("UPDATE recordings SET archived=? WHERE id=? AND root=?",
                                               (body.archived, ident, str(self.root))).rowcount:
                raise KeyError(ident)
        return {"id": ident, "archived": body.archived}

    def listing(self, include_archived: bool = False):
        char_list = self.characters.all() if self.characters is not None else []
        if char_list:
            auto_enabled = bool(self.root and any(c.auto_detect and c.detector_model_id for c in char_list))
        else:
            auto_enabled = bool(self.root and self.model_id)
        result = dict(enabled=bool(self.root), auto=auto_enabled, items=[], error=self.error, retention=self.retention)
        if self.root:
            with self.store.connect() as db:
                db.row_factory = sqlite3.Row
                rows = db.execute("""SELECT r.id,r.name,r.size_bytes,r.mtime_ns / 1000000000.0 AS mtime,
                     r.status,r.message,r.reason_code,r.archived,json_extract(p.data,'$.character_id') AS assigned,p.id AS project_id,coalesce(json_array_length(p.data,'$.clips'),0) AS clips
                     FROM recordings r LEFT JOIN projects p ON r.id=p.id WHERE r.root=? ORDER BY r.mtime_ns DESC""",
                                  (str(self.root),))
                result["items"] = [dict(row) for row in rows if row["id"] in self.visible and (include_archived or not row["archived"])]
            for item in result["items"]:
                item["archived"] = bool(item["archived"])
                assigned = item.pop("assigned")
                char = (self.characters.get(assigned) if assigned else self.characters.match_filename(item["name"])) if self.characters else None
                item["character_id"] = char.id if char is not None else ""
                item["character_name"] = char.name if char is not None else ""
                # Keep the index consistent with manual removals and added clips.
                if item["status"] in {"review", "empty"}:
                    if item["clips"]:
                        item.update(status="review", message="可继续剪辑或复核成片")
                    elif item["status"] == "review":
                        item.update(status="ready", message="片段已移除，可重新检测")
        return result

    def _source(self, ident):
        if ident not in self.visible:
            raise KeyError(ident)
        with self.store.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM recordings WHERE id=? AND root=?", (ident, str(self.root))).fetchone()
        if not row:
            raise KeyError(ident)
        if row["status"] == "recording":
            raise ConflictError("录播还在写入，文件稳定后再打开")
        path = self.root / row["name"]
        if not path.is_relative_to(self.root) or not path.is_file() or path.resolve() != path or self._identity(path, path.stat()) != ident:
            raise ConflictError("录播文件已变动，请刷新目录")
        return row, path

    def reference(self, ident: str) -> Path:
        return self._source(ident)[1]

    def _project(self, ident, path):
        try:
            return self.store.get(ident)
        except KeyError:
            duration, video = self.media.probe(path)
            if not video:
                raise ValueError("录播文件没有视频画面")
            char, model_id, _, _ = self._detection_config(path.name)
            project = Project(id=ident, character_id=char.id if char else None, name=path.stem, source_name=path.name, source_file=str(path),
                              duration_ms=duration, source_fps=self.media.source_fps(path),
                              detector_model_id=model_id or None, detector_device="cpu")
            self._source(ident)
            with self.store.connect() as db:
                db.execute("INSERT OR IGNORE INTO projects VALUES (?,?,?)", (ident, 0, project.model_dump_json()))
            return self.store.get(ident)

    def _effective_model_for(self, ident: str, source_name: str):
        char, char_model_id, _, use_scene = self._detection_config(source_name)
        project_model = ""
        try:
            current = self.store.get(ident)
            project_model = (current.detector_model_id or "").strip()
            if current.character_id and self.characters:
                char = self.characters.get(current.character_id)
                char_model_id = char.detector_model_id if char else ""
                use_scene = bool(char and char.use_scene_filter)
        except KeyError:
            pass
        return char, (project_model or char_model_id), use_scene

    def open(self, ident: str) -> Project:
        _, path = self._source(ident)
        project = self._project(ident, path)
        if auto_preview_allowed(path) and path.suffix.lower() not in {".mp4", ".webm", ".m4v"} and not preview_path(project):
            try:
                self.studio.preview(ident)
            except ConflictError:
                pass  # Already running. The editor can also request a preview later.
        return project

    def process(self, ident: str):
        row, _ = self._source(ident)
        char, model_id, _ = self._effective_model_for(ident, row["name"])
        if not model_id:
            if char is not None:
                raise ValueError(f"人物「{char.name}」尚未绑定演唱检测模型，请先在人物与投稿设置中绑定模型，或打开录播手动切歌")
            raise ValueError("未设置自动检测模型，请打开录播并选择模型手动检测")
        with self.store.connect() as db:
            # Only a failed job can resume a saved export plan. A completed plan
            # is [] and would silently skip detection after removing all clips.
            db.execute("""UPDATE recordings SET status='queued',message='等待检测',
                          plan=CASE WHEN status='failed' THEN plan ELSE NULL END
                          WHERE id=? AND (status IN ('ready','failed','empty') OR
                          (status='review' AND NOT EXISTS (SELECT 1 FROM projects WHERE id=recordings.id
                           AND json_array_length(data,'$.clips')>0)))""", (ident,))
        self.wake.set()
        return self._item(ident)

    def _item(self, ident):
        for item in self.listing(include_archived=True)["items"]:
            if item["id"] == ident:
                return item
        raise KeyError(ident)

    def _status(self, ident, status, message):
        with self.store.connect() as db:
            db.execute("UPDATE recordings SET status=?,message=?,reason_code=? WHERE id=?", (status, message, status, ident))

    def _dispatch(self):
        # Share the studio worker and training interlock: at most one expensive NAS job at once.
        if self.stop.is_set():
            return
        has_any_model = bool(self.model_id) or (
            self.characters is not None and any(c.detector_model_id for c in self.characters.all())
        )
        with self.compute_lock:
            if self.studio.runner.active:
                return
            with self.store.connect() as db:
                queued = db.execute("SELECT id, name FROM recordings WHERE root=? AND status='queued' ORDER BY mtime_ns",
                                    (str(self.root),)).fetchall()
            chosen = next(((i, n) for i, n in queued if i in self.visible), None)
            if not chosen or any(j["status"] in {"queued", "running"} for j in self.training.jobs()):
                return
            ident, rec_name = chosen
            _, model_id, _ = self._effective_model_for(ident, rec_name)
            if not model_id and not has_any_model:
                return
            if not model_id:
                self._status(ident, "ready", "尚未绑定该人物的检测模型，可打开录播手动切歌")
                return
            self._status(ident, "detecting", "准备检测")
            try:
                self.studio.runner.submit(ident, "detect", lambda job: self._run(ident, job),
                                          model_info={"model_id": model_id, "device": "cpu"})
            except ConflictError:
                self._status(ident, "queued", "等待其他任务结束")
            except Exception as exc:
                self._status(ident, "failed", str(exc)[-500:])

    def _run(self, ident, job):
        try:
            row, source = self._source(ident)
            project = self._project(ident, source)
            char, model_id, use_scene = self._effective_model_for(ident, row["name"])
            if not model_id:
                raise ValueError("未找到可用的演唱检测模型")
            if Path(project.source_file) != source:
                raise ConflictError("项目与录播素材不一致")
            if row["plan"] is None:
                self._status(ident, "detecting", "正在识别演唱")
                model, path = self.library.resolve(model_id)
                detector = AutoSlicerDetector(self.config.upstream, path, "cpu", self.config.model_python,
                                              self.media.ffmpeg, postprocess=model.metadata.get("songcut_postprocess"))
                analysis = self.config.data / "jobs" / job
                clips = detector.detect(source, analysis, project.duration_ms)
                if use_scene and self.filter_clips and clips:
                    clips = filter_detection(source, clips, analysis, self.filter_clips)
                if char is not None:
                    for c in clips:
                        if not c.performer.strip():
                            c.performer = char.performer
                self._source(ident)
                if self._effective_model_for(ident, row["name"])[1] != model_id:
                    raise ConflictError("检测期间模型已变化，请重新检测")
                plan = self._save_detection(ident, clips, project)
                if analysis.is_dir():
                    try:
                        (analysis / "detection-complete").touch()
                    except OSError:
                        logger.warning("Cannot mark completed inference for %s", job)
            else:
                plan = json.loads(row["plan"])
            count = len(plan)
            for index, raw in enumerate(plan):
                self._source(ident)
                project = self.store.get(ident)
                clip = Clip.model_validate(raw)
                if clip in project.clips:
                    message = f"正在导出 MP4 {index + 1}/{count}"
                    self._status(ident, "exporting", message)
                    self.studio.runner.update_progress(job, .5 + .5 * index / count, message)
                    output = self._export(project, clip)
                    self._source(ident)
                    current = self.store.get(ident)
                    if clip in current.clips and self.on_export:
                        self.on_export(current, clip, output)
                # Never resurrect a clip the user removed or overwrite their edited version.
                with self.store.connect() as db:
                    db.execute("UPDATE recordings SET plan=? WHERE id=?",
                               (json.dumps(plan[index+1:]), ident))
            total = len(self.store.get(ident).clips)
            message = f"共 {total} 段，请复核" if total else "未检出演唱，可打开录播手动剪辑"
            self._status(ident, "review" if total else "empty", message)
            return JobResult([], message)
        except Exception as exc:
            self._status(ident, "failed", str(exc)[-500:])
            raise
        finally:
            self.wake.set()

    def _save_detection(self, ident, clips, original):
        # Commit the new clips and recovery plan together, even across a power loss.
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            project = Project.model_validate_json(db.execute("SELECT data FROM projects WHERE id=?", (ident,)).fetchone()[0])
            check_detection(original, project)
            plan = []
            for clip in clips:
                if any(clip.start_ms < c.end_ms and clip.end_ms > c.start_ms for c in project.clips):
                    continue
                clip.export_settings = ExportSettings(audio=False, filename_template="{index} - {title}")
                project.clips.append(clip)
                plan.append(clip.model_dump())
            if plan:
                project.revision += 1
                db.execute("UPDATE projects SET revision=?,data=? WHERE id=?",
                           (project.revision, project.model_dump_json(), ident))
            changed = db.execute("UPDATE recordings SET plan=? WHERE id=?", (json.dumps(plan), ident))
            if not changed.rowcount:
                raise ConflictError("录播文件已更新")
            return plan

    def _export(self, project, clip):
        folder = managed(self.config.data, "exports", self.config.data / "exports" / project.id)
        folder.mkdir(parents=True, exist_ok=True)
        output = managed(self.config.data, "exports", folder / (clip.id + ".mp4"))
        if output.is_file():
            return output
        with TemporaryDirectory(dir=folder) as tmp:
            target = self.media.review_video(project, clip, Path(tmp))
            target.replace(output)
        return output
