"""Application operations shared by every controller (HTTP, desktop, future CLI)."""
from pathlib import Path
from .domain import Project, Clip, ExportSelection
from .store import Store, ConflictError
from .jobs import JobRunner, JobResult
from .ports import SingingDetector
from .adapters.media import FFmpegMedia
from .adapters.lyrics import parse_lrc
from .scene_filter import filter_clips


class Studio:
    def __init__(self, data: Path, store: Store, runner: JobRunner, detector: SingingDetector, media: FFmpegMedia):
        self.data, self.store, self.runner, self.detector, self.media = data, store, runner, detector, media

    def detect(self, ident: str, detector: SingingDetector | None = None, model_info: dict | None = None):
        project = self.store.get(ident)
        selected_detector = detector or self.detector
        if selected_detector is None:
            raise ValueError("请先选择主播声线模型")
        def operation(job_id):
            clips = selected_detector.detect(Path(project.source_file), self.data / "jobs" / job_id, project.duration_ms)
            if project.has_video:
                clips = filter_clips(Path(project.source_file), clips)
            # Keep manual edits: append to the newest revision, still reject concurrent writes.
            current = self.store.get(ident)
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

    def preview(self, ident: str):
        project = self.store.get(ident)
        def operation(job_id):
            output = self.data / "jobs" / job_id
            output.mkdir(parents=True, exist_ok=True)
            target = output / "preview.mp4"
            self.runner.update_progress(job_id, 0, "正在生成兼容预览")
            self.media.preview(Path(project.source_file), target, duration_ms=project.duration_ms,
                               on_progress=lambda value: self.runner.update_progress(job_id, value),
                               on_fallback=lambda: self.runner.reset_progress(job_id, "正在转换兼容预览"))
            current = self.store.get(ident)
            current.preview_file = str(target)
            self.store.save(current, current.revision)
            return [target.name]
        return self.runner.submit(ident, "preview", operation, project.revision)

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
            output = self.data / "jobs" / job_id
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
            output = self.data / "jobs" / job_id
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
