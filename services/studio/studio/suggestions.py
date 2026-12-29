"""Optional listening cues from an existing AutoSlicer run. No writes or inference."""
import json
import logging
from pathlib import Path

from .domain import Clip, Job, Project
from .scene_filter import filter_clips


FRAME_MS = 320  # AutoSlicer emits 3.125 frames per second
MAX_CUES = 5


def _cues(probabilities, duration_ms, occupied):
    import numpy as np

    # Smooth within each free interval. A loud chorus on the other side
    # of a trim must not raise the score of the preceding silence.
    window = 31  # approximately 10 seconds
    kernel = np.ones(window) / window
    ranked = []
    cursor = 0
    for left, right in sorted(occupied) + [(duration_ms, duration_ms)]:
        first = (cursor + FRAME_MS - 1) // FRAME_MS
        last = min(duration_ms, left) // FRAME_MS
        cursor = max(cursor, right)
        if last - first < 2 * window:
            continue
        p = probabilities[first:last]
        if len(p) < 2 * window:
            continue
        score = np.convolve(p, kernel, mode="same")
        # These are listening suggestions only. Require sustained evidence,
        # and a stronger passage where the user can start a short audition.
        edges = np.flatnonzero(np.diff(np.r_[False, score >= .35, False]))
        for a, b in edges.reshape(-1, 2):
            if b - a < 2 * window:
                continue
            peak = int(a + np.argmax(score[a:b]))
            if score[peak] < .45:
                continue
            start = int(first + a) * FRAME_MS
            end = int(first + b) * FRAME_MS
            listen = max(start, min(end - 10000, (first + peak) * FRAME_MS - 5000))
            ranked.append((float(score[peak]), start, end, listen))
    # Bound optional video sampling even on very long recordings.
    ranked.sort(key=lambda row: -row[0])
    return sorted(ranked[:MAX_CUES], key=lambda row: row[1])


def filter_detection(source, clips, folder, apply_filter):
    kept = apply_filter(source, clips)
    removed = [[clip.start_ms, clip.end_ms] for clip in clips if clip not in kept]
    if removed and folder.is_dir():
        try:
            (folder / "scene-filtered.json").write_text(json.dumps(removed))
        except OSError:
            logging.getLogger(__name__).warning("Cannot save filtered suggestions for %s", folder.name)
    return kept


def review_suggestions(project: Project, history: list[Job], jobs: Path, use_scene_filter=True) -> dict:
    missing = False
    source = Path(project.source_file)
    for job in history:
        if job.kind != "detect" or job.project_id != project.id:
            continue
        folder = jobs / job.id
        if job.status != "succeeded" and not (folder / "detection-complete").is_file():
            continue
        meta = folder / f"{source.stem}.segments.json"
        scores = folder / f"{source.stem}.probs.npy"
        # A resumed NAS export can finish without running detection again.
        if scores.is_file():
            if job.model_id != project.detector_model_id:
                return dict(items=[], message="已切换模型，请用当前模型检测一次再查漏。")
            break
        missing |= meta.exists()
    else:
        if missing:
            return dict(items=[], message="分析文件缺失，请重新检测演唱。")
        return dict(items=[], message="没有可用的检测记录，请先检测演唱。")

    try:
        import numpy as np
    except ImportError:
        return dict(items=[], message="工作台缺少 NumPy，安装模型运行环境后即可查漏。")
    try:
        raw = json.loads(meta.read_text(encoding="utf-8"))
        p = np.load(scores, allow_pickle=False)
        if (p.ndim != 1 or not len(p) or p.dtype.kind != "f" or not np.isfinite(p).all()
                or np.any((p < 0) | (p > 1)) or raw["input"] != str(source)):
            raise ValueError
        # Exclude the pre-filter detections too. Otherwise removed clips or
        # suppressed gameplay would appear every time the user checks gaps.
        occupied = [(round(s["cut_start"] * 1000), round(s["cut_end"] * 1000))
                    for s in raw["segments"]]
    except (ValueError, OverflowError, TypeError, KeyError, EOFError, OSError):
        return dict(items=[], message="上次检测的分析文件缺失或损坏，请重新检测演唱。")

    occupied.extend((c.start_ms, c.end_ms) for c in project.clips)
    cues = _cues(p, project.duration_ms, occupied)
    clips = [Clip(start_ms=a, end_ms=b) for _, a, b, _ in cues]
    listen = {clip.id: row[3] for clip, row in zip(clips, cues)}
    if project.has_video and use_scene_filter:
        clips = filter_clips(source, clips)
    items = [dict(start_ms=c.start_ms, end_ms=c.end_ms, listen_ms=listen[c.id]) for c in clips]
    filtered = folder / "scene-filtered.json"
    if filtered.is_file():
        try:
            for start, end in json.loads(filtered.read_text()):
                if 0 <= start < end <= project.duration_ms and not any(
                        start < clip.end_ms and end > clip.start_ms for clip in project.clips):
                    items.append(dict(start_ms=start, end_ms=end, listen_ms=start, reason_code="scene_filtered"))
        except (OSError, ValueError, TypeError):
            pass
    items.sort(key=lambda item: item["start_ms"])
    return dict(items=items, message="以下时段可能有演唱，试听后可手动添加。" if items else
                "没有发现其他持续演唱的线索。仍可拖选波形添加片段。")
