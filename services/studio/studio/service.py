"""Application operations shared by every controller (HTTP, desktop, future CLI)."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from .domain import Project, Clip, ExportSelection
from .store import Store, ConflictError
from .jobs import JobRunner, JobResult
from .ports import SingingDetector
from .adapters.media import FFmpegMedia
from .adapters.lyrics import parse_lrc
from .scene_filter import filter_clips
from .suggestions import filter_detection
from .media_ownership import preview_allowed, preview_directory


def check_detection(original, current):
    if (original.source_file, original.detector_model_id) != (current.source_file, current.detector_model_id):
        raise ConflictError("检测期间素材或模型已变化，请重新检测")


def source_stamp(path):
    try:
        stat = Path(path).stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


def _identity(path: Path):
    stat = path.stat()
    if not path.is_file() or not stat.st_size:
        raise ValueError("找不到可用的预览或原始素材")
    return [str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


@contextmanager
def preview_source(source: Path):
    before = _identity(source)
    yield before
    if _identity(source) != before:
        raise ConflictError("原始录播已变化，请重新打开录播")


def preview_path(project: Project, *, verified=False) -> Path | None:
    if not project.preview_file:
        return None
    target = Path(project.preview_file)
    stamp = target.with_name("preview.identity.json")
    try:
        output = _identity(target)
        if not verified and not stamp.exists():
            return target  # Older versions recorded no fingerprint. Keep their playback available.
        expected = json.loads(stamp.read_text(encoding="utf-8"))
        if expected == [_identity(Path(project.source_file)), output]:
            return target
    except (OSError, ValueError):
        pass
    return None


class Studio:
    def __init__(self, data: Path, store: Store, runner: JobRunner, detector: SingingDetector, media: FFmpegMedia):
        self.data, self.store, self.runner, self.detector, self.media = data, store, runner, detector, media

    def detect(
        self,
        ident: str,
        detector: SingingDetector | None = None,
        model_info: dict | None = None,
        *,
        use_scene_filter: bool = True,
        default_performer: str = "",
    ):
        project = self.store.get(ident)
        if model_info and model_info.get("model_id") and model_info["model_id"] != project.detector_model_id:
            raise ConflictError("模型已变化，请重新检测")
        stamp = source_stamp(project.source_file)
        selected_detector = detector or self.detector
        if selected_detector is None:
            raise ValueError("请先选择主播声线模型")
        def operation(job_id):
            clips = selected_detector.detect(Path(project.source_file), self.data / "jobs" / job_id, project.duration_ms)
            if project.has_video and use_scene_filter:
                clips = filter_detection(Path(project.source_file), clips, self.data / "jobs" / job_id, filter_clips)
            if default_performer:
                for clip in clips:
                    if not clip.performer.strip():
                        clip.performer = default_performer
            # Keep manual edits: append to the newest revision, still reject concurrent writes.
            current = self.store.get(ident)
            check_detection(project, current)
            if stamp != source_stamp(current.source_file):
                raise ConflictError("检测期间素材已变化，请重新检测")
            previous_count = len(current.clips)
            for clip in clips:
                # Re-running detection should not duplicate already reviewed matching spans.
                if not any(min(clip.end_ms, c.end_ms) > max(clip.start_ms, c.start_ms) for c in current.clips):
                    current.clips.append(clip)
            added = len(current.clips) - previous_count
            if added:
                self.store.save(current, current.revision)
                message = f"新增 {added} 个演唱片段，请试听并微调切点。"
            elif clips:
                message = "检测到的演唱均与已有片段重叠，未新增片段。"
            else:
                message = "未检测到目标主播演唱。请检查主播模型，或手动添加片段。"
            return JobResult([], message)
        return self.runner.submit(ident, "detect", operation, project.revision, model_info)

    def preview(self, ident: str, *, force=False):
        project = self.store.get(ident)
        if not preview_allowed(Path(project.source_file)):
            raise ValueError("原始录播禁止生成整场预览副本")
        if not force and (path := preview_path(project, verified=True)):
            previous = self.store.get_job(path.parent.name)
            if (previous and previous.project_id == ident and previous.kind == "preview"
                    and previous.status == "succeeded" and path.name in previous.artifacts):
                return previous

        def operation(job_id):
            source = Path(project.source_file)
            output = preview_directory(self.data) / job_id
            output.mkdir(parents=True)
            target = output / "preview.mp4"
            stamp = output / "preview.identity.json"
            self.runner.update_progress(job_id, 0, "正在生成兼容预览")
            try:
                with preview_source(source) as before:
                    self.media.preview(source, target, duration_ms=project.duration_ms,
                                       on_progress=lambda value: self.runner.update_progress(job_id, value),
                                       on_fallback=lambda: self.runner.reset_progress(job_id, "正在转换兼容预览"),
                                       **({"force_transcode": True} if force else {}))
                stamp.write_text(json.dumps([before, _identity(target)]), encoding="utf-8")
                self.store.attach_preview(ident, source, target)
            except Exception:
                target.unlink(missing_ok=True)
                stamp.unlink(missing_ok=True)
                raise
            return [target.name]
        return self.runner.submit(ident, "preview", operation, project.revision)

    @contextmanager
    def _export_folder(self, job_id):
        jobs = self.data / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".render-", dir=jobs) as tmp:
            output = Path(tmp) / "output"
            yield output
            # Publish the media and its matching edit snapshot together.
            output.rename(jobs / job_id)

    def find_clip(self, project: Project, clip_id: str) -> Clip:
        for clip in project.clips:
            if clip.id == clip_id:
                return clip
        raise KeyError(clip_id)

    def export(self, ident: str, clip_id: str):
        # Immutable snapshot: later editing cannot change an already queued render.
        project = self.store.get(ident)
        clip = self.find_clip(project, clip_id)
        def operation(job_id):
            with self._export_folder(job_id) as output:
                files = self.media.render(project, clip, output)
                (output / "project.snapshot.json").write_text(project.model_dump_json(indent=2), encoding="utf-8")
                return [p.name for p in files] + ["project.snapshot.json"]

        return self.runner.submit(ident, "export", operation, project.revision)

    def export_selection(self, ident: str, selection: ExportSelection):
        project = self.store.get(ident)
        if selection.revision != project.revision:
            raise ConflictError("项目已更新，请重新载入并检查切点后再导出")
        selected = set(selection.clip_ids)
        clips = sorted((clip for clip in project.clips if clip.id in selected), key=lambda clip: clip.start_ms)
        if len(clips) != len(selected):
            raise KeyError("片段不存在")
        selection = selection.model_copy(deep=True)
        selection.clip_ids = [clip.id for clip in clips]
        merge = selection.mode == "merge"

        def operation(job_id):
            with self._export_folder(job_id) as output:
                message = f"正在{'合并' if merge else '导出'} {len(clips)} 个片段"
                self.runner.update_progress(job_id, 0, message)
                files = self.media.render_selection(
                    project, clips, output, selection.settings, merge=merge,
                    on_progress=lambda value: self.runner.update_progress(job_id, value))
                # The saved project keeps its per-clip defaults. Record the render overrides separately.
                (output / "project.snapshot.json").write_text(project.model_dump_json(indent=2), encoding="utf-8")
                (output / "export.json").write_text(selection.model_dump_json(indent=2), encoding="utf-8")
                artifacts = [path.name for path in files] + ["project.snapshot.json", "export.json"]
                summary = "已合并导出" if merge and len(clips) > 1 else "已导出"
                return JobResult(artifacts, f"{summary} {len(clips)} 个片段")

        return self.runner.submit(ident, "export", operation, project.revision)

    def lyrics(self, ident: str, clip_id: str, text: str, offset_ms: int):
        project = self.store.get(ident)
        clip = self.find_clip(project, clip_id)
        clip.lyrics = parse_lrc(text, clip.start_ms + offset_ms, project.duration_ms)
        return self.store.save(project, project.revision)
